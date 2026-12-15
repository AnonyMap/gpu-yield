class Warmup:
    def start_warm(self):
        self.warm_gen += 1
        self.warm_failed_at = None
        self.warm_retry = 300            # a give-up ends here; it can't come back by itself
        self.low_memory_at = None
        self.warm_status = "starting Ollama"
        self.warming = True
        threading.Thread(target=self._warm, args=(self.warm_gen,), name="warmup",
                         daemon=True).start()

    def _warm(self, gen):
        try:
            with self.warm_lock:
                if gen == self.warm_gen:
                    self._warm_inner(gen)
        finally:
            if gen == self.warm_gen:
                self.warming = False

    def _fail(self, gen, status, retry=300):
        if gen == self.warm_gen:
            self.warm_status = status
            self.warm_failed_at = time.monotonic()
            self.warm_retry = retry
            self.event(status)

    def _warm_inner(self, gen):
        model = self.cfg["model"]
        self.warm_status = "starting Ollama"
        if not self.ollama.wait_ready(90, self.stop_evt):
            return self._fail(gen, "failed: Ollama did not answer within 90s")
        if gen != self.warm_gen:
            return
        self.warm_status = f"loading {model}"
        t = time.monotonic()
        target = model
        try:
            self.alias_problem = ""
            alias = self.cfg["alias"]
            tags = self.ollama.request("/api/tags", timeout=10).get("models", [])
            if guards_shared_fit(self.cfg):
                # Shared memory: check the file against the pool before anything else,
                # including pointing the apps' fixed name at it (an app using that name
                # would load it). Running the pool out freezes the whole board.
                size = next((m.get("size") for m in tags if same_model(tag_name(m), model)), None)
                budget = shared_budget()
                if size and budget and size > budget:
                    return self.refuse_spill(gen, model, model, None, why=(
                        f"{model} ({size_text(size)}) is too big for this PC's shared memory: "
                        f"models up to about {size_text(budget)} leave Linux and the model's "
                        "context enough room, and running out freezes the whole board"),
                        advice="Choose a smaller model or a smaller build of it")
            if gen != self.warm_gen:
                return
            self.forget_old_alias(tags, alias)
            if alias:
                # Point the fixed name at this model and load it under that name, so apps
                # using it get the loaded model with no reload. Copies share the files.
                if not any(same_model(tag_name(m), model) for m in tags):
                    raise urllib.error.HTTPError(self.ollama.base, 404, "not found", None, None)
                existing = next((m for m in tags if same_model(tag_name(m), alias)), None)
                rec = alias_record()
                if existing and not (same_model(rec.get("name", ""), alias)
                                     and alias_owns(rec, existing.get("digest"))):
                    # A model with this name that gpu-yield didn't make: never overwrite it.
                    self.alias_problem = (f"a model named {alias} already exists, so gpu-yield "
                                          f"won't overwrite it. Choose another fixed name: "
                                          f"gpu-yield config alias SOMETHING-ELSE")
                    self.event(self.alias_problem, "error")
                else:
                    try:
                        # A copy has its source's digest. Record it first, keeping the old
                        # one too, so an interruption at any point leaves the name ours.
                        source = next(m for m in tags if same_model(tag_name(m), model))
                        if not save_alias_record(alias, source.get("digest"),
                                                 *(existing.get("digest"),) if existing else ()):
                            # Without the record, a copy would look like someone else's
                            # model from then on, and never be repointed again.
                            raise AliasRecordError("can't save which model the fixed name is")
                        if gen != self.warm_gen:
                            return
                        self.ollama.request("/api/copy", {"source": model, "destination": alias},
                                            timeout=60)
                        save_alias_record(alias, source.get("digest"))
                        target = alias
                    except AliasRecordError as e:
                        self.alias_problem = (f"couldn't point {alias} at {model}: {e} in "
                                              f"{STATE_DIR} (is the disk full?); apps using "
                                              f"{alias} may get an older model")
                        self.event(self.alias_problem, "error")
                    except urllib.error.HTTPError as e:
                        if e.code == 404:
                            raise
                        self.alias_problem = (f"couldn't point {alias} at {model} "
                                              f"({http_error_detail(e)}); apps using {alias} may "
                                              f"get an older model")
                        self.event(self.alias_problem, "error")
            if gen != self.warm_gen:
                return
            self.loaded_name = target
            self.ollama.warm(target)
        except urllib.error.HTTPError as e:
            if e.code == 404:   # not downloaded (yet): check again soon, it may be mid-pull
                return self._fail(gen, f"failed: {model} is not downloaded "
                                       f"(run: gpu-yield model {model})", retry=30)
            detail = http_error_detail(e)
            if self.ram_stop(gen):
                return
            if OOM_RE.search(detail):
                return self.out_of_memory(gen, model, detail)
            return self._fail(gen, f"failed: {detail}")
        except Exception as e:
            if self.ram_stop(gen):
                return
            return self._fail(gen, f"failed: {e}")
        if gen != self.warm_gen:
            return
        loaded = self.ollama.loaded()
        if gen != self.warm_gen:
            return
        share = gpu_share(loaded)
        if guards_gpu_fit(self.cfg) and spilled(loaded):
            return self.refuse_spill(gen, model, target, share)
        shared = guards_shared_fit(self.cfg)
        if shared:
            left = mem_available()
            if left is not None and left < SHARED_MIN_FREE:
                return self.refuse_spill(gen, model, target, share, why=(
                    f"{model} at context {self.cfg['context_length']} left only "
                    f"{size_text(left)} of memory for the rest of the PC, so it was unloaded: "
                    "on a shared-memory board, running out freezes everything"))
        if gen != self.warm_gen:
            return
        expected = next((m.get("digest") for m in tags if same_model(tag_name(m), model)), None)
        if verified_fit(loaded, target, self.cfg["context_length"], expected):
            save_fit(model, self.cfg["context_length"])
        # Our own load only: an app's queued request may already have reloaded it differently.
        ctx = int(self.cfg["context_length"])
        mine = [m for m in loaded or [] if same_model(m.get("name") or m.get("model") or "", target)
                and (not m.get("context_length") or int(m["context_length"]) == ctx)
                and (not expected or not m.get("digest") or m["digest"] == expected)]
        if not mine:
            return self._fail(gen, "failed: loaded model or context changed during warmup", retry=30)
        if mine[0].get("size"):
            self.own_load = (model, ctx, mine[0]["size"], self.load_key())
        where = f", {share}% on GPU" if share is not None else ""
        named = f" as {target}" if target != model else ""
        self.warm_status = f"ready ({model}{named}{where})"
        self.warm_failed_at = None
        self.oom_retried = False
        self.event(f"{model} loaded{named} in {time.monotonic() - t:.1f}s{where}")
        problem, note = placement_note(self.ollama, model, share)
        if note and shared_memory_gpu() and share:
            # Shared memory: the model being in system memory is normal, but layers that
            # Ollama put on the CPU still make it several times slower.
            note = (f"{100 - share}% of {model} runs on the CPU, because Ollama sees less GPU "
                    "memory than the board has. It will be slow; gpu-yield doctor checks the "
                    "GPU memory limit (ttm.pages_limit)")
        if note:
            self.event(note, "error" if problem else "warn")

    def refuse_spill(self, gen, model, target, share, why=None, advice=None):
        """Unload a model that didn't fit in VRAM (ROCm) and go back to the last model and
        context that did, or wait and retry if there isn't one."""
        if gen != self.warm_gen:
            return
        try:
            self.ollama.request("/api/generate", {"model": target, "keep_alive": 0}, timeout=60)
        except Exception:
            self.ollama.stop()            # it must not stay loaded either way
        if gen != self.warm_gen:
            return
        ctx = int(self.cfg["context_length"])
        why = why or (f"{model} at context {ctx} loaded only {share}% in GPU memory, so it was "
                      "unloaded: on ROCm, running part of a model from system RAM has stalled "
                      "the graphics driver and shut down a PC")
        prev = last_fit()
        try:
            installed = [tag_name(m) for m in self.ollama.request("/api/tags", timeout=10)
                         .get("models", [])]
        except Exception:
            installed = []
        back = {}
        if prev.get("model") and not same_model(prev["model"], model):
            back["model"] = prev["model"]
        if prev.get("context_length") and int(prev["context_length"]) != ctx:
            back["context_length"] = int(prev["context_length"])
        with self.model_lock:
            if gen != self.warm_gen:
                return
            usable = back and any(same_model(prev["model"], m) for m in installed) and \
                not any(same_model(prev["model"], d) for d in self.deleting)
            if usable:
                self.event(f"{why}. Going back to {prev['model']} at context "
                           f"{prev['context_length']}, which fit.", "error")
                self.warm_status = "didn't fit in GPU memory; going back to the last model that did"
                self.change_source = "gpu-yield, going back to the last model that fit"
                for key, value in back.items():
                    self.actions.put(({"model": "model", "context_length": "context"}[key], value))
                return
        self.report_vram(None, gpu_used(memory_readings()), quiet=True)
        where = f" {self.vram_report}." if self.vram_report else ""
        self._fail(gen, f"failed: {why}.{where} " + (advice or (
            "Free some GPU memory or choose a smaller model." + (
                f" Or lower context with gpu-yield config context_length {max(512, ctx // 2)}."
                if ctx > 512 else ""))), retry=300)

    def note_ollama_exit(self):
        """Ollama (or the program running the model) ended unexpectedly: say if Linux
        stopped it for going over its RAM limit. "" if not, "once", or "repeated" if it
        keeps happening (twice in 10 minutes)."""
        since, self.oom_checked = self.oom_checked, time.time()
        if not oom_killed_since(self.cfg["ollama_unit"], since - 5):
            return ""
        limit = effective_ram_limit(self.cfg)
        self.oom_kills.append(time.monotonic())
        if limit:
            self.event(f"Ollama went over its RAM limit ({size_text(limit)}) and Linux stopped "
                       "it; the rest of the PC wasn't affected", "error")
        else:
            self.event("the PC ran out of memory and Linux stopped Ollama, first in line as "
                       f"set up; using memory: {memory_users()}", "error")
        recent = [t for t in self.oom_kills if time.monotonic() - t < 600]
        return "repeated" if len(recent) >= 2 else "once"

    def ram_stop(self, gen):
        """After a failed load: if Linux stopped Ollama for its RAM limit, handle it here
        (retry once later; give up if it repeats). True if it was that."""
        seen = self.note_ollama_exit()
        if seen == "repeated":
            self.give_up_on_ram(gen)
        elif seen == "once":
            what = ("went over its RAM limit" if effective_ram_limit(self.cfg)
                    else "was stopped by Linux for lack of memory")
            self._fail(gen, f"failed: Ollama {what} while loading "
                            f"{self.cfg['model']}; trying once more in 5 minutes", retry=300)
        return bool(seen)

    def give_up_on_ram(self, gen=None):
        """Stop reloading a model that keeps going over Ollama's RAM limit."""
        if gen is not None and gen != self.warm_gen:
            return
        self.warm_gen += 1
        self.warming = False             # this ends the load cycle; health checks resume
        what = ("keeps going over Ollama's RAM limit (see ollama_ram_limit)"
                if effective_ram_limit(self.cfg) else
                "keeps running the PC out of memory, so Linux keeps stopping Ollama")
        self.warm_status = (f"failed: {self.cfg['model']} {what}; not loading it again until "
                            "you change the model or context, or run gpu-yield restart")
        self.giveup_status = self.warm_status
        self.warm_failed_at, self.warm_retry = time.monotonic(), 10**9
        self.event(self.warm_status)

    def update_message(self, now):
        cd = int(self.cfg["cooldown_seconds"])
        if self.state == "gaming":
            self.standin.message = (f"The AI server on {self.host} is paused because a game is "
                                    f"running. It comes back automatically about {cd}s after "
                                    "the game closes.")
            self.standin.retry_after = 120
        elif self.state == "cooldown":
            left = max(0, int(self.cooldown_until - now))
            self.standin.message = (f"A game just closed on {self.host}. The AI server resumes "
                                    f"in about {left}s, plus model loading time.")
            self.standin.retry_after = left + 30
        elif self.state == "paused":
            self.standin.message = self.block_reason or (
                f"The AI server on {self.host} was paused manually (gpu-yield pause).")
            self.standin.retry_after = 600

    # --- main loop
