class Controls:
    MAX_FAILURES = 10           # wrong passwords per device before it's locked out
    LOCK_SECONDS = 60           # first lockout; doubles each time, up to MAX_LOCK
    MAX_LOCK = 3600
    NETWORK_FAILURES = 100      # wrong passwords from all devices in 10 minutes before
    NETWORK_LOCK = 600          # new devices are refused for this long

    def api(self, action, data, password, client="local"):
        secret = self.cfg["control_password"]
        if not secret:
            return 403, {"error": "Controls are off. Turn them on with: "
                                  "gpu-yield config control_password -"}
        # Counted per device: one device guessing can't lock the owner out of their own
        # page, and each lockout of the same device lasts twice as long as the last.
        with self.auth_lock:
            now = time.monotonic()
            rec = self.failures.get(client)
            if rec and rec["until"] > now:
                return 429, {"error": f"Too many wrong passwords from this device. Try again "
                                      f"in {int(rec['until'] - now) + 1} s."}
            # Many devices (or one using many addresses) guessing together: refuse devices
            # that haven't given the right password lately, so the owner's still work.
            recent = [t for t in self.recent_failures if now - t < 600]
            trusted = now - self.trusted.get(client, -1e9) < 86400
            if len(recent) >= self.NETWORK_FAILURES and not trusted:
                wait = int(recent[-self.NETWORK_FAILURES] + self.NETWORK_LOCK - now) + 1
                if wait > 0:
                    if now - self.lock_event_at > 600:
                        self.lock_event_at = now
                        self.event("status page: many wrong control passwords from several "
                                   "devices; devices that haven't signed in lately are refused "
                                   f"for {ago(self.NETWORK_LOCK)}", "warn")
                    return 429, {"error": "Too many wrong passwords on this network lately. "
                                          f"Try again in {wait} s."}
            if not hmac.compare_digest(str(password).encode(), secret.encode()):
                self.recent_failures.append(now)
                if client not in self.failures and len(self.failures) >= 1000:
                    # Bounded, whatever the network does: forget the oldest records that
                    # aren't locked out now. Never forget an active lockout.
                    idle = sorted((r["last"], ip) for ip, r in self.failures.items()
                                  if r["until"] <= now)
                    for _, ip in idle[:max(1, len(idle) // 4)]:
                        del self.failures[ip]
                    if len(self.failures) >= 1000:
                        return 429, {"error": "Too many devices are guessing the password. "
                                              "Try again later."}
                rec = self.failures.setdefault(client, {"count": 0, "locks": 0, "until": 0.0,
                                                        "last": now})
                if now - rec["last"] > 600:          # an occasional typo doesn't add up
                    rec["count"] = 0
                rec["count"] += 1
                rec["last"] = now
                if rec["count"] >= self.MAX_FAILURES:
                    lock = min(self.MAX_LOCK, self.LOCK_SECONDS * 2 ** rec["locks"])
                    rec.update(count=0, locks=rec["locks"] + 1, until=now + lock)
                    if now - self.lock_event_at > 600:   # many devices can't flood the events
                        self.lock_event_at = now
                        self.event(f"status page: too many wrong control passwords from "
                                   f"{client}; that device is locked out for {ago(lock)}")
                return 403, {"error": "Wrong password"}
            self.failures.pop(client, None)
            self.trusted[client] = now
            if len(self.trusted) > 32:
                del self.trusted[min(self.trusted, key=self.trusted.get)]
        handler = getattr(self, "_api_" + action.replace("-", "_"), None) \
            if re.fullmatch(r"[a-z_-]+", action) else None
        if handler is None:
            return 404, {"error": f"unknown action {action!r}"}
        try:
            code, reply = handler(data)
            if action not in ("auth", "models"):
                self.event(f"Control {action} from {client} returned {code}")
            return code, reply
        except ValueError as e:
            return 400, {"error": str(e)}
        except Exception as e:      # a bad request must get an answer, not a dropped connection
            self.event(f"status page: {action} failed: {e!r}")
            return 500, {"error": f"{action} failed: {e}"}

    def _api_auth(self, data):
        return 200, {"message": "Unlocked"}

    def _api_pause(self, data):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if data.get("paused"):
            PAUSE_FILE.touch()
            return 200, {"message": "Paused. The AI stays off until you resume it."}
        PAUSE_FILE.unlink(missing_ok=True)
        return 200, {"message": "Resumed. The model loads in a moment if no game is running."}

    def _api_wake(self, data):
        target = data.get("target")
        if target not in self.cfg["dashboard_hosts"]:
            return 400, {"error": "Choose a configured dashboard PC"}
        info = load_hosts().get(host_key(*split_host(target)), {})
        if not info.get("mac"):
            return 409, {"error": f"Run gpu-yield status --host {target} while it is awake first"}
        send_magic_packet(info["mac"], info.get("ip"))
        return 202, {"message": f"Wake packet sent to {target}"}

    def _api_restart(self, data):
        if self.state != "ai":
            return 409, {"error": "The AI is off right now (a game is running or it's paused); "
                                  "it loads fresh when it comes back."}
        if self.transfers_running():
            return 409, {"error": "A download or speed test is running; restarting would cut it "
                                  "off. Try again when it's done."}
        if not self.request_restart("restart requested from the status page"):
            return 409, {"error": "Already restarting."}
        return 202, {"message": "Restarting: unloading the model, freeing GPU memory and "
                                "loading it again. Recent events show what's left on the GPU."}

    def _api_model(self, data):
        name = normalize_model_name(data.get("name"))
        if self.cfg["alias"] and same_model(name, self.cfg["alias"]):
            raise ValueError(f"{name} is the fixed name; pick the model it should point at")
        listing = self.api_models(start=True)
        installed = [m["name"] for m in listing["models"]]
        if not installed and not listing["available"]:
            return 409, {"error": "Can't check which models are downloaded while the AI is off. "
                                  "Try again when it's running."}
        if not any(same_model(name, m) for m in installed):
            raise ValueError(f"{name} isn't downloaded yet; download it first")
        name = next((m for m in installed if same_model(name, m)), name)
        with self.model_lock:
            if any(same_model(name, d) for d in self.deleting):
                return 409, {"error": f"{name} is being deleted"}
            if self.downloading(name):
                return 409, {"error": f"{name} is downloading"}
            self.actions.put(("model", name))
        when = "" if self.state == "ai" else " It loads when the AI is back on."
        apps = f"Apps using {self.cfg['alias']} follow automatically." if self.cfg["alias"] \
            else f"Set your AI apps to use {name} too."
        return 202, {"message": f"Switching to {name}. {apps}{when}"}

    def _api_context(self, data):
        n = data.get("context_length")
        if isinstance(n, bool) or not isinstance(n, (int, float)) or n != n or n in (float("inf"), float("-inf")):
            raise ValueError("context_length must be a number")
        n = int(n)
        if not 2048 <= n <= 1_048_576:
            raise ValueError("context_length must be between 2048 and 1048576")
        self.actions.put(("context", n))
        return 202, {"message": f"Context set to {n}; the model reloads. "
                              f"Set your AI apps to {n} too."}

    def _api_models(self, data):
        """The model list, asked for with the password: while paused, it may start the
        download helper to read it (an unchecked GET never does)."""
        return 200, self.api_models(start=True)

    def models_client(self, start=True):
        """The Ollama to download, list and delete models with: the real one while the AI
        is on, or while it's paused (and no game runs) a private one that can't serve apps
        (PullHelper), started if needed and `start`. None when neither can be used now."""
        if self.state == "ai":
            return self.ollama if self.ollama.ready() else None
        # The pause file too: after Resume, the state says "paused" until the next pass,
        # and a helper started then would run beside the real Ollama as it loads.
        if self.state != "paused" or self.games or not PullHelper.possible(self.cfg) \
                or self.stop_evt.is_set() or not PAUSE_FILE.exists():
            return None
        # A plain look never waits for a start under way (up to 30 s): the page's request
        # would be cut off at its deadline and show the PC as unreachable.
        if not self.helper_lock.acquire(blocking=start):
            return None
        try:
            if self.helper.alive():
                if start:                         # a download, delete or asked-for list
                    self.helper_used = time.monotonic()
                return self.helper.client
            if not start:
                return None
            self.helper_used = time.monotonic()   # before starting: not "idle" meanwhile
            self.helper.abort.clear()
            self.helper.cfg = self.cfg
            if not self.helper.start():
                return None
            self.helper_used = time.monotonic()
            return self.helper.client
        finally:
            self.helper_lock.release()

    def no_models_reason(self, what):
        if self.games or self.state == "gaming":
            return f"{what} waits until no game is running. Try again once the game has closed."
        if self.state == "cooldown":
            return f"{what} waits until the AI is back after the game (about a minute)."
        if self.state == "paused" and not PullHelper.possible(self.cfg):
            return (f"{what} while paused needs the Ollama gpu-yield manages; yours is "
                    f"{self.cfg['ollama_unit']}. Resume the AI first.")
        if self.state == "paused":
            return "Ollama for downloading didn't start. Try again, or resume the AI first."
        return f"Ollama isn't answering ({self.warm_status}). Try again in a minute."
