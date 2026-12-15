class Transfers:
    def _api_pull(self, data):
        name = normalize_model_name(data.get("name"))
        client = self.models_client()
        if client is None or (data.get("recover") and (self.state != "ai" or self.games or self.stop_evt.is_set())):
            return 409, {"error": self.no_models_reason("Downloading")}
        with self.model_lock, self.dl_lock:
            with self.actions.mutex:
                switching = [v for k, v in self.actions.queue if k == "model"]
            if any(m and same_model(name, m) for m in [self.switching_to, *switching]):
                return 409, {"error": f"{name} is about to become the model in use"}
            if any(same_model(name, d) for d in self.deleting):
                return 409, {"error": f"{name} is being deleted"}
            if any(same_model(name, j["name"]) and j["state"] == "running"
                   for j in self.downloads.values()):
                return 409, {"error": f"{name} is already downloading"}
            if sum(j["state"] == "running" for j in self.downloads.values()) >= 3:
                return 409, {"error": "Three downloads are already running; wait for one to finish"}
            if not data.get("recover") and any(same_model(name, n) for n in self.pending):
                return 409, {"error": f"{name} is already queued"}
            if data.get("recover") and name not in self.pending:
                return 409, {"error": "Download no longer pending"}
            if self.cfg["resume_downloads"]:
                self.pending[name] = bool(data.get("use"))
                self.persist_pending()
            self.downloads[name] = {"name": name, "state": "running", "status": "starting",
                                    "completed": 0, "total": 0, "error": "",
                                    "use": bool(data.get("use")), "cancel": False, "finished": None,
                                    "helper": client is not self.ollama}
        threading.Thread(target=self._pull, args=(name, client), name="download",
                         daemon=True).start()
        if client is not self.ollama:
            return 202, {"message": f"Downloading {name} while the AI stays paused"}
        return 202, {"message": f"Downloading {name}"}

    def _api_speed(self, data):
        if self.state != "ai" or self.warming or not self.warm_status.startswith("ready"):
            return 409, {"error": "The speed test needs the model loaded and no game running."}
        recently = self.last_used and time.time() - self.last_used < 120
        if (self.in_use or recently) and not data.get("force"):
            return 409, {"busy": True,
                         "error": "The AI is in use. A speed test makes waiting requests queue "
                                  "behind it and clears the conversation Ollama has cached, so "
                                  "the next long request starts over."}
        with self.dl_lock:
            if self.speed["state"] == "running":
                return 409, {"error": "A speed test is already running"}
            self.speed = {"state": "running", "error": "", "result": None, "model": self.cfg["model"]}
        threading.Thread(target=self._speed, name="speed-test", daemon=True).start()
        return 202, {"message": f"Testing {self.cfg['model']}: reading about 2,000 tokens, "
                                f"then writing 128"}

    def _speed(self):
        model = self.cfg["model"]
        try:
            res = speed_test(self.ollama, self.loaded_name or model, self.cfg["context_length"],
                             label=model)
            save_speed_result(res)
            self.speed = {"state": "done", "error": "", "result": res, "model": model}
            self.event(f"speed test of {model}: reading {res['read_tps']} tokens/s, "
                       f"writing {res['write_tps']} tokens/s")
        except Exception as e:
            if self.state != "ai":
                err = "a game started, which stops the AI"
            elif isinstance(e, urllib.error.HTTPError):
                err = http_error_detail(e)
            else:
                err = str(e) or e.__class__.__name__
            self.speed = {"state": "failed", "error": err, "result": None, "model": model}
            self.event(f"speed test of {model} failed: {err}")

    def current_speed_results(self):
        try:
            mtime = SPEED_FILE.stat().st_mtime
        except OSError:
            mtime = None
        if mtime != self.speed_mtime:
            self.speed_mtime = mtime
            self.speed_results = load_speed_results()
        return self.speed_results

    def _api_cancel(self, data):
        name = normalize_model_name(data.get("name"))
        with self.model_lock, self.dl_lock:
            name = next((p for p in self.pending if same_model(p, name)), name)
            job = next((j for j in self.downloads.values()
                        if j["state"] == "running" and same_model(j["name"], name)), self.downloads.get(name))
            if name in self.pending:
                del self.pending[name]
                self.persist_pending()
                if not job or job["state"] != "running":
                    if job:
                        job.update(state="cancelled", finished=time.monotonic())
                    return 200, {"message": "Cancelled"}
            if not job or job["state"] != "running":
                return 404, {"error": "no such download in progress"}
            job["cancel"] = True
        return 200, {"message": "Cancelling"}

    def downloading(self, name):
        with self.dl_lock:
            return (any(same_model(name, j["name"]) and j["state"] == "running"
                        for j in self.downloads.values()) or
                    any(same_model(name, p) for p in self.pending))

    def _api_delete(self, data):
        name = normalize_model_name(data.get("name"))
        if self.cfg["alias"] and same_model(name, self.cfg["alias"]):
            return 409, {"error": f"{name} is the fixed name for your apps, not a separate "
                                  "model; it takes no extra space"}
        client = self.models_client()
        if client is None:
            return 409, {"error": self.no_models_reason("Deleting")}
        # Everything that can make a model the one in use takes model_lock, so checked
        # together under it nothing can slip in between the check and the delete.
        with self.model_lock:
            with self.actions.mutex:
                queued = [v for k, v in self.actions.queue if k == "model"]
            in_use = [self.cfg["model"], self.switching_to, *queued,
                      *(j["name"] for j in list(self.downloads.values())
                        if j["use"] and j["state"] == "running")]
            if same_model(name, self.cfg["model"]):
                return 409, {"error": "That's the model in use. Switch to another one first."}
            if any(m and same_model(name, m) for m in in_use):
                return 409, {"error": f"{name} is about to become the model in use. "
                                      "Switch to another one first."}
            if self.downloading(name) or any(same_model(name, d) for d in self.deleting):
                return 409, {"error": f"{name} is busy"}
            self.deleting.add(name)
        try:
            client.request("/api/delete", {"model": name}, method="DELETE", timeout=30)
        except urllib.error.HTTPError as e:
            return 400, {"error": http_error_detail(e)}
        except OSError:
            return 409, {"error": "Ollama didn't answer (did a game just start?). Try again later."}
        finally:
            with self.model_lock:
                self.deleting.discard(name)
        self.models_cache["at"] = 0
        self.event(f"deleted {name} (from the status page)")
        return 200, {"message": f"Deleted {name}"}

    def api_models(self, start=False):
        """Installed models (cached while Ollama is off), disk space and VRAM, for the page.
        While paused the list comes from the download helper if it's running; `start`
        (only for password-checked requests) starts it."""
        available = False
        client = None
        if time.monotonic() - self.models_cache["at"] <= 5:
            available = True
        elif self.state in ("ai", "paused"):
            client = self.models_client(start=start)
        if client is not None:
            try:
                tags = client.request("/api/tags", timeout=3).get("models", [])
                alias = self.cfg["alias"]
                self.models_cache = {"at": time.monotonic(), "models": sorted(
                    ({"name": m.get("name") or m.get("model"), "size": m.get("size", 0)}
                     for m in tags
                     if not (alias and same_model(m.get("name") or m.get("model", ""), alias))),
                    key=lambda m: m["name"])}
                available = True
            except Exception:
                pass
        store = models_dir(self.cfg)
        vram = detect_memory()[1]
        if shared_memory_gpu() and shared_budget():
            vram = shared_budget() / 2**30   # what a model file can use on a shared chip
        return {"models": self.models_cache["models"], "available": available,
                "disk_free": models_free_space(store), "models_dir": tilde(store),
                "vram_gb": round(vram, 1) if vram else None, "shared": shared_memory_gpu()}

    def download_list(self):
        now = time.monotonic()
        with self.dl_lock:
            for name, job in list(self.downloads.items()):    # forget finished ones after 10 min
                if job["finished"] and now - job["finished"] > 600:
                    self.downloads.pop(name, None)
            queued = [{"name": name, "state": "queued", "use": use}
                      for name, use in self.pending.items() if name not in self.downloads]
            return queued + [{k: v for k, v in job.items() if k not in ("cancel", "finished")}
                    for job in self.downloads.values()]

    def _pull(self, name, client):
        job = self.downloads[name]
        layers = {}
        finished = False
        try:
            req = urllib.request.Request(client.base + "/api/pull",
                                         data=json.dumps({"model": name, "stream": True}).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                for line in r:
                    if job["cancel"]:
                        job["state"] = "cancelled"       # closing the stream stops Ollama's pull
                        self.event(f"download of {name} cancelled")
                        return
                    if not line.strip():
                        continue
                    msg = json.loads(line)
                    if msg.get("error"):
                        raise RuntimeError(msg["error"])
                    job["status"] = msg.get("status", job["status"])
                    finished = msg.get("status") == "success"
                    if msg.get("digest") and msg.get("total"):
                        layers[msg["digest"]] = (msg.get("completed", 0), msg["total"])
                        job["completed"] = sum(c for c, _ in layers.values())
                        job["total"] = sum(tot for _, tot in layers.values())
            # Ollama ends with "success". A stream that just ends is Ollama stopping (for a
            # game, say), not a finished download.
            if not finished:
                raise ConnectionError("Ollama stopped before the download finished")
            with self.model_lock:        # queued before it stops counting as "running"
                if job["cancel"]:
                    job["state"] = "cancelled"
                    return
                if job["use"]:
                    self.actions.put(("model", name))
                job["state"] = "done"
            self.models_cache["at"] = 0
            self.event(f"downloaded {name} (from the status page)")
        except Exception as e:
            job["state"] = "failed"
            again = "download it again; if that's soon, it continues where it stopped"
            if self.games:
                job["error"] = f"a game started, which stops downloads; {again}"
            elif self.state != "ai" and not job["helper"]:
                job["error"] = f"the AI stopped ({STATE_TEXT.get(self.state, self.state)}); {again}"
            elif isinstance(e, urllib.error.HTTPError):
                job["error"] = http_error_detail(e)
            else:
                job["error"] = str(e) or e.__class__.__name__
            if job["cancel"]:
                job["state"] = "cancelled"
            elif self.cfg["resume_downloads"] and (self.games or self.state != "ai" and not job["helper"]):
                self.event(f"download of {name} queued for when the AI returns")
            else:
                self.event(f"download of {name} failed: {job['error']}")
        finally:
            with self.dl_lock:
                if self.downloads.get(name) is job and name in self.pending:
                    if (job["state"] == "failed" and not job["cancel"] and
                            (self.games or self.state != "ai" and not job["helper"] or self.stop_evt.is_set())):
                        job.update(state="queued", error="", status="Waiting for AI to resume")
                    else:
                        del self.pending[name]
                        self.persist_pending()
            job["finished"] = time.monotonic()
            if job["helper"]:
                self.helper_used = job["finished"]    # its idle time counts from here

    def persist_pending(self):
        """Called with dl_lock held. Keep only names and switch-on-completion flags."""
        if not self.cfg["resume_downloads"]:
            return
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            write_private(STATE_DIR / "pending.json", json.dumps(self.pending))
        except OSError as e:
            self.event(f"Could not save pending downloads: {e}", "error")

    def restore_downloads(self):
        path = STATE_DIR / "pending.json"
        try:
            if not self.cfg["resume_downloads"]:
                path.unlink(missing_ok=True)
                return
            if path.exists():
                raw = json.loads(path.read_text())
                if not isinstance(raw, dict) or any(type(v) is not bool for v in raw.values()):
                    raise ValueError("invalid download list")
                self.pending = {normalize_model_name(k): v for k, v in raw.items()}
        except (OSError, ValueError) as e:
            self.event(f"Could not recover downloads: {e}", "error")

    def resume_pending(self, now):
        if (not self.cfg["resume_downloads"] or self.state != "ai" or self.warming
                or self.in_use or now < self.resume_after or self.stop_evt.is_set()):
            return
        with self.dl_lock:
            waiting = [(name, use) for name, use in self.pending.items()
                       if self.downloads.get(name, {}).get("state") != "running"]
        if waiting:
            self.resume_after = now + 10
            name, use = waiting[0]
            # Do not put the watcher's game scan behind an Ollama readiness probe.
            threading.Thread(target=self._api_pull, args=({"name": name, "use": use, "recover": True},),
                             name="resume-download", daemon=True).start()
