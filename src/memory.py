def guards_shared_fit(cfg):
    """True where a model must leave Linux enough memory: shared-memory chips like the
    BC-250, where model and system draw on one pool and running out freezes the board."""
    return not cfg["allow_partial_gpu"] and shared_memory_gpu()


def guards_gpu_fit(cfg):
    """True where a model must fit entirely in VRAM: ROCm (unless allowed). Through ROCm
    the GPU reads spilled weights from system RAM via the driver, which has stalled the
    driver and shut down a PC; on Vulkan spilling only costs speed."""
    return not cfg["allow_partial_gpu"] and resolve_backend(cfg) == "rocm" \
        and backend_installed(cfg) is not False


def spilled(models):
    """Loaded models with part of them outside VRAM."""
    return [m for m in models or [] if m.get("size") and 0 < m.get("size_vram", 0) < m["size"]]


def fits(models):
    """Evidence that everything loaded is entirely in VRAM."""
    return bool(models) and all(m.get("size") and m.get("size_vram", 0) >= m["size"]
                                for m in models)


FIT_FILE = STATE_DIR / "last-fit.json"


def last_fit():
    """The model and context that last loaded entirely in VRAM: {"model", "context_length"}."""
    try:
        rec = json.loads(FIT_FILE.read_text())
        return rec if isinstance(rec, dict) and isinstance(rec.get("model"), str) else {}
    except (OSError, ValueError):
        return {}


def save_fit(model, ctx):
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        FIT_FILE.write_text(json.dumps({"model": model, "context_length": int(ctx)}))
    except OSError:
        pass


def oom_killed_since(unit, since):
    """True if systemd recorded an out-of-memory kill in this unit since `since` (epoch)."""
    r = run(["journalctl", "--user", "-u", unit, "--since", f"@{int(since)}", "-o", "cat",
             "-q", "--no-pager", "-n", "200"])
    return bool(re.search(r"killed by the OOM killer|oom-kill", r.stdout or "", re.I))


_LOG_FIELD = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S*)')
OLLAMA_START_LINES = "server config|inference compute|dropping integrated GPU"


def memory_users(count=3):
    """What's using memory, for low-memory messages: the GPU's share (the model, which
    process lists don't show) and the biggest programs. E.g. "GPU 12.1 GB; cargo 3.2 GB"."""
    parts = []
    used = gpu_used(memory_readings())
    if used:
        parts.append(f"GPU {size_text(used)}")
    procs = []
    for d in Path("/proc").glob("[0-9]*"):
        status = _read_text(d / "status")
        rss = re.search(r"^RssAnon:\s+(\d+) kB", status, re.M)
        name = re.search(r"^Name:\s+(.*)$", status, re.M)
        if rss and name:
            procs.append((int(rss.group(1)) * 1024, clean_text(name.group(1))[:30]))
    totals = {}
    for rss, name in procs:                       # many rustc or chrome processes add up
        totals[name] = totals.get(name, 0) + rss
    parts += [f"{n} {size_text(b)}" for n, b in
              sorted(totals.items(), key=lambda x: -x[1])[:count]]
    return "; ".join(parts) or "unknown"


def ollama_devices(unit):
    """What Ollama's own startup log says it found, since it last started:
    {"devices": [{library, name, description, type, total, available}], "dropped": [...]}
    ("dropped": integrated GPUs it ignored), or None if the log can't be read."""
    # Ollama logs every HTTP request, about 1800 lines an hour from gpu-yield's own checks,
    # so ask journalctl for just the startup lines rather than the last N of everything.
    base = ["journalctl", "--user", "-u", unit, "-b", "-o", "cat", "-q", "--no-pager"]
    try:
        r = run(base + ["-g", OLLAMA_START_LINES, "-n", "500"], timeout=15)
        if r.returncode and not r.stdout:      # journalctl built without pattern support
            r = run(base + ["-n", "100000"], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (r.stdout or "").splitlines()
    if not lines:
        return None
    starts = [i for i, ln in enumerate(lines) if 'msg="server config"' in ln]
    if starts:
        lines = lines[starts[-1]:]
    found = {"devices": [], "dropped": []}
    for ln in lines:
        kind = "devices" if 'msg="inference compute"' in ln else \
            "dropped" if "dropping integrated GPU" in ln else None
        if not kind:
            continue
        fields = {k: clean_text(v[1:-1] if v.startswith('"') else v)[:120]
                  for k, v in _LOG_FIELD.findall(ln)}
        found[kind].append({k: fields.get(k, "") for k in
                            ("library", "name", "description", "type", "total", "available")})
    return found


def describe_devices(found):
    """One line per device Ollama found, for doctor."""
    out = []
    for d in found["devices"]:
        if d["library"].lower() == "cpu":
            out.append("CPU only")
            continue
        what = d["description"] or d["name"] or "?"
        kind = f", {d['type']}" if d["type"] else ""
        room = f": {d['available']} free of {d['total']}" if d["total"] else ""
        out.append(f"{d['library']} {what}{kind}{room}")
    return out


def igpu_turned_off(cfg):
    """True if OLLAMA_IGPU_ENABLE is set to a value Ollama reads as false. Ollama strips
    spaces and quotes, then uses Go's ParseBool: only these mean false, and anything it
    can't read counts as true."""
    value = str(cfg["ollama_env"].get("OLLAMA_IGPU_ENABLE", "")).strip().strip("\"'")
    return value in ("0", "f", "F", "false", "FALSE", "False")


def only_one_gpu():
    """True if the PC has a single graphics device of any make (read from the PCI bus, so
    a card whose driver shows no screen device still counts)."""
    return sum(_read_text(d / "class").strip().startswith("0x03")
               for d in PCI_DIR.glob("*")) == 1


def cpu_only_advice(ollama):
    """Why Ollama put nothing on the GPU, from its own log, and what to do about it."""
    cfg = ollama.cfg
    try:
        found = ollama_devices(ollama.unit) if cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT \
            else None
    except Exception:
        found = None
    if found and found["dropped"]:
        if igpu_turned_off(cfg):
            return ("Ollama ignored the GPU because it's an integrated one and "
                    "OLLAMA_IGPU_ENABLE is set to off. Turn it on: "
                    "gpu-yield config env.OLLAMA_IGPU_ENABLE 1")
        return ("Ollama ignored the GPU because it's an integrated one. Let it use it: "
                "gpu-yield config env.OLLAMA_IGPU_ENABLE 1")
    if resolve_backend(cfg) == "vulkan":
        return ("Ollama found no usable GPU through Vulkan. Run gpu-yield doctor: it shows "
                "what Ollama found, and checks the Vulkan driver")
    return ("Run gpu-yield doctor; if it doesn't show a fix, try the other backend: "
            "gpu-yield setup --backend vulkan --reinstall")


def placement_note(ollama, model, share):
    """(is_problem, message) describing how much of the model is in VRAM."""
    if share is None or share >= 100:
        return False, ""
    if share == 0:
        return True, ("the model is running entirely on the CPU, so the GPU backend isn't "
                      "working. " + cpu_only_advice(ollama))
    if ollama.is_moe(model):
        return False, (f"{100 - share}% of this mixture-of-experts model is in system RAM. "
                       "That's expected for models bigger than VRAM: expert weights go to RAM "
                       "first, so generation stays usable, but long prompts are processed "
                       "more slowly.")
    return True, (f"{100 - share}% of this dense model spilled to system RAM, so it will be slow. "
                  "Lower context_length or pick a smaller model.")


def models_dir(cfg):
    """Where Ollama keeps models: OLLAMA_MODELS if set in the config, else its default."""
    custom = cfg["ollama_env"].get("OLLAMA_MODELS")
    if not custom:
        return HOME / ".ollama/models"
    # Resolved the same way for everything that uses it: the service file (systemd doesn't
    # expand ~), the private Ollama for paused downloads, and commands run from any folder.
    p = Path(custom).expanduser()
    p = p if p.is_absolute() else HOME / p
    # Before 1.13.8 the service got "~/x" as written, which systemd doesn't expand, so the
    # AI kept its models in a folder literally named ~ in the home folder. Where that's
    # the one with models, keep using it rather than lose them (doctor says to move them).
    literal = HOME / custom
    if custom.startswith("~") and literal != p and (literal / "manifests").is_dir() \
            and not (p / "manifests").is_dir():
        return literal
    return p


def models_free_space(path):
    """Free bytes on the filesystem that holds `path` (only that drive, not every drive
    in the PC). Measured at the nearest folder that exists, since the model folder is
    only created by the first download."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def tilde(path):
    try:
        return "~/" + str(Path(path).relative_to(HOME))
    except ValueError:
        return str(path)


DRM_DIR = Path("/sys/class/drm")
SHARED_PROMPT_CACHE_MIB = 512      # llama-server's RAM prompt cache on shared-memory chips
SHARED_VRAM_BELOW = 2 * 2**30      # a fixed GPU slice this small means shared memory
SHARED_OS_RESERVE = 3 * 2**30      # shared memory kept back for Linux itself
SHARED_MIN_FREE = 3 * 2**30 // 4   # less than this available after a load: too big


def gpu_used(m):
    """Memory the GPU is using: its VRAM, plus borrowed system memory on shared chips."""
    m = m or {}
    return m.get("gpu_used", m.get("vram_used"))


def shared_memory_gpu():
    """True on a chip whose GPU shares system memory (BC-250, APUs)."""
    return bool((memory_readings() or {}).get("shared"))


def mem_available():
    m = re.search(r"^MemAvailable:\s+(\d+) kB", _read_text(Path("/proc/meminfo")), re.M)
    return int(m.group(1)) * 1024 if m else None


def shared_pool():
    """All the memory a shared-memory chip's GPU and Linux share: RAM plus any BIOS slice
    over 512 MB (which sits outside MemTotal)."""
    total = total_ram()
    if not total:
        return None
    vram = (memory_readings() or {}).get("vram_total") or 0
    return total + max(0, vram - 2**29)


def shared_budget():
    """Biggest model file a shared-memory chip can take: all memory minus room for Linux
    and the model's context (the BC-250 health check's own lines: ~12.5 GB of 16)."""
    pool = shared_pool()
    return pool - SHARED_OS_RESERVE if pool else None


def is_bc250():
    """The AMD BC-250 board (Cyan Skillfish, PCI device 0x13fe)."""
    for dev in DRM_DIR.glob("card*/device"):
        if _read_text(dev / "vendor").strip() == "0x1002" and \
                _read_text(dev / "device").strip() == "0x13fe":
            return True
    return False


def memory_readings():
    """Actual memory use, from the GPU driver and the kernel (not Ollama's estimate):
    VRAM, system RAM the driver has mapped for the GPU (GTT), and RAM. Bytes, or None."""
    gpu = None
    for dev in DRM_DIR.glob("card*/device"):
        try:
            total = int(_read_text(dev / "mem_info_vram_total"))
            used = int(_read_text(dev / "mem_info_vram_used"))
        except ValueError:
            continue
        if gpu is None or total > gpu["vram_total"]:
            try:
                gtt = int(_read_text(dev / "mem_info_gtt_used"))
            except ValueError:
                gtt = None
            try:
                gtt_total = int(_read_text(dev / "mem_info_gtt_total"))
            except ValueError:
                gtt_total = None
            gpu = {"vram_used": used, "vram_total": total, "gtt_used": gtt, "gtt_total": gtt_total,
                   "bc250": _read_text(dev / "device").strip() == "0x13fe"}
    info = dict(re.findall(r"^(\w+):\s+(\d+) kB", _read_text(Path("/proc/meminfo")), re.M))
    ram = None
    if "MemTotal" in info and "MemAvailable" in info:
        total = int(info["MemTotal"]) * 1024
        ram = {"ram_used": total - int(info["MemAvailable"]) * 1024, "ram_total": total}
    if not gpu and not ram:
        return None
    m = {**(gpu or {}), **(ram or {})}
    # A chip that shares system memory with its GPU (BC-250, APUs) has only a small
    # fixed slice of "VRAM"; the model lives in system memory the GPU borrows (GTT).
    # (A small AMD slice next to an NVIDIA or Intel card is an integrated GPU nobody
    # uses for the AI, so that isn't shared mode.)
    other_gpu = any(_read_text(d / "vendor").strip() not in ("", "0x1002")
                    and _read_text(d / "class").strip().startswith("0x03")
                    for d in DRM_DIR.glob("card*/device"))
    m["shared"] = bool(gpu and (gpu.pop("bc250", False) or
                                (gpu["vram_total"] < SHARED_VRAM_BELOW and not other_gpu)))
    m.pop("bc250", None)
    borrowed = (gpu["gtt_used"] or 0) if gpu and m["shared"] else 0
    m["gpu_used"] = gpu["vram_used"] + borrowed if gpu else None
    return m


_FDINFO_VRAM = [re.compile(rf"^drm-{k}-vram:\s*(\d+)\s*([KMG]iB)?", re.M)
                for k in ("memory", "resident", "total")]      # older and newer kernels
_UNITS = {None: 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}


_FDINFO_GTT = [re.compile(rf"^drm-{k}-gtt:\s*(\d+)\s*([KMG]iB)?", re.M)
               for k in ("memory", "resident", "total")]


def _fdinfo_bytes(patterns, info):
    for pattern in patterns:
        m = pattern.search(info)
        if m:
            return int(m.group(1)) * _UNITS[m.group(2)]
    return None


def fdinfo_vram(info, gtt=False):
    """(GPU client id or None, bytes of VRAM, PCI device or None) from one
    /proc/PID/fdinfo/FD, or None if it isn't a GPU file with VRAM accounting. With
    `gtt`, borrowed system memory counts too (shared-memory chips keep models there)."""
    vram = _fdinfo_bytes(_FDINFO_VRAM, info)
    if vram is None:
        return None
    if gtt:
        vram += _fdinfo_bytes(_FDINFO_GTT, info) or 0
    cid = re.search(r"^drm-client-id:\s*(\d+)", info, re.M)
    pdev = re.search(r"^drm-pdev:\s*(\S+)", info, re.M)
    return (cid.group(1) if cid else None), vram, pdev.group(1) if pdev else None


def main_gpu_pdev():
    """PCI address of the card with the most VRAM (the one memory_readings reports), so
    an integrated GPU's memory isn't added in."""
    best = (0, None)
    for dev in DRM_DIR.glob("card*/device"):
        try:
            total = int(_read_text(dev / "mem_info_vram_total"))
        except ValueError:
            continue
        if total > best[0]:
            best = (total, dev.resolve().name)
    return best[1]


def vram_holders(min_bytes=64 * 2**20, proc="/proc", pdev=None, gtt=None):
    """Programs holding video memory, biggest first: [(pid, name, bytes)], from the
    driver's own per-program accounting. Only programs this user may look at, which on
    a gaming PC includes Steam, its interface and its games. Costs a scan of /proc, so
    it runs on request, never in the 2 s loop."""
    out = []
    pdev = pdev or main_gpu_pdev()
    gtt = shared_memory_gpu() if gtt is None else gtt
    try:
        entries = sorted((e.name for e in os.scandir(proc) if e.name.isdigit()), key=int)
    except OSError:
        return out
    seen = set()          # a GPU client passed to a child process is listed under the first
    for pid in entries:
        clients = {}
        try:
            fds = os.listdir(f"{proc}/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                if not os.readlink(f"{proc}/{pid}/fd/{fd}").startswith("/dev/dri/"):
                    continue
            except OSError:
                continue
            found = fdinfo_vram(_read_text(Path(f"{proc}/{pid}/fdinfo/{fd}")), gtt)
            if not found or (pdev and found[2] and found[2] != pdev):
                continue
            key = (found[2], found[0]) if found[0] else (pid, fd)
            if key not in seen:      # several open files can share one GPU client
                seen.add(key)
                clients[key] = found[1]
        total = sum(clients.values())
        if total >= min_bytes:
            name = _read_text(Path(f"{proc}/{pid}/comm")).strip() or "?"
            out.append((int(pid), name, total))
    return sorted(out, key=lambda h: -h[2])


def size_text(b):
    return f"{b / 2**30:.1f} GB" if b >= 2**30 else f"{max(1, round(b / 2**20))} MB"


def holders_text(holders, limit=4):
    """'gamescope-wl 900 MB, steamwebhelper 210 MB'."""
    return ", ".join(f"{name} {size_text(b)}" for _, name, b in holders[:limit])


def wait_vram_settled(timeout=10.0, stop=None):
    """After Ollama stops: wait until the driver's VRAM reading stops falling (the driver
    can take a moment to hand memory back). Returns the settled reading, or None."""
    end, last, steady = time.monotonic() + timeout, None, 0
    while time.monotonic() < end:
        used = gpu_used(memory_readings())
        if used is None:
            return None
        steady = steady + 1 if last is not None and abs(used - last) < 32 * 2**20 else 0
        if steady >= 3:
            return used
        last = used
        if stop is not None and stop.wait(0.3):
            break
        if stop is None:
            time.sleep(0.3)
    return last


# Ollama's own list of out-of-memory messages (llm/status.go), plus the GPU libraries'.
OOM_RE = re.compile(r"out[- _]of[- _](device[- _])?memory|outofdevicememory|erroroutofmemory|"
                    r"failed to allocate|allocation failed|unable to allocate|insufficient memory|"
                    r"not enough memory|failed to reserve graph|requires more system memory|"
                    r"(cuda|hip)Malloc failed", re.I)


def memory_line(m):
    """'GPU 15.1 / 16.0 GB · RAM 9.8 / 31.3 GB (+2.3 GB of RAM mapped for the GPU)', or on
    a shared-memory chip 'shared memory 13.2 / 15.5 GB, 11.8 GB of it used by the GPU'."""
    if not m:
        return ""
    g = lambda b: f"{b / 2**30:.1f}"      # GiB: how cards and RAM are sold ("16 GB")
    if m.get("shared") and m.get("ram_total"):
        return (f"shared memory {g(m['ram_used'])} / {g(m['ram_total'])} GB, "
                f"{g(m.get('gtt_used') or 0)} GB of it used by the GPU")
    parts = []
    if m.get("vram_total"):
        parts.append(f"GPU {g(m['vram_used'])} / {g(m['vram_total'])} GB")
    if m.get("ram_total"):
        parts.append(f"RAM {g(m['ram_used'])} / {g(m['ram_total'])} GB")
    line = " · ".join(parts)
    if m.get("gtt_used") and m["gtt_used"] > 2**30:
        line += f" (+{g(m['gtt_used'])} GB of RAM mapped for the GPU)"
    return line


SPEED_FILE = STATE_DIR / "speed-tests.json"
SPEED_TOPICS = ("the history of lighthouses", "how bread rises", "the water cycle",
                "why the sky is blue", "how bicycles stay upright", "the life of honeybees",
                "how a refrigerator works", "the tides", "how vaccines train the immune system",
                "the invention of the printing press")


def verified_fit(models, target, context, digest=None, strict=False):
    """The target is fully on the GPU at this context. Older Ollama versions don't report
    the context; `strict` (calibration, which compares contexts) requires it."""
    return fits(models) and any(same_model(tag_name(m), target) and
                                (m.get("context_length") == context or
                                 not strict and m.get("context_length") is None) and
                                (not digest or not m.get("digest") or m["digest"] == digest)
                                for m in models)
