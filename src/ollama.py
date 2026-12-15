# ------------------------------------------------------------------------------ Ollama

# GPU targets Ollama's ROCm build supports on Linux. Anything else uses Vulkan.
ROCM_TARGETS = {"gfx906", "gfx908", "gfx90a", "gfx942", "gfx1030", "gfx1100", "gfx1101",
                "gfx1102", "gfx1151", "gfx1200", "gfx1201"}
KFD_NODES = Path("/sys/class/kfd/kfd/topology/nodes")
PCI_DIR = Path("/sys/bus/pci/devices")
JOURNAL_DIR = Path("/var/log/journal")   # present when the journal survives reboots


def gpu_targets():
    """AMD GPU architectures present, e.g. {"gfx1101"} for an RX 7800 XT."""
    targets = set()
    for props in KFD_NODES.glob("*/properties"):
        m = re.search(r"^gfx_target_version (\d+)$", _read_text(props), re.M)
        if m and int(m.group(1)):
            v = int(m.group(1))   # 110001 -> gfx1101, 100301 -> gfx1031, 90010 -> gfx90a
            targets.add(f"gfx{v // 10000}{v // 100 % 100:x}{v % 100:x}")
    return targets


def backend_installed(cfg):
    """False if the managed Ollama install lacks the libraries the chosen backend needs
    (ROCm comes in a separate download); True or None (can't tell) otherwise."""
    if resolve_backend(cfg) != "rocm" or cfg["ollama_unit"] != MANAGED_OLLAMA_UNIT:
        return True
    lib = OLLAMA_DIR / "lib/ollama"
    if not lib.is_dir():
        return None
    return (lib / "rocm").is_dir() or any(lib.rglob("libggml-hip*"))


def resolve_backend(cfg):
    if cfg["backend"] != "auto":
        return cfg["backend"]
    targets = gpu_targets()
    return "rocm" if targets & ROCM_TARGETS else "vulkan"


def systemd_quote(value):
    """Escape a value for use inside Environment="..." (backslash, quote, % specifiers)."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")


def total_ram():
    m = re.search(r"^MemTotal:\s+(\d+) kB", _read_text(Path("/proc/meminfo")), re.M)
    return int(m.group(1)) * 1024 if m else None


def ram_limit_bytes(setting):
    """Bytes for ollama_ram_limit, None for no limit, False if the setting is invalid."""
    text = str(setting).strip().lower()
    if text == "off":
        return None
    if text == "auto":
        total = total_ram()
        if not total:
            return None
        return max(4 * 2**30, total // 3 // 2**29 * 2**29)     # a third, in 0.5 GiB steps
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(g|gb|gib)?", text)
    if not m or not 1 <= float(m.group(1)) <= 4096:
        return False
    return int(float(m.group(1)) * 2**30)


def effective_ram_limit(cfg):
    """Bytes for Ollama's RAM ceiling, or None. "auto" applies only where models are kept
    entirely in VRAM (ROCm with the fit guard): elsewhere part of a model may run from
    RAM on purpose, and a ceiling would get it stopped or make it crawl."""
    if str(cfg["ollama_ram_limit"]).strip().lower() == "auto" and not guards_gpu_fit(cfg):
        return None
    return ram_limit_bytes(cfg["ollama_ram_limit"]) or None


def ollama_unit_text(cfg):
    env = {
        "OLLAMA_HOST": f"0.0.0.0:{cfg['port']}",
        "OLLAMA_KEEP_ALIVE": "-1",               # stay loaded while idle; we decide when it goes
        "OLLAMA_CONTEXT_LENGTH": str(cfg["context_length"]),
        "OLLAMA_NUM_PARALLEL": "1",              # parallel slots multiply context memory
        "OLLAMA_MAX_LOADED_MODELS": "1",
    }
    # BC-250: store the context at 8 bits unless you chose otherwise. It halves context
    # memory in a pool shared with Linux; and models with few KV heads (Muse Glimmer has
    # 2) must never use q4_0, which can wreck their output.
    if is_bc250() and "OLLAMA_KV_CACHE_TYPE" not in cfg["ollama_env"]:
        env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
    # The BC-250 and APUs report themselves as integrated GPUs, which Ollama drops unless
    # told otherwise ("dropping integrated GPU"), running everything on the CPU. When it's
    # the PC's only GPU, admit it. Not on PCs with a graphics card as well: admitting the
    # processor's own graphics there would split models across both.
    if is_bc250() or only_one_gpu():
        env["OLLAMA_IGPU_ENABLE"] = "1"
    # Shared-memory chips: the program that runs the model (llama-server, inheriting this
    # environment) keeps a prompt cache in ordinary RAM, by default up to 8 GiB, plus up
    # to 32 context snapshots per conversation. There, RAM is the GPU's memory too, and a
    # BC-250 has about 2 GB to spare once the model is loaded, so the cache alone can run
    # the board out over hours of agent traffic. 512 MiB holds one Muse Glimmer
    # conversation at 64K (about 7 KB a token at q8_0); a saved state bigger than the cap
    # is just skipped, so models with bigger context memory get no cache rather than more.
    # And load the file with direct I/O, as Ollama itself does for integrated CUDA and ROCm
    # GPUs, so a reload doesn't also push the whole file through the page cache.
    if shared_memory_gpu():
        env["LLAMA_ARG_CACHE_RAM"] = str(SHARED_PROMPT_CACHE_MIB)
        env["LLAMA_ARG_CTX_CHECKPOINTS"] = "4"
        env["LLAMA_ARG_LOAD_MODE"] = "dio"
    # Until the ROCm download is installed (gpu-yield setup --reinstall), keep using Vulkan
    # rather than silently falling back to the CPU.
    if resolve_backend(cfg) == "vulkan" or backend_installed(cfg) is False:
        env["OLLAMA_VULKAN"] = "1"
    if cfg["network_profile"] != "trusted":
        env["OLLAMA_HOST"] = f"127.0.0.1:{cfg['port']}"
    if cfg["idle_unload_minutes"]:
        env["OLLAMA_KEEP_ALIVE"] = keep_alive(cfg)
    env.update(cfg["ollama_env"])
    if "OLLAMA_MODELS" in env:
        env["OLLAMA_MODELS"] = str(models_dir(cfg))
    env_lines = "\n".join(f'Environment="{systemd_quote(k)}={systemd_quote(v)}"'
                          for k, v in env.items())
    # RAM: a ceiling (Linux stops Ollama alone if it goes over), no swap (a model paged
    # out to disk would crawl and take the PC with it), and first in line if RAM runs out.
    limit = effective_ram_limit(cfg)
    ram_lines = (f"MemoryMax={limit}\n" if limit else "") + "MemorySwapMax=0\nOOMScoreAdjust=800\n"
    # BindsTo+After: Ollama may only run while the watcher is active. If the watcher dies
    # or crash-loops, Ollama is stopped instead of being left holding the GPU.
    return f"""\
# Generated by gpu-yield from {CONFIG_FILE}. Edit the config, not this file.
[Unit]
Description=Ollama (managed by gpu-yield)
BindsTo={WATCHER_UNIT}
After={WATCHER_UNIT}

[Service]
ExecStart={OLLAMA_BIN} serve
{env_lines}
Restart=on-failure
RestartSec=5
TimeoutStopSec=15
{ram_lines}"""


def watcher_unit_text():
    return f"""\
[Unit]
Description=gpu-yield: run Ollama while the GPU is idle, stop it for games

[Service]
ExecStart={sys.executable if sys.executable.startswith('/usr/') else '/usr/bin/python3'} {BIN_PATH} run
Restart=always
RestartSec=5
# The game comes first for CPU time, and the kernel may batch the watcher's wakeups.
Nice=10
TimerSlackNSec=50ms

[Install]
WantedBy=default.target
"""


def write_unit(name, text):
    """Write a user unit if its content changed. Returns True if it changed."""
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    path = UNIT_DIR / name
    if path.exists() and path.read_text() == text:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)          # a leftover from a hard kill
    try:
        tmp.write_text(text)
        os.replace(tmp, path)            # a crash mid-write can't leave a half-written unit
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return True


def ensure_ollama_unit(cfg):
    if cfg["ollama_unit"] != MANAGED_OLLAMA_UNIT:
        return False
    changed = write_unit(MANAGED_OLLAMA_UNIT, ollama_unit_text(cfg))
    if changed:
        user_systemctl("daemon-reload")
    return changed


class Ollama:
    def __init__(self, cfg):
        self.cfg = cfg
        self.unit = cfg["ollama_unit"]
        self.base = f"http://127.0.0.1:{cfg['port']}"

    def active(self):
        return user_systemctl("is-active", "--quiet", self.unit).returncode == 0

    def start(self):
        r = user_systemctl("start", self.unit)
        if r.returncode:
            log(f"could not start {self.unit}: {r.stderr.strip()}")
            return False
        return True

    def stop(self):
        r = user_systemctl("stop", self.unit)
        if r.returncode:
            log(f"could not stop {self.unit}: {r.stderr.strip()}")
            return False
        return True

    def request(self, path, payload=None, timeout=5.0, method=None):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
        return json.loads(body) if body else {}

    def ready(self):
        try:
            self.request("/api/version", timeout=2)
            return True
        except Exception:
            return False

    def wait_ready(self, timeout, stop_evt=None):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.ready():
                return True
            if stop_evt is not None:
                if stop_evt.wait(1):
                    return False
            else:
                time.sleep(1)
        return False

    def warm(self, name=None):
        """Load the model into VRAM and keep it there (empty prompt = load only).

        Deliberately no num_gpu: setting it switches Ollama from expert-aware placement
        (MoE experts to RAM first) to a plain layer split, which is much slower.
        """
        self.request("/api/generate", {
            "model": name or self.cfg["model"],
            "prompt": "",
            "keep_alive": keep_alive(self.cfg),
            "options": {"num_ctx": int(self.cfg["context_length"])},
        }, timeout=900)

    def loaded(self):
        try:
            return self.request("/api/ps", timeout=3).get("models", [])
        except Exception:
            return None

    def is_moe(self, model):
        """True if the model is mixture-of-experts (its GGUF metadata has an expert count)."""
        try:
            info = self.request("/api/show", {"model": model}, timeout=10).get("model_info", {})
        except Exception:
            return False
        return any(k.endswith(".expert_count") and v for k, v in info.items())
