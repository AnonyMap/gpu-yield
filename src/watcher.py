class Watcher(Warmup, Health, Controls, Transfers):
    OFF_STATES = ("gaming", "cooldown", "paused")

    def __init__(self, cfg):
        self.cfg = cfg
        self.ollama = Ollama(cfg)
        self.standin = StandIn(cfg["port"])
        self.standin.local_only = cfg["network_profile"] != "trusted"
        self.warm_lock = threading.Lock()
        self.clients = ClientQueue()
        self.gateway = None
        self.peers = []
        self.page = None                  # the status page's server, while it's on
        self.host = socket.gethostname()
        self.stop_evt = threading.Event()
        self.state = None
        self.since = time.time()
        self.games = []
        self.cooldown_until = 0.0
        self.warm_gen = 0
        self.warm_status = "not loaded"
        self.warm_failed_at = None
        self.warm_retry = 300       # seconds before retrying a failed model load
        self.warming = False
        self.last_health = 0.0
        self.last_restart = 0.0
        self.ping_failures = 0
        self.empty_checks = 0       # consecutive health checks with no model loaded
        self.notice = ""            # client/setup problem worth showing in `status`
        self.warned = set()
        self.last_status = None
        self.last_status_write = 0.0
        self.last_error = ("", 0.0)
        self.in_use = False
        self.local_seen = set()          # this PC's connections to Ollama at the last poll
        self.events = collections.deque(maxlen=30)
        self.loaded_name = None
        self.speed = {"state": "idle", "error": "", "result": None, "model": ""}
        self.speed_results = load_speed_results()
        self.speed_mtime = None
        self.alias_problem = ""
        self.actions = queue.Queue()     # changes requested from the page, applied by run()
        self.switching_to = None         # model being switched to right now
        # Held while deciding which model will be in use, and while a delete checks that
        # its model isn't one of them. Never held across a slow call.
        self.model_lock = threading.Lock()
        self.deleting = set()
        self.pending = {}
        self.resume_after = 0
        self.downloads = {}              # model name -> progress of a download
        self.dl_lock = threading.Lock()
        self.auth_lock = threading.Lock()
        self.failures = {}               # device -> wrong passwords and lockout
        self.recent_failures = collections.deque(maxlen=200)  # times of wrong passwords
        self.trusted = {}                # devices that gave the right password -> when
        self.lock_event_at = -1e9        # last lockout event (they're rate-limited)
        self.models_cache = {"models": [], "at": 0.0}
        self.helper = PullHelper(cfg)    # downloads while paused (see PullHelper)
        self.helper_lock = threading.Lock()
        self.helper_used = 0.0           # when the page last needed it
        self.wine_since = None
        self.last_used = None
        self.mac = nic_info()[1]
        self.next_update_check = time.clock_gettime(time.CLOCK_BOOTTIME) + 15 * 60   # first check 15 min after start
        self.updating = False
        self.restart_lock = threading.Lock()
        self.restart_request = None      # why a restart was asked for (page, out of memory)
        self.restart_signal = False      # set by SIGUSR1 (gpu-yield restart); no lock in a handler
        self.oom_retried = False         # one automatic restart per out-of-memory streak
        self.vram_report = ""            # what was left on the GPU after the last restart
        self.restart_busy = False        # inside restart_ai
        self.change_source = "the status page"   # who the next queued setting change is from
        self.block_reason = ""           # why gpu-yield paused the AI itself
        self.own_load = None             # (model, context, bytes) of our last successful load
        self.low_memory_at = None        # when the last low-memory reading was (shared chips)
        self.client_spills = {}          # (model, context) an app loaded that didn't fit -> times
        self.oom_checked = time.time()   # journal checked for out-of-memory kills up to here
        self.oom_kills = collections.deque(maxlen=5)
        self.restart_gen = None          # the load a restart started (its warm_gen)
        self.restart_count = 0           # lets `gpu-yield restart` see its restart begin
        self.stop_pending = False        # a stop for a game or pause that hasn't worked yet
        self.stop_attempts = 0
        self.stop_just_tried = False
        self.giveup_status = ""          # the give-up's message, to show again after a game

    # --- transitions
    def set_state(self, state):
        self.state = state
        self.since = time.time()

    def go_off(self, state, why):
        prev = self.state
        self.set_state(state)
        self.warming = False
        with self.clients.cv:
            self.clients.cv.notify_all()
        self.warm_gen += 1          # any warmup still in flight is now irrelevant
        self.oom_retried = False    # memory changes while it's off: a fresh try next time
        self.vram_report = ""
        self.warm_status = "not loaded"
        self.update_message(time.monotonic())
        self.event(why)
        if prev in self.OFF_STATES:
            return                  # already off; only the reason changed
        self.stop_attempts = 0
        self.stop_pending = True
        self.finish_stop()
        self.stop_just_tried = True      # the next try is on the next pass, not this one

    def finish_stop(self):
        """Stop Ollama for a game or a pause, and put the stand-in on its port. If the stop
        fails (systemd slow or busy while the game loads), step() calls this again every
        pass until it works: a game must never share the GPU with a loaded model."""
        t = time.monotonic()
        self.stop_attempts += 1
        try:
            stopped = self.ollama.stop()
        except Exception as e:
            log(f"could not stop {self.ollama.unit}: {e}")
            stopped = False
        if not stopped and self.stop_attempts >= 3:
            # A stop that keeps failing: kill it outright (the GPU memory goes with it),
            # then stop the unit so systemd doesn't restart it during the game.
            user_systemctl("kill", "--signal=SIGKILL", self.ollama.unit)
            user_systemctl("stop", self.ollama.unit)
            state = user_systemctl("show", "-p", "ActiveState", "--value", self.ollama.unit)
            stopped = state.returncode == 0 and state.stdout.strip() in ("inactive", "failed") \
                and not self.ollama.ready()
        if not stopped:
            if self.stop_attempts == 1:
                self.event("couldn't stop Ollama for the game; retrying", "error")
            return
        self.stop_pending = False
        log(f"Ollama stopped ({time.monotonic() - t:.1f}s); GPU memory released")
        if self.stop_attempts > 1:
            self.event(f"Ollama stopped after {self.stop_attempts} tries")
        if self.standin.start():
            log(f"stand-in answering on port {self.cfg['port']}")

    def go_on(self, why, load=True):
        """Start Ollama, and (unless `load` is False) load the model. load=False keeps a
        give-up or a wait before the next try in force: Ollama runs, nothing is loaded."""
        self.stop_pending = False
        self.standin.stop()
        if load:
            self.warm_status = "starting Ollama"  # not "ready" from before, while restarting
            self.warm_failed_at, self.warm_retry = None, 300    # a fresh try
        elif self.given_up():
            self.warm_status = self.giveup_status   # a game or pause in between replaced it
        self.set_state("ai")
        self.event(why)
        self.last_restart = time.monotonic()
        if not self.ollama.start():
            if not self.given_up():      # a give-up stays one; otherwise try again soon
                self.warm_status = "failed: Ollama would not start (journalctl --user -u " \
                                   f"{self.cfg['ollama_unit']})"
                self.warm_failed_at, self.warm_retry = time.monotonic(), 30
            return
        self.ping_failures = self.empty_checks = 0
        if not load:
            return
        if not self.cfg["model"]:
            self.warm_status = "no model chosen (run: gpu-yield model)"
            return
        self.start_warm()

    def holding_off(self, now):
        """True while a load must not start: given up, or waiting before the next try."""
        return self.given_up() or (self.warm_failed_at is not None
                                   and now - self.warm_failed_at <= self.warm_retry)

    def restart_in_progress(self):
        """Inside restart_ai, or its load is still the current one and still running. Any
        other load (a model or context change, a game in between) ends it."""
        return self.restart_busy or (self.restart_gen is not None
                                     and self.restart_gen == self.warm_gen and self.warming)

    def request_restart(self, why):
        """False if a restart is already pending or under way (one is enough)."""
        with self.restart_lock:
            if self.restart_request or self.restart_in_progress():
                return False
            self.restart_request = why
            return True

    def restarting(self):
        return bool(self.restart_request or self.restart_signal or self.restart_in_progress())

    def transfers_running(self):
        """A download or speed test that a restart of the AI would cut off. (A download
        running in the private Ollama, started while paused, isn't touched by one.)"""
        return self.speed["state"] == "running" or \
            any(j["state"] == "running" and not j.get("helper")
                for j in list(self.downloads.values()))

    def take_restart(self):
        """The pending restart's reason, if one should start now. Requests wait while a
        download or speed test runs, and are dropped while a restart is under way."""
        if self.restart_in_progress():
            self.restart_signal = False
            with self.restart_lock:
                self.restart_request = None
            return None
        if not (self.restart_signal or self.restart_request) or self.transfers_running():
            return None
        signalled, self.restart_signal = self.restart_signal, False
        with self.restart_lock:
            why, self.restart_request = self.restart_request, None
        return why or ("restart requested (gpu-yield restart)" if signalled else None)

    def restart_ai(self, why):
        """Unload everything, wait until the GPU memory has really come back, say what
        else is holding some, then load the model again. Holds up the main loop for up
        to ~10 s, and checks for a game before starting Ollama again."""
        self.restart_count += 1
        if self.state != "ai":
            self.event(f"{why}: nothing to restart, the AI is off right now; "
                       "it loads fresh when it comes back")
            return
        self.event(why)
        self.restart_busy, self.restart_gen = True, None
        try:
            self._restart(why)
        finally:
            self.restart_busy = False

    def _restart(self, why):
        self.oom_retried = True          # memory is as clear as a restart can make it
        self.warm_gen += 1               # abandon a load in progress
        self.warm_status = "restarting: freeing GPU memory"
        self.write_status(time.monotonic())
        before = gpu_used(memory_readings())
        self.ollama.stop()
        after = wait_vram_settled(10, self.stop_evt)
        self.report_vram(before, after)
        if self.stop_evt.is_set():
            return
        if PAUSE_FILE.exists() or self.confirm_wine(scan_games(self.cfg), time.monotonic()):
            # The next pass turns this into "gaming"/"paused"; say so meanwhile.
            self.warm_status = ("stopped: paused" if PAUSE_FILE.exists()
                                else "stopped: a game started")
            return
        self.go_on("starting Ollama again with the GPU memory cleared")
        if self.warming:
            self.restart_gen = self.warm_gen

    def report_vram(self, before, after, quiet=False):
        if after is None:
            self.vram_report = ""
            return
        others = vram_holders()
        freed = f"freed {size_text(before - after)}; " if before and before > after else ""
        self.vram_report = (f"{size_text(after)} of GPU memory still in use"
                            + (f" ({holders_text(others)})" if others else ""))
        if not quiet:
            self.event(f"{freed}{self.vram_report}")

    def out_of_memory(self, gen, model, detail):
        if gen != self.warm_gen:
            return
        if not self.oom_retried:
            self.oom_retried = True
            self.warm_status = "out of GPU memory; restarting Ollama to clear it"
            self.event(f"{model} didn't fit in GPU memory ({detail[:160]}); restarting Ollama "
                       "to clear it and trying once more", "warn")
            if self.request_restart("automatic restart after running out of GPU memory"):
                return
            # A restart is already under way or queued; this load still has to end.
        ctx = int(self.cfg["context_length"])
        self.report_vram(None, gpu_used(memory_readings()), quiet=True)
        where = f" {self.vram_report}." if self.vram_report else ""
        self._fail(gen, f"failed: not enough GPU memory for {model} at context {ctx}.{where} "
                        "Close other GPU applications." + (
                            f" Or try gpu-yield config context_length {max(512, ctx // 2)}."
                            if ctx > 512 else ""))

    def step(self, games, paused, slept, now):
        self.games = sorted(set(games.values()))
        if paused:
            if self.state != "paused":
                self.go_off("paused", "paused by gpu-yield" if self.block_reason
                            else "paused manually")
        elif games:
            if self.state != "gaming":
                self.go_off("gaming", "game started: " + ", ".join(self.games))
        elif self.state == "gaming":
            self.set_state("cooldown")
            self.cooldown_until = now + float(self.cfg["cooldown_seconds"])
            self.event(f"game closed; reloading the model in {self.cfg['cooldown_seconds']}s "
                "unless another game starts")
        elif self.state == "cooldown":
            if now >= self.cooldown_until:
                self.go_on("cooldown over; starting Ollama", load=not self.given_up())
        elif self.state is None:
            self.go_on("no game running; starting Ollama")
        elif self.state == "paused":
            self.block_reason = ""
            self.client_spills.clear()
            self.go_on("resumed; starting Ollama", load=not self.given_up())
        elif self.state == "ai":
            if slept and self.cfg["restart_after_suspend"]:
                self.oom_retried, self.vram_report = False, ""
                self.ollama.stop()
                self.go_on("woke from sleep; restarting Ollama", load=not self.given_up())
            else:
                self.health(now)
        if self.state in self.OFF_STATES:
            if self.stop_pending and not self.stop_just_tried:
                self.finish_stop()
            self.stop_just_tried = False
            self.update_message(now)
        self.tend_helper(now)

    def tend_helper(self, now):
        """Stop the download Ollama once it isn't wanted: at once for a game (games come
        first, downloads included); otherwise when its downloads are done and the AI is
        back on, or the page hasn't needed it for 10 minutes."""
        self.helper.reap()
        if self.games:
            self.helper.abort.set()      # one starting now gives up at once
        # Never wait for the lock here: a page request may be starting the helper (up to
        # 30 s), and the loop must keep watching for games meanwhile.
        if not self.helper_lock.acquire(blocking=False):
            return
        try:
            if not self.helper.alive():
                return
            with self.dl_lock:
                running = [j["name"] for j in self.downloads.values()
                           if j["state"] == "running" and j.get("helper")]
            idle = now - self.helper_used > 600
            if self.games or (not running and (self.state != "paused" or idle)):
                self.helper.stop(wait=False)
                if running:
                    log(f"stopped downloading {', '.join(running)} for the game")
        finally:
            self.helper_lock.release()

    def event(self, text, kind=None):
        """Log, and remember for the "Recent events" list on the page and in status.
        A repeat of the newest event is folded into it ("×N"), so a retry loop can't push
        everything else out of the list."""
        log(text)
        if kind is None:
            low = text.lower()
            kind = "error" if re.search(r"\b(failed|couldn't|error|not answering|stopped answering)\b", low) \
                else "warn" if low.startswith("note:") else "info"
        if self.events and self.events[0].get("text") == text:
            self.events[0]["at"] = time.time()
            self.events[0]["count"] = self.events[0].get("count", 1) + 1
            return
        self.events.appendleft({"at": time.time(), "text": text, "kind": kind})

    def forget_old_alias(self, tags, current):
        """If the fixed name was renamed or turned off, delete the old copy gpu-yield made,
        so it doesn't keep an old model's files on disk."""
        rec = alias_record()
        old = rec.get("name")
        if not old or (current and same_model(old, current)):
            return
        entry = next((m for m in tags if same_model(tag_name(m), old)), None)
        if entry and alias_owns(rec, entry.get("digest")):
            try:
                self.ollama.request("/api/delete", {"model": old}, method="DELETE", timeout=30)
                self.event(f"removed the old fixed name {old}")
            except Exception:
                return
        ALIAS_FILE.unlink(missing_ok=True)

    def warn_once(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            self.event("note: " + msg)

    # --- controls from the status page. Handlers run on the page's threads; anything
    # that changes the config or Ollama is queued and applied by the main loop.
    def process_actions(self):
        """Apply what the page asked for, at most one change per pass of the main loop:
        several clicks collapse into their latest values, so the loop gets back to
        checking for games quickly."""
        latest = {}
        with self.model_lock:            # see _api_delete
            while True:
                try:
                    kind, value = self.actions.get_nowait()
                except queue.Empty:
                    break
                latest[{"model": "model", "context": "context_length"}[kind]] = value
            self.switching_to = latest.get("model")
        if latest:
            try:
                self.apply_settings(latest)
            except Exception as e:
                self.event(f"couldn't apply {latest} from the status page: {e!r}")
            finally:
                with self.model_lock:
                    self.switching_to = None

    def apply_settings(self, values):
        """Change only these settings, keeping everything else as the watcher runs it.
        (Reloading the whole file would also pick up hand edits not yet applied.)"""
        if self.change_source == "the status page":
            values = with_profile(self.cfg, values)
        new = dict(self.cfg, **values)
        problem = config_problem(new)
        if problem:
            self.event(f"status page: not applied: {problem}")
            return
        if CONFIG_FILE.exists():
            set_config_values(values)
        if self.state == "ai":
            # Invalidate the previous selection before publishing any new settings.
            self.warm_gen += 1
            self.warm_status = "starting Ollama"
            self.warming = False
        self.cfg = self.ollama.cfg = new
        self.notice = ""
        self.oom_retried = False         # a new model or context gets its own retry
        self.warm_failed_at, self.warm_retry = None, 300   # and ends a give-up, as it says
        self.warned.clear()
        ensure_ollama_unit(new)
        source, self.change_source = self.change_source, "the status page"
        self.event(", ".join(f"{k} set to {v}" for k, v in values.items()) + f" (by {source})")
        if self.state != "ai" or game_running(new):
            return                       # applied when the AI next comes on
        if "context_length" in values:
            self.ollama.stop()           # the context default lives in Ollama's service
            self.go_on("restarting Ollama with the new context")
        else:
            self.start_warm()

    def confirm_wine(self, games, now):
        """Steam games count at once. A Windows program outside Steam has to keep running
        for WINE_CONFIRM_SECONDS first, so a short Wine run doesn't cost a model reload."""
        wine = {pid for pid, label in games.items() if label.endswith(WINE_SUFFIX)}
        if not wine:
            self.wine_since = None
            return games
        if self.state != "ai":       # Ollama is off (game, cooldown, pause, starting up):
            return games             # holding it off costs nothing, so no need to wait
        if self.wine_since is None:
            self.wine_since = now
        if now - self.wine_since >= WINE_CONFIRM_SECONDS:
            return games
        # A Windows program that has already been using the GPU a while counts at once:
        # what's filtered out is short Wine runs, not games running before we looked. Its
        # own age counts, not wineserver's (a Wine prefix can outlive many programs).
        if any(process_age(p) >= WINE_CONFIRM_SECONDS for p in _GPU_EXES):
            return games
        return {pid: label for pid, label in games.items() if pid not in wine}

    def busy(self):
        """Something the update's restart would cut off: a download, a speed test, a load."""
        return self.warming or self.speed["state"] == "running" or \
            any(j["state"] == "running" for j in list(self.downloads.values()))

    def maybe_auto_update(self, _now=None):
        """Once a day (if enabled), install updates while nothing is going on. Timed on the
        boot clock, which keeps counting while the PC sleeps: "a day" means a day."""
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        mode = self.cfg["auto_update"]
        if mode == "off" or self.updating or now < self.next_update_check:
            return
        idle = self.last_used is None or time.time() - self.last_used > 15 * 60
        if self.state != "ai" or self.in_use or not idle or self.busy():
            self.next_update_check = now + 30 * 60     # busy: look again in half an hour
            return
        self.next_update_check = now + 24 * 3600
        self.updating = True
        threading.Thread(target=self._auto_update, args=(mode,), name="auto-update",
                         daemon=True).start()

    def _auto_update(self, mode):
        try:
            try:
                _, source = fetch_latest(self.cfg)
            except SystemExit:
                self.event("auto-update: couldn't check for a new version; trying again tomorrow")
                return
            todo = []
            latest = declared_version(source) or "0"
            if parse_version(latest) > parse_version(VERSION):
                if auto_update_blocked(latest):
                    self.event(f"auto-update: skipping {latest} (you rolled back from it; "
                        "gpu-yield update installs it anyway)")
                else:
                    todo.append(f"gpu-yield {VERSION} -> {latest}")
            with_ollama = mode == "all" and self.cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT
            if with_ollama:
                have, newest = ollama_versions(self.cfg)
                if have and newest and parse_version(newest) > parse_version(have):
                    todo.append(f"Ollama {have} -> {newest}")
            if not todo:
                return
            # The checks above took a while; make sure nothing started in the meantime.
            if self.state != "ai" or self.in_use or self.busy() or game_running(self.cfg):
                self.next_update_check = time.clock_gettime(time.CLOCK_BOOTTIME) + 30 * 60
                return
            # The update restarts this watcher, so it has to run outside the watcher's
            # own service: a transient unit of its own.
            cmd = ["systemd-run", "--user", "--quiet", "--collect", f"--unit={AUTOUPDATE_UNIT}",
                   sys.executable, str(BIN_PATH), "update", "--if-idle"] \
                + (["--ollama"] if with_ollama else [])
            r = run(cmd)
            if r.returncode:
                self.event(f"auto-update: couldn't start ({r.stderr.strip()})")
            else:
                self.event(f"auto-update: installing {' and '.join(todo)} "
                    f"(log: journalctl --user -u {AUTOUPDATE_UNIT})")
        except Exception as e:
            self.event(f"auto-update: {e!r}")
        finally:
            self.updating = False

    def track_use(self):
        """Note when apps are talking to Ollama: other machines, or an app or download on
        this PC that stays connected across two polls (feeds `last used` and the idle check
        before automatic updates)."""
        port = int(self.cfg["port"])
        local = local_connections(port) if self.state == "ai" else set()
        lasting, self.local_seen = local & self.local_seen, local
        self.in_use = self.state == "ai" and (client_connections(port) > 0 or bool(lasting))
        self.in_use = self.in_use or bool(self.clients.snapshot())
        if self.in_use:
            self.last_used = time.time()

    def snapshot(self, now=None, memory=True):
        now = time.monotonic() if now is None else now
        if not self.mac:            # the network may not have been up when we started
            self.mac = nic_info()[1]
        cooldown = max(0, int(self.cooldown_until - now)) if self.state == "cooldown" else None
        ready = self.state == "ai" and not self.warming and self.warm_status.startswith(("ready", "idle"))
        retry = {"gaming": self.standin.retry_after, "paused": self.standin.retry_after,
                 "cooldown": (cooldown or 0) + 30}.get(self.state, 0 if ready else 30)
        return {
            "host": self.host,
            "version": VERSION,
            "state": self.state,
            "state_text": STATE_TEXT.get(self.state, str(self.state)),
            "since": self.since,
            "games": self.games,
            "cooldown_remaining": cooldown,
            "ai_available": ready,
            "retry_after": retry,
            "model": self.cfg["model"],
            "context_length": self.cfg["context_length"],
            "model_status": self.warm_status if self.state == "ai" else "unloaded",
            "notice": self.notice if self.state == "ai" else
                      self.block_reason if self.state == "paused" else "",
            "in_use": self.in_use,
            "last_used": self.last_used,
            "mac": self.mac,
            "clients": self.clients.snapshot(),
            "peers": self.peers,
            "network_profile": self.cfg["network_profile"],
            "gateway_port": self.cfg["gateway_port"] if self.gateway else None,
            "port": self.cfg["port"],
            "pid": os.getpid(),
            "paused": PAUSE_FILE.exists(),
            "controls": bool(self.cfg["control_password"]),
            "downloads": self.download_list(),
            "alias": self.cfg["alias"] if self.loaded_name and same_model(
                self.loaded_name, self.cfg["alias"] or "-") else "",
            "loaded_name": self.loaded_name if ready else None,
            "memory": memory_readings() if memory else None,
            "events": list(self.events)[:20],
            "speed": self.speed,
            "speed_results": self.current_speed_results()[:8],
            "restarting": self.restarting(),
            "restart_count": self.restart_count,
        }

    def write_status(self, now):
        status = self.snapshot(now, memory=False)
        # Only write when something changed, plus a heartbeat so `status` can tell a
        # live watcher from a dead one. Memory readings change every poll, so they don't
        # count as a change; they're added when writing anyway.
        if status == self.last_status and now - self.last_status_write < 10:
            return
        self.last_status, self.last_status_write = status, now
        write_status_file(dict(status, memory=memory_readings(), updated=time.time()))

    def run(self):
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: self.stop_evt.set())
            signal.signal(signal.SIGUSR1, lambda *_: setattr(self, "restart_signal", True))
        ensure_ollama_unit(self.cfg)
        # Start from a known state: whatever Ollama was doing, it may carry an old config.
        self.ollama.stop()
        # A download helper left by a watcher that was killed (in its own scope, it isn't
        # stopped with the watcher's processes).
        user_systemctl("stop", PullHelper.WATCHER_SCOPES)
        if PAUSE_FILE.exists():           # a pause gpu-yield made itself keeps its reason
            self.block_reason = _read_text(PAUSE_FILE).strip()[:2000]
        (STATE_DIR / "status.json").unlink(missing_ok=True)   # pre-1.5 location
        previous = read_status() or {}                            # survives watcher restarts
        self.last_used = previous.get("last_used")
        old = previous.get("events")
        self.events.extend(e for e in (old if isinstance(old, list) else [])
                           if isinstance(e, dict) and isinstance(e.get("at"), (int, float))
                           and isinstance(e.get("text"), str))
        self.event(f"gpu-yield {VERSION} watching for games (model {self.cfg['model']}, "
            f"context {self.cfg['context_length']}, cooldown {self.cfg['cooldown_seconds']}s)")
        self.gateway = start_gateway(self)
        if self.cfg["dashboard_hosts"] and not self.cfg["private_status"]:
            threading.Thread(target=monitor_peers, args=(self,), name="dashboard", daemon=True).start()
        self.restore_downloads()
        self.sync_page()
        config_seen = None    # check once on the first pass: the file may have changed
                              # while this watcher was starting
        poll = max(0.5, float(self.cfg["poll_seconds"]))
        mono0, boot0 = time.monotonic(), time.clock_gettime(time.CLOCK_BOOTTIME)
        while not self.stop_evt.is_set():
            mono, boot = time.monotonic(), time.clock_gettime(time.CLOCK_BOOTTIME)
            slept = (boot - boot0) - (mono - mono0) > 15   # monotonic pauses during suspend
            mono0, boot0 = mono, boot
            try:
                games = self.confirm_wine(scan_games(self.cfg), mono)
                self.step(games, PAUSE_FILE.exists(), slept, mono)
                self.track_use()
                self.process_actions()
                self.resume_pending(mono)
                why = self.take_restart()
                if why:
                    self.restart_ai(why)
                self.maybe_auto_update(mono)
                config_seen = self.reload_live_settings(config_seen)
            except Exception as e:  # never let one bad loop kill the watcher
                msg = f"watcher error: {e!r}"
                if msg != self.last_error[0] or mono - self.last_error[1] > 300:
                    self.event(msg)    # same error every 2 s would flood the journal
                    self.last_error = (msg, mono)
            try:
                self.write_status(mono)
            except Exception as e:
                self.event(f"couldn't write status: {e!r}")
            # A game ending only starts the cooldown, so while one runs, checking every 5 s
            # costs nothing noticeable and saves the game most of the watcher's work.
            self.stop_evt.wait(max(poll, 5) if self.state == "gaming" else poll)
        if self.gateway:
            self.gateway.shutdown()
            self.gateway.server_close()
        self.standin.stop()
        if self.page:
            self.page.stop()
            self.page = None
        self.helper.abort.set()
        with self.helper_lock:          # after the page: nothing can start another now
            self.helper.stop()
            self.helper.reap()
        self.event("watcher stopped")

    def sync_page(self):
        """Start, stop or move the status page to match the config."""
        port = page_port(self.cfg)
        if self.page and self.page.port == port:
            return
        if self.page:
            self.page.stop()
            self.page = None
            if not port:
                self.event("status page turned off")
        if port:
            page = StatusServer(port, self)
            if page.start():
                self.page = page
                log(f"status page on {status_url(self.cfg)}")

    @staticmethod
    def config_mtime():
        try:
            return CONFIG_FILE.stat().st_mtime_ns
        except OSError:
            return None

    def reload_live_settings(self, seen):
        """Settings that don't need a restart (turning the status page on or off) take
        effect within one poll of the config file changing; the AI keeps running."""
        mtime = self.config_mtime()
        if mtime == seen:
            return seen
        try:
            new = load_config()
        except SystemExit:        # a broken file is reported when the watcher next starts
            return mtime
        changed = {k: new[k] for k in LIVE_SETTINGS if new[k] != self.cfg[k]}
        if changed:
            self.cfg.update(changed)
            self.sync_page()
            if self.page:
                self.event(f"status page on at port {self.page.port}")
        return mtime
