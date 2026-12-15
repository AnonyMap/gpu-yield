def cmd_speed(args):
    cfg = load_config()
    st = read_status() or {}
    if st.get("state") != "ai" or not str(st.get("model_status", "")).startswith("ready"):
        die("the speed test needs the AI running with its model loaded (no game, not paused)")
    name = st.get("loaded_name") or cfg["model"]
    if (st.get("in_use") or (st.get("last_used") and time.time() - st["last_used"] < 120)) \
            and not args.force:
        die("the AI is in use. A speed test makes waiting requests queue behind it and clears "
            "the conversation Ollama has cached. Run it later, or add --force")
    print(f"Testing {cfg['model']} at context {cfg['context_length']}: "
          "reading about 2,000 tokens, then writing 128...")
    try:
        res = speed_test(Ollama(cfg), name, cfg["context_length"], label=cfg["model"])
    except urllib.error.HTTPError as e:
        die(http_error_detail(e))
    except Exception as e:
        die(str(e) or e.__class__.__name__)
    save_speed_result(res)
    print(f"Reading: {res['read_tps']:>8} tokens/s  ({res['prompt_tokens']} tokens)")
    print(f"Writing: {res['write_tps']:>8} tokens/s  ({res['gen_tokens']} tokens)")
    seen, others = {cfg["model"]}, []
    for r in load_speed_results()[1:]:
        if r.get("model") not in seen:
            seen.add(r.get("model"))
            others.append(r)
    if others:
        print("\nEarlier tests of other models:")
        for r in others[:5]:
            print(f"  {r['model']:<24} reading {r['read_tps']:>7}  writing {r['write_tps']:>6} tokens/s"
                  f"  (context {r.get('context_length')}, {ago(time.time() - r['at'])} ago)")


def busy_reason(st, ai_only=False):
    """What a watcher restart would cut off right now (from its status file), or "".
    ai_only: only what a restart of the AI alone would cut off (not a download running in
    the private Ollama, started while paused)."""
    st = st or {}
    busy = [d.get("name") for d in st.get("downloads") or [] if d.get("state") == "running"
            and not (ai_only and d.get("helper"))]
    if busy:
        return f"a download ({', '.join(map(str, busy))})"
    if (st.get("speed") or {}).get("state") == "running":
        return "a speed test"
    return ""


def watcher_busy(idle_minutes=0, loading=True):
    """A download or speed test is running; with idle_minutes, also an app using the AI
    now or within that many minutes, or (if `loading`) a model loading."""
    st = read_status() or {}
    if busy_reason(st):
        return True
    if not idle_minutes:
        return False
    last = st.get("last_used")
    return bool(st.get("in_use") or (isinstance(last, (int, float))
                                     and time.time() - last < idle_minutes * 60)
                or (loading and str(st.get("model_status", "")).startswith(("loading", "starting"))))


def cmd_restart(args):
    st = read_status()
    if user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode or not st:
        die(f"gpu-yield isn't running (start it: systemctl --user start {WATCHER_UNIT})")
    running = str(st.get("version") or "0")
    if parse_version(running) < parse_version("1.10.0"):
        # Older watchers don't handle the signal; it would stop them instead.
        die(f"the running watcher is version {running}, which can't restart the AI on its own. "
            f"Load this version first: systemctl --user restart {WATCHER_UNIT}")
    if st.get("state") != "ai":
        print(f"The AI is off right now ({STATE_TEXT.get(st.get('state'), st.get('state'))}); "
              "it loads fresh when it comes back. Nothing to restart.")
        return
    if st.get("restarting"):
        print("Already restarting; follow it with: gpu-yield status")
        return
    if busy_reason(st, ai_only=True):
        die(f"{busy_reason(st, ai_only=True)} is running; restarting would cut it off. Try again "
            "when it's done.")
    main = user_systemctl("show", "-p", "MainPID", "--value", WATCHER_UNIT).stdout.strip()
    pid = st.get("pid")
    if not main.isdigit() or int(main) != pid:
        die(f"couldn't confirm which process is the watcher; try: systemctl --user restart {WATCHER_UNIT}")
    count, t0 = st.get("restart_count", 0), time.time()
    os.kill(pid, signal.SIGUSR1)
    print("Restarting: unloading the model and freeing GPU memory...")
    shown, end = set(), time.time() + 240
    while time.time() < end:
        time.sleep(1)
        st = read_status() or {}
        for e in reversed(st.get("events") or []):
            key = (e.get("at"), e.get("text"))
            if isinstance(e.get("at"), (int, float)) and e["at"] >= t0 and key not in shown:
                shown.add(key)
                print("  " + str(e.get("text")))
        if st.get("pid") != pid or (time.time() - t0) % 10 < 1 and \
                user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode:
            die("the watcher stopped while restarting; see: journalctl --user -u gpu-yield")
        if st.get("restart_count", 0) <= count or st.get("restarting"):
            continue                       # not picked up yet, or still going
        status = str(st.get("model_status", ""))
        if st.get("state") != "ai":
            print(f"Stopped waiting: {STATE_TEXT.get(st.get('state'), st.get('state'))}.")
            return
        if status.startswith("ready"):
            print("Done: " + status)
            return
        if status.startswith("stopped:"):       # a game or a pause came first; that's fine
            print(f"Stopped waiting: {status[9:]}; the model loads fresh when the AI comes back.")
            return
        print(status)
        sys.exit(0 if status.startswith("no model") else 1)
    die("still not loaded after 4 minutes; see: gpu-yield status")


def cmd_pause(args):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.touch()
    print("Paused. The AI stays off until: gpu-yield resume")


def cmd_resume(args):
    if PAUSE_FILE.exists():
        PAUSE_FILE.unlink()
        print("Resumed. The model will load in a few seconds if no game is running.")
    else:
        print("Not paused.")


def _version_tuple(text):
    nums = re.findall(r"\d+", text or "")[:3]
    return tuple(int(n) for n in nums + ["0"] * (3 - len(nums)))


def bc250_checks(cfg, ollama=None):
    """The BC-250 board's own pitfalls, from the community's experience (the project's
    bc250-check.sh): [(kind, message)] with kind "ok", "bad" or "note". Read-only:
    gpu-yield never changes kernel, BIOS or governor settings, it only says what to do."""
    out = []
    add = lambda kind, msg: out.append((kind, msg))
    cmdline = _read_text(Path("/proc/cmdline"))

    kv = _version_tuple(os.uname().release)
    if (6, 15, 0) <= kv <= (6, 15, 6) or (6, 17, 8) <= kv <= (6, 17, 10):
        add("bad", f"kernel {os.uname().release} is in a known-bad range for the BC-250 "
                   "(6.15.0-6.15.6, 6.17.8-6.17.10); use 6.19.x or 6.18.18+ LTS")
    elif kv < (6, 18, 18):
        add("note", f"kernel {os.uname().release}: 6.18.18+ LTS or 6.19.x is recommended")
    else:
        add("ok", f"kernel {os.uname().release}")

    pl = _read_text(Path("/sys/module/ttm/parameters/pages_limit")).strip()
    if pl.isdigit():
        if int(pl) >= 3959290:
            add("ok", f"GPU memory limit ttm.pages_limit = {pl} ({size_text(int(pl) * 4096)})")
        else:
            add("bad", f"ttm.pages_limit = {pl} caps GPU memory at {size_text(int(pl) * 4096)}: "
                       "bigger models load, then fail or hang. Set ttm.pages_limit=4194304")
    sources = {}
    m = re.search(r"ttm\.pages_limit=(\d+)", cmdline)
    if m:
        sources["kernel command line"] = m.group(1)
    for d in ("/etc/modprobe.d", "/etc/tmpfiles.d", "/usr/lib/tmpfiles.d"):
        for f in sorted(Path(d).glob("*.conf")) if Path(d).is_dir() else []:
            for line in _read_text(f).splitlines():
                if line.lstrip().startswith("#") or "pages_limit" not in line:
                    continue
                # modprobe.d: "options ttm pages_limit=N [more=...]";
                # tmpfiles.d: "w /sys/module/ttm/parameters/pages_limit - - - - N"
                m = re.search(r"\bpages_limit=(\d+)", line) or \
                    re.search(r"/pages_limit\s.*?(\d{5,})\s*$", line.strip())
                if m:
                    sources[str(f)] = m.group(1)
    if len(set(sources.values())) > 1:
        add("bad", "ttm.pages_limit is set to different values in " + ", ".join(
            f"{k} ({v})" for k, v in sources.items()) + "; the tmpfiles.d setting wins last. "
            "Make them all 4194304")

    # TTM keeps GPU memory that was freed in a pool for reuse, by default up to half of RAM.
    # Linux frees it when memory runs short, but until then counts it as used, so after a
    # model unloads the board looks fuller than it is (and gpu-yield's low-memory check
    # can act on that). A 1 GiB pool keeps the reuse without the false alarm.
    pool = _read_text(Path("/sys/module/ttm/parameters/page_pool_size")).strip()
    if pool.isdigit() and (int(pool) == 0 or int(pool) > 262144):
        size = f"{size_text(int(pool) * 4096)}" if int(pool) else "half the memory (the default)"
        add("note", f"TTM may keep up to {size} of freed GPU memory pooled, which Linux reports "
                    "as in use until it's needed. To keep free-memory readings honest, add "
                    "ttm.page_pool_size=262144 (1 GiB) to the kernel options")

    mem = memory_readings() or {}
    if mem.get("vram_total", 0) > 1.1e9:
        add("bad", f"the BIOS gives the GPU a fixed {size_text(mem['vram_total'])}, leaving "
                   f"{size_text(mem.get('ram_total', 0))} for Linux, the model and its context to "
                   "share" + (", so models over ~7 GB can't fit" if mem.get("ram_total", 2**40) < 10e9
                              else "") + ". Set 512MB dynamic VRAM in the BIOS (it may need the "
                   "community-patched BIOS)")
    if mem.get("gtt_total"):
        (add("ok", f"the GPU can use {size_text(mem['gtt_total'])} of shared memory")
         if mem["gtt_total"] >= 15e9 else
         add("bad", f"the GPU can only use {size_text(mem['gtt_total'])} of shared memory: "
                    "set ttm.pages_limit=4194304"))

    if re.search(r"\b(amd_)?iommu=off\b", cmdline):
        add("ok", "IOMMU off")
    elif any(Path("/sys/class/iommu").glob("*")):
        add("bad", "IOMMU is on: turn it off in the BIOS (a known source of BC-250 instability)")

    env = dict(os.environ, **cfg["ollama_env"])
    if "HSA_OVERRIDE_GFX_VERSION" in env:
        add("bad", "HSA_OVERRIDE_GFX_VERSION is set: pretending to be another GPU risks wrong "
                   "results and freezes on this board. Remove it")
    if Path("/opt/rocm").is_dir():
        add("note", "ROCm is installed in /opt/rocm. Newer ROCm can hard-freeze this board; "
                    "gpu-yield uses Vulkan here, so make sure nothing else uses ROCm")

    try:
        vk = run(["vulkaninfo", "--summary"], timeout=20) if shutil.which("vulkaninfo") else None
    except (OSError, subprocess.TimeoutExpired):
        vk = None
    if vk and vk.returncode == 0:
        if re.search(r"llvmpipe", vk.stdout, re.I) and not re.search(r"gfx1013", vk.stdout, re.I):
            add("bad", "Vulkan only sees llvmpipe (software rendering): the AI would run on the "
                       "CPU. Check the Mesa/RADV install")
        mesa = re.search(r"Mesa (\d+\.\d+(?:\.\d+)?)", vk.stdout)
        if mesa and _version_tuple(mesa.group(1)) < (25, 1, 0):
            add("note", f"Mesa {mesa.group(1)}: 25.1+ is needed for flash attention, which "
                        "8-bit context storage (q8_0) relies on")
    elif not shutil.which("vulkaninfo"):
        add("note", "vulkaninfo isn't installed (package vulkan-tools), so the Vulkan driver "
                    "can't be checked")

    gov = next((u for u in ("cyan-skillfish-governor-smu", "cyan-skillfish-governor",
                            "oberon-governor")
                if run(["systemctl", "is-active", "--quiet", u]).returncode == 0), None)
    if gov:
        add("ok", f"GPU clock governor running ({gov})")
    else:
        add("bad", "no GPU clock governor running: install and enable "
                   "cyan-skillfish-governor-smu, the only working clock and voltage control "
                   "on this GPU (a stable baseline is 1500 MHz at 900 mV)")
    for conf in (Path("/etc/cyan-skillfish-governor-smu/config.toml"),
                 Path("/etc/cyan-skillfish-governor/config.toml")):
        text = _read_text(conf)
        mvs = [int(v) for v in re.findall(r"\[\s*\d{3,4}\s*,\s*(\d{3,4})\s*\]", text)]
        if mvs and min(mvs) < 700:
            add("bad", f"{conf}: a voltage point of {min(mvs)} mV locks the GPU at 1500 MHz; "
                       "keep every point at 700 mV or more")
        rng = re.search(r"^\[frequency-range\](.*?)(^\[|\Z)", text, re.M | re.S)
        body = "\n".join(line.split("#", 1)[0] for line in rng.group(1).splitlines()) if rng else ""
        if re.search(r"\d\s*mhz", body, re.I):
            add("bad", f"{conf}: an 'MHz' suffix in [frequency-range] breaks the governor's "
                       "parser; use bare numbers")

    swap = sum(int(line.split()[2]) * 1024 for line in _read_text(Path("/proc/swaps")).splitlines()[1:]
               if len(line.split()) > 2 and "zram" not in line.split()[0])
    zram = sum(int(_read_text(z).strip() or 0) for z in Path("/sys/block").glob("zram*/disksize"))
    if swap < 8 * 2**30:
        add("note", f"disk swap is {size_text(swap) if swap else 'none'}: a 16 GB swapfile on the "
                    "NVMe is a safety net for memory peaks while a model loads")
    if zram > 4 * 2**30:
        add("note", f"zram is {size_text(zram)}: it lives in the same 16 GB as the model. "
                    "About 2 GB is plenty")
    if not any(JOURNAL_DIR.glob("*")):
        add("bad", "the system journal isn't kept across reboots, so a crash leaves no evidence: "
                   "sudo mkdir -p /var/log/journal && sudo systemctl restart systemd-journald")

    kvtype = cfg["ollama_env"].get("OLLAMA_KV_CACHE_TYPE", "q8_0")
    if kvtype == "q4_0" and ollama is not None and cfg["model"]:
        try:
            info = ollama.request("/api/show", {"model": cfg["model"]}, timeout=10).get("model_info", {})
            heads = next((v for k, v in info.items() if k.endswith(".attention.head_count_kv")), None)
            heads = min(h for h in heads if h) if isinstance(heads, list) else heads
        except Exception:
            heads = None
        if heads and heads <= 4:
            add("bad", f"{cfg['model']} has only {heads} KV heads, and 4-bit context storage "
                       "(q4_0) can wreck such models' answers: gpu-yield config "
                       "env.OLLAMA_KV_CACHE_TYPE q8_0")
    add("note", "for crash history, temperatures and the back-side memory chips, run the "
                "community BC-250 health check (bc250-check.sh)")
    return out


def cmd_doctor(args):
    cfg = load_config()
    problems = 0

    def ok(msg):
        print(f"  ok    {msg}")

    def bad(msg):
        nonlocal problems
        problems += 1
        print(f"  FIX   {msg}")

    def note(msg):
        print(f"        {msg}")

    print(f"gpu-yield {VERSION}, Python {platform.python_version()}")
    note(f"Network profile {cfg['network_profile']}, "
         f"status {'HTTPS' if cfg['tls_cert'] else 'HTTP'} on {page_port(cfg) or 'disabled'}, "
         f"private display {cfg['private_status']}")
    if cfg["network_profile"] == "restricted":
        note(f"TLS inference port {cfg['gateway_port']}, {len(cfg['clients'])} named clients")
    try:
        tls_context(cfg)
    except (OSError, ValueError) as e:
        bad(f"TLS certificate or key failed to load: {e}")
    if tomllib is None:
        bad("Python 3.11+ required")
    if user_systemctl("show-environment").returncode:
        bad("systemd user manager not reachable (run as your normal user, not root)")
    if user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0:
        ok("watcher service running")
    else:
        bad(f"watcher not running: systemctl --user enable --now {WATCHER_UNIT}")
    linger = run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger", "--value"]).stdout.strip()
    (ok if linger == "yes" else bad)(f"linger {'enabled' if linger == 'yes' else 'disabled: loginctl enable-linger'}"
                                       " (services start at boot without waiting for login)")

    if cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT:
        if OLLAMA_BIN.exists():
            ver = run([str(OLLAMA_BIN), "--version"]).stdout.strip().splitlines()
            ok(f"Ollama installed: {ver[-1] if ver else OLLAMA_BIN}")
        else:
            bad("Ollama not installed: gpu-yield setup")
    custom = cfg["ollama_env"].get("OLLAMA_MODELS", "")
    if custom.startswith("~") and models_dir(cfg) == HOME / custom:
        want = Path(custom).expanduser()
        bad(f"your models are in {HOME / custom} (a folder literally named ~, from before "
            f"1.13.8), not in {want}. To move them: gpu-yield pause, move everything in the "
            f"first folder into the second, then systemctl --user restart {WATCHER_UNIT} and "
            "gpu-yield resume")
    if run(["systemctl", "is-active", "--quiet", "ollama.service"]).returncode == 0:
        bad("a system-wide ollama.service is running and competes for the port: "
            "sudo systemctl disable --now ollama.service")
    if is_bc250():
        print("  BC-250 board detected:")
        for kind, msg in bc250_checks(cfg, Ollama(cfg)):
            {"ok": ok, "bad": bad, "note": note}[kind](msg)
    backend, targets = resolve_backend(cfg), gpu_targets()
    gpus = ", ".join(sorted(targets)) or "no AMD GPU found"
    note(f"GPU: {gpus}; backend {backend}" + (" (chosen automatically)" if cfg["backend"] == "auto" else ""))
    if backend_installed(cfg) is False:
        bad("the ROCm backend is chosen but its download isn't installed, so Ollama uses "
            "Vulkan for now. Install it with: gpu-yield setup --reinstall")
    if backend == "rocm" and targets and not targets & ROCM_TARGETS:
        bad(f"ROCm doesn't support {gpus}, so Ollama would run on the CPU. "
            "Set backend to auto or vulkan: gpu-yield config backend auto, then "
            "gpu-yield setup --reinstall")
    if backend == "rocm":
        kfd = Path("/dev/kfd")
        if kfd.exists() and os.access(kfd, os.R_OK | os.W_OK):
            ok("/dev/kfd accessible (ROCm)")
        else:
            bad("/dev/kfd missing or not accessible: ROCm will fall back to CPU. "
                "Try backend = \"vulkan\" or add yourself to the render group")
    try:
        found = ollama_devices(MANAGED_OLLAMA_UNIT) if cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT \
            else None
    except Exception:
        found = None
    if found and (found["devices"] or found["dropped"]):
        gpus_seen = [d for d in found["devices"] if d["library"].lower() != "cpu"]
        (ok if gpus_seen else bad)("Ollama found at its last start: "
                                   + ("; ".join(describe_devices(found)) or "nothing"))
        for d in found["dropped"]:
            what = d["description"] or d["name"] or "an integrated GPU"
            msg = f"Ollama ignored {what} because it's integrated"
            if gpus_seen:
                note(msg + " (normal next to a graphics card)")
            else:
                bad(msg + ": gpu-yield config env.OLLAMA_IGPU_ENABLE 1")
    renders = list(Path("/dev/dri").glob("renderD*"))
    if renders and all(os.access(r, os.R_OK | os.W_OK) for r in renders):
        ok("GPU render node accessible")
    else:
        bad("GPU render node not accessible")

    games = scan_games(cfg)
    note(f"games detected right now: {', '.join(sorted(set(games.values()))) or 'none'}")
    st = read_status()
    if st and st.get("state") == "ai":
        o = Ollama(cfg)
        if o.ready():
            ok(f"Ollama answering on port {cfg['port']}")
            models = o.loaded() or []
            if models:
                share = gpu_share(models)
                ctx = models[0].get("context_length")
                problem, msg = placement_note(o, models[0].get("name"), share)
                if msg and shared_memory_gpu() and share:
                    msg = (f"{100 - share}% of it runs on the CPU, because Ollama sees less GPU "
                           "memory than the board has; it will be slow. Check the GPU memory "
                           "limit (ttm.pages_limit) above")
                (bad if problem else ok)(f"{models[0].get('name')} loaded, {share}% on GPU"
                                         + (f", context {ctx}" if ctx else ""))
                if msg:
                    note(msg)
            else:
                bad(f"no model loaded ({st.get('model_status')})")
            if st.get("notice"):
                bad(st["notice"])
        else:
            bad("Ollama not answering; see journalctl --user -u gpu-yield-ollama")
    elif st:
        note(f"state: {STATE_TEXT.get(st.get('state'))}; Ollama checks skipped")
    mem = memory_readings()
    if mem:
        note("memory (from the driver, not Ollama): " + memory_line(mem))
    if cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT:
        limit = effective_ram_limit(cfg)
        note(f"Ollama's RAM limit: {size_text(limit) if limit else 'none'}; kept out of swap, "
             "and stopped first if RAM runs out")
    note("models that don't fit in GPU memory: " + (
        "unloaded (ROCm); gpu-yield goes back to the last model that fit" if guards_gpu_fit(cfg)
        else "allowed (allow_partial_gpu = true)" if cfg["allow_partial_gpu"]
        else "refused or unloaded (shared memory: running it out freezes the board)"
        if guards_shared_fit(cfg)
        else "allowed with a warning (Vulkan: it only costs speed)"))
    holders = vram_holders()
    if holders:
        note("GPU memory by program: " + holders_text(holders, 6))

    ip, net = lan_address()
    local = cfg["network_profile"] == "local"
    restricted = cfg["network_profile"] == "restricted"
    endpoint = cfg["gateway_port"] if restricted else cfg["port"]
    if local:
        ip = "127.0.0.1"
    if not local and run(["systemctl", "is-active", "--quiet", "firewalld"]).returncode == 0:
        ports = " and ".join(str(p) for p in (endpoint, page_port(cfg)) if p)
        note(f"firewalld is active; ports {ports} must be open to {net or 'your LAN'} "
             "(gpu-yield firewall does this)")
        # Ollama answers on IPv6 too. Reading the rules usually works without sudo.
        rules = run(["firewall-cmd", "--list-rich-rules"])
        has_v6 = any('family="ipv6"' in r and f'port="{cfg["port"]}"' in r and "reject" in r
                     for r in rules.stdout.splitlines())
        public_v6 = []
        for a in re.findall(r"inet6 ([0-9a-fA-F:]+)/", run(["ip", "-6", "addr", "show",
                                                           "scope", "global"]).stdout):
            try:
                if ipaddress.ip_address(a).is_global:      # not fd00::/8 and the like
                    public_v6.append(a)
            except ValueError:
                pass
        if rules.returncode:
            note("couldn't read the firewall rules without sudo, so the IPv6 check was "
                 "skipped (gpu-yield firewall adds what's needed)")
        elif not restricted and not has_v6 and public_v6:
            bad(f"Ollama's port {cfg['port']} also answers on this PC's IPv6 addresses, which "
                "can be reachable from outside your network: run gpu-yield firewall to limit "
                "it to local addresses")
    note(f"Hermes base_url: {'https' if restricted else 'http'}://{ip or '<this-pc-ip>'}:{endpoint}/v1")
    if page_port(cfg):
        note(f"status page: {'https' if cfg['tls_cert'] else 'http'}://{ip or socket.gethostname()}:{cfg['status_port']}/")
    else:
        note("status page: off (turn on with: gpu-yield config status_page true)")
    dev, mac, wireless = nic_info()
    if dev:
        supported, current = wol_state(dev, wireless)
        if wireless and supported == "":
            state = "not supported by this Wi-Fi card"
        elif current:
            state = "on" if "g" in current else "off (turn on: gpu-yield wol)"
        else:
            state = "unknown (gpu-yield wol)"
        note(f"{'Wake on Wireless LAN' if wireless else 'Wake-on-LAN'}: {state}; {dev} {mac or ''}")
    print("All good." if problems == 0 else f"{problems} thing(s) to fix.")
