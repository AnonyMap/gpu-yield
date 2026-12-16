class Health:
    def health(self, now):
        """Every 15 s while the AI is on: is Ollama alive, answering, and holding our model?"""
        if now - self.last_health < 15:
            return
        self.last_health = now
        # A fresh start gets as long as the warmup waits for it (90 s) before silence counts.
        settling = now - self.last_restart < 120
        if not self.ollama.active():
            if now - self.last_restart >= 30:
                if self.note_ollama_exit() == "repeated" and not self.given_up():
                    self.give_up_on_ram()
                self.go_on("Ollama is not running; restarting it", load=not self.holding_off(now))
            return
        if not self.ollama.ready():
            if settling:
                return
            self.ping_failures += 1
            if self.ping_failures >= 3:
                self.ollama.stop()
                self.go_on("Ollama stopped answering for 45s; restarting it",
                           load=not self.holding_off(now))
            return
        self.ping_failures = 0
        models = None
        if guards_gpu_fit(self.cfg) and not self.warming:
            # Whatever else is going on (a failed or retrying load included), a model that
            # doesn't fit must not stay loaded: an app may have loaded one meanwhile.
            models = self.ollama.loaded()
            if spilled(models):
                self.unload_spilled(models)
                return
        if guards_shared_fit(self.cfg) and not self.warming:    # an APU on ROCm gets both
            if models is None:
                models = self.ollama.loaded()
            left = mem_available()
            if models and left is not None and left < SHARED_MIN_FREE:
                # One reading can be a passing moment, such as during a load: act on two
                # in a row (this check and the previous one, 15 s apart), or at once if
                # memory is critically low.
                prev, self.low_memory_at = self.low_memory_at, now
                if (prev is not None and now - prev <= 40) or left < SHARED_MIN_FREE // 2:
                    self.low_memory_at = None
                    self.shared_memory_low(models, left)
                    return
            else:
                self.low_memory_at = None
        if self.warming or not self.cfg["model"]:
            return
        if self.warm_failed_at is not None:
            if now - self.warm_failed_at > self.warm_retry:
                self.start_warm()
            return
        if models is None:
            models = self.ollama.loaded()
        if models is None:
            return
        self.check_loaded(models)

    def given_up(self):
        """True after gpu-yield stopped reloading its model for running out of memory."""
        return self.warm_failed_at is not None and self.warm_retry >= 10**9

    def own_size(self):
        """Bytes gpu-yield's own model took at its last successful load, if that load was of
        the current model and context; else None."""
        rec = self.own_load
        if rec and rec[0] == self.cfg["model"] and rec[1] == int(self.cfg["context_length"]) \
                and rec[3] == self.load_key():
            return rec[2]
        return None

    def load_key(self):
        """What else decides a load's size: Ollama's settings (context storage and so on)."""
        return json.dumps(self.cfg["ollama_env"], sort_keys=True)

    def bigger_than_ours(self, m):
        """True if an app's load uses more memory than gpu-yield's own model and context,
        the setup that already passed the memory check; False if it uses no more, so it
        can't be the cause; None if there's nothing to compare with."""
        model, ctx = self.cfg["model"], int(self.cfg["context_length"])
        ours = [n for n in (model, self.cfg["alias"]) if n]
        is_ours = any(same_model(m.get("name") or m.get("model") or "", n) for n in ours)
        got = int(m["context_length"]) if m.get("context_length") else None
        if is_ours and got in (None, ctx):
            return False                                # gpu-yield's own load
        size, own = m.get("size"), self.own_size()
        if own and size:
            return size > own * 1.02                    # Ollama's figures wobble a little
        if is_ours and got is not None:
            return got > ctx                            # our model, at a larger or smaller context
        pool = shared_pool()
        if size and pool and size > pool - SHARED_MIN_FREE:
            return True                                 # more than the whole board can hold
        return None

    def shared_memory_low(self, models, left):
        """Shared-memory chip, and the rest of the PC is nearly out of memory with a model
        loaded. An app's load that needs more memory than gpu-yield's own setup is handled
        like a model that doesn't fit (unloaded; the AI paused if it keeps happening).
        Otherwise something else used the memory: unload the model to keep the board
        alive, say what's using memory, and retry in 5 minutes. No pause, no blame."""
        model, ctx = self.cfg["model"], int(self.cfg["context_length"])
        hogs = memory_users()
        verdicts = [(m, self.bigger_than_ours(m)) for m in models]
        bigger = [m for m, v in verdicts if v]
        if bigger:
            return self.unload_spilled(models, bigger, why=(
                f"left the rest of the PC only {size_text(left)} of memory ({hogs})"))
        for m in models:
            try:     # on the main loop: never hold up game detection for long
                self.ollama.request("/api/generate", {"model": m.get("name"), "keep_alive": 0},
                                    timeout=5)
            except Exception:
                pass
        ours = [n for n in (model, self.cfg["alias"]) if n]
        apps = [m for m in models
                if not any(same_model(m.get("name") or m.get("model") or "", n) for n in ours)
                or (m.get("context_length") and int(m["context_length"]) != ctx)]
        unsure = [m for m, v in verdicts if v is None and m in apps]
        app = unsure[0] if unsure else apps[0] if apps else None
        whose = ((f"{app.get('name')} at context {app.get('context_length', '?')}, loaded by an "
                  "app, may be the cause: there's no load of gpu-yield's own model to compare "
                  "it with. ") if unsure else
                 (f"{app.get('name')} at context {app.get('context_length', '?')}, loaded by an "
                  "app, uses no more memory than gpu-yield's own setup, so it isn't the "
                  "cause. ")) if app else ""
        if self.given_up():              # stay given up: say what happened, don't reschedule
            self.event(f"only {size_text(left)} of memory was left for the rest of the PC, so "
                       f"the loaded model was unloaded. Using memory: {hogs}", "error")
            return
        self.warm_gen += 1
        self.warm_status = (f"failed: only {size_text(left)} of memory was left for the rest of "
                            f"the PC, so the model was unloaded to keep the board from freezing. "
                            f"{whose}Using memory: {hogs}. Trying again in 5 minutes")
        self.warm_failed_at, self.warm_retry = time.monotonic(), 300
        self.event(self.warm_status, "error")

    def unload_spilled(self, models, offenders=None, why=None):
        """An app loaded a model, or a context, that doesn't fit in VRAM. Ollama only
        unloads it once the app's current request finishes, so it can't be stopped from
        running once; if the same thing is loaded again, the AI is paused instead, with
        the reason, until the app is fixed and you resume."""
        model, ctx = self.cfg["model"], int(self.cfg["context_length"])
        now = time.monotonic()
        repeat = []
        for m in offenders if offenders is not None else spilled(models):
            name = m.get("name") or m.get("model") or "?"
            key = (name, m.get("context_length"))
            times = [t for t in self.client_spills.get(key, []) if now - t < 3600] + [now]
            self.client_spills[key] = times[-5:]
            if len(times) >= 2:
                repeat.append(m)
            try:     # on the main loop: never hold up game detection for long
                self.ollama.request("/api/generate", {"model": name, "keep_alive": 0}, timeout=5)
            except Exception:
                pass
            what = why or (f"didn't fit in GPU memory ({100 - gpu_share([m])}% was outside it); "
                           "unloaded it, since on ROCm that has shut down this PC")
            if why:
                what += "; unloaded it, since running out of memory freezes this board"
            self.event(f"an app loaded {name} at context {m.get('context_length', '?')}, and it "
                       f"{what}. Set the app to use {self.cfg['alias'] or model} at context {ctx}",
                       "error")
        if repeat:
            m = repeat[0]
            needs = (f"needs more memory than gpu-yield's own setup and leaves this board too "
                     f"little" if why else "doesn't fit in GPU memory")
            remote = (f", or press Resume on http://{self.host}:{self.cfg['status_port']}/"
                      if self.cfg["control_password"] and page_port(self.cfg) else "")
            self.block_reason = (f"The AI on {self.host} is paused: an app keeps loading "
                                 f"{m.get('name')} at context {m.get('context_length', '?')}, which "
                                 f"{needs}. Set the app to use {self.cfg['alias'] or model} at "
                                 f"context {ctx}, or leave its context unset, then resume: "
                                 f"gpu-yield resume on {self.host}{remote}.")
            self.event("paused the AI: " + self.block_reason, "error")
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            # step() turns this into a pause on the next pass. The reason goes in the file,
            # so a watcher restart (choosing a model, say) still gives it, not "manually".
            PAUSE_FILE.write_text(self.block_reason)
            return
        if not self.given_up():
            self.start_warm()

    def check_loaded(self, models):
        model, ctx = self.cfg["model"], int(self.cfg["context_length"])
        if self.cfg["idle_unload_minutes"]:
            if not models and self.warm_status.startswith(("ready", "idle")):
                # Unloaded since the last check: on time, or killed for memory? Checked once
                # per unload, not on every pass while idle.
                if self.warm_status.startswith("ready") and self.note_ollama_exit() == "repeated":
                    self.give_up_on_ram()
                    return
                self.warm_status = "idle (loads on request)"
                self.empty_checks = 0
                return
            if models and self.warm_status.startswith("idle"):
                self.warm_status = f"ready ({model})"
        if not models:
            # Twice in a row, so a client briefly reloading the model isn't mistaken for
            # an empty server. Covers Ollama restarting itself after a crash, too.
            self.empty_checks += 1
            if self.empty_checks >= 2:
                self.empty_checks = 0
                if self.note_ollama_exit() == "repeated":
                    self.give_up_on_ram()
                    return
                self.event(f"{model} is no longer loaded; loading it again")
                self.start_warm()
            return
        if guards_gpu_fit(self.cfg) and spilled(models):
            self.unload_spilled(models)
            return
        self.empty_checks = 0
        trusted_alias = self.loaded_name if self.loaded_name and self.cfg["alias"] and \
            same_model(self.loaded_name, self.cfg["alias"]) else None
        ours = [n for n in (model, trusted_alias) if n]
        mine = [m for m in models
                if any(same_model(m.get("name") or m.get("model", ""), n) for n in ours)]
        if not mine:
            other = ", ".join(sorted(m.get("name", "?") for m in models))
            use = self.cfg["alias"] or model
            self.notice = (f"a client loaded {other} instead of {model}. Set your app's model "
                           f"to {use}, or switch with: gpu-yield model {other}")
            self.warn_once(("model", other), self.notice)
            return
        got = mine[0].get("context_length")
        if got and int(got) != ctx:
            self.notice = (f"a client reloaded {model} with context {got} instead of {ctx}. "
                           f"Set Hermes's context_length and ollama_num_ctx to {ctx}")
            self.warn_once(("ctx", got), self.notice)
            return
        self.notice = self.alias_problem
        self.warned.clear()
