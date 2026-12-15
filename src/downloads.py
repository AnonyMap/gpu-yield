def die_with_parent():
    """preexec_fn for a command's helper: killed when the command dies, so it can't outlive
    it. Only for a single-threaded command: the signal comes when the starting *thread*
    ends, and Python code between fork and exec isn't safe with other threads running.
    (The watcher's helpers are bound to the watcher's service instead.)"""
    try:
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


class PullHelper:
    """A private Ollama for downloading, listing and deleting models while the AI is
    paused. The real one stays stopped and the stand-in keeps its port, so apps still
    can't load anything; this one listens on this PC only, on a free port, and is told to
    use no GPU (OLLAMA_LLM_LIBRARY=cpu), so starting it doesn't touch the GPU either. It
    shares the real one's model folder, so what it downloads is there when the AI comes
    back. Only for the Ollama gpu-yield manages (whose program and folder it knows)."""

    START_TIMEOUT = 30
    MEMORY_MAX = "1G"            # it only downloads; a model loaded into it gets stopped

    WATCHER_SCOPES = "gpu-yield-download-w-*.scope"

    def log_path(self):
        return STATE_DIR / f"download-ollama{'' if self.owner == 'w' else '-command'}.log"

    def __init__(self, cfg, owner="w"):
        self.cfg = cfg
        self.owner = owner               # "w" the watcher's, "c" a command's
        self.proc = None
        self.zombie = None
        self.client = None
        self.abort = threading.Event()   # a game: give up starting at once

    @staticmethod
    def possible(cfg):
        return cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT and OLLAMA_BIN.exists()

    def env(self, port):
        env = {k: v for k, v in os.environ.items() if not k.startswith("OLLAMA_")}
        env.update(self.cfg["ollama_env"])            # a proxy for downloads, for one
        env.update({
            "OLLAMA_HOST": f"127.0.0.1:{port}",
            "OLLAMA_MODELS": str(models_dir(self.cfg)),
            "OLLAMA_LLM_LIBRARY": "cpu",              # skip GPU discovery entirely
            # No clean-up on start: the real Ollama may be starting (or this one stopping)
            # around a download, and only one of them should ever tidy the folder.
            "OLLAMA_NOPRUNE": "1",
        })
        env.pop("OLLAMA_VULKAN", None)
        return env

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        """Start it (if it isn't running) and wait until it answers. True when ready."""
        if self.alive() and self.client.ready():
            return True
        self.stop()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # Under its own memory ceiling, without swap and first to go if RAM runs out, like
        # the real Ollama: anything on this PC that found its port could try to load a
        # model into it, and on a shared-memory board that must not take the board down.
        serve = [str(OLLAMA_BIN), "serve"]
        # The watcher's is bound to the watcher's service, like the real Ollama: a scope is
        # outside the service's processes, so it wouldn't be stopped with them otherwise.
        # Only when systemd runs the watcher (INVOCATION_ID): binding would also start the
        # service, a second watcher, for one run by hand.
        bound = ["-p", f"BindsTo={WATCHER_UNIT}", "-p", f"After={WATCHER_UNIT}"] \
            if self.owner == "w" and os.environ.get("INVOCATION_ID") else []
        scoped = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
                  f"--unit=gpu-yield-download-{self.owner}-{port}", "-p", f"MemoryMax={self.MEMORY_MAX}",
                  "-p", "MemorySwapMax=0", *bound, "--", *serve]
        tries = [scoped, serve] if shutil.which("systemd-run") else [serve]
        self.client = Ollama(self.cfg)
        self.client.base = f"http://127.0.0.1:{port}"
        # Its output (both tries), for when it doesn't start. One file per owner, so the
        # watcher's and a command's don't overwrite each other; no file is no reason to fail.
        logfile = self.log_path()
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            out = open(logfile, "wb")
        except OSError:
            out, logfile = subprocess.DEVNULL, None
        try:
            return self._start(tries, port, out, logfile)
        finally:
            if out is not subprocess.DEVNULL:
                out.close()              # the child keeps its own copy

    def _start(self, tries, port, out, logfile):
        for cmd in tries:                # without a working systemd-run, plainly
            try:
                # Its own process group, so a kill takes anything it started with it.
                self.proc = subprocess.Popen(
                    cmd, env=self.env(port), start_new_session=True,
                    preexec_fn=die_with_parent if self.owner == "c" else None,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            except OSError as e:
                log(f"couldn't start Ollama for downloading: {e}")
                self.proc = None
                continue
            try:                         # first to go if RAM runs out (set from here: see
                Path(f"/proc/{self.proc.pid}/oom_score_adj").write_text("1000")  # die_with_parent)
            except OSError:
                pass
            end = time.monotonic() + self.START_TIMEOUT
            while time.monotonic() < end and not self.abort.is_set():
                if self.client.ready():
                    return True
                if self.proc.poll() is not None:
                    break
                time.sleep(0.25)
            if self.abort.is_set() or self.proc.poll() is None:
                break                    # stopped for a game, or hung: don't try again
        if not self.abort.is_set():
            log("Ollama for downloading didn't start"
                + (f"; its output is in {tilde(logfile)}" if logfile else ""))
        self.stop()
        return False

    def stop(self, wait=True):
        """Stop it. wait=False only asks it to stop (the main loop mustn't wait); the
        process is reaped by alive() or the next stop()."""
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            if not wait:
                self.zombie = proc
                self.proc = None
                return
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                self.kill(proc)
                proc.wait(5)
        self.proc = None

    @staticmethod
    def kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)      # with anything it started
        except OSError:
            proc.kill()

    def reap(self):
        """Finish stopping one stopped with wait=False: kill it if it's still there."""
        proc = self.zombie
        if proc is None:
            return
        if proc.poll() is None:
            self.kill(proc)
            return
        self.zombie = None
