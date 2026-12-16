# ---------------------------------------------------------------------------- commands

def cmd_run(args):
    cfg = load_config_or_wait()
    if cfg is not None:
        Watcher(cfg).run()


def load_config_or_wait():
    """Load the config. If it's broken, don't crash-loop under systemd: make sure Ollama
    is off (a game may start at any moment), say why, and wait for the file to be fixed."""
    try:
        return load_config()
    except SystemExit:
        pass
    m = re.search(r"^\s*port\s*=\s*(\d+)", _read_text(CONFIG_FILE), re.M)
    port = int(m.group(1)) if m else DEFAULTS["port"]
    user_systemctl("stop", MANAGED_OLLAMA_UNIT)
    u = re.search(r"""^\s*ollama_unit\s*=\s*["']([\w@.:-]+\.service)["']""", _read_text(CONFIG_FILE), re.M)
    if u and u.group(1) != MANAGED_OLLAMA_UNIT:
        user_systemctl("stop", u.group(1))     # your own Ollama must not keep the GPU either
    standin = StandIn(port)
    # The profile from the file if it says one; trusted (the default) answers the LAN, so
    # apps there hear why the AI is off. Anything unreadable stays on this PC.
    profile = re.search(r"""^\s*network_profile\s*=\s*["']?(\w*)""", _read_text(CONFIG_FILE), re.M)
    standin.local_only = bool(profile) and profile.group(1) != "trusted"
    standin.message = (f"The AI server on {socket.gethostname()} is off: gpu-yield's config "
                       f"file has an error ({CONFIG_FILE}).")
    standin.retry_after = 600
    standin.start()
    log(f"config error; Ollama kept off until {CONFIG_FILE} is fixed")
    stop = threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    seen, since = None, time.time()
    while not stop.is_set():
        try:
            mtime = CONFIG_FILE.stat().st_mtime
        except OSError:
            mtime = None
        if mtime != seen:
            if seen is not None:
                try:
                    cfg = load_config()
                    standin.stop()
                    log("config fixed; starting normally")
                    return cfg
                except SystemExit:
                    pass
            seen = mtime
        write_status_file({"state": "config_error", "since": since, "games": [],
                           "model": "", "model_status": "unloaded", "notice": "",
                           "updated": time.time(), "pid": os.getpid(), "version": VERSION})
        stop.wait(3)
    standin.stop()
    return None


STATE_TEXT = {
    "ai": "AI running (no game)",
    "gaming": "game running, AI stopped",
    "cooldown": "game closed, waiting before reloading the model",
    "paused": "paused manually",
    "config_error": f"AI kept off: the config file has an error (fix {CONFIG_FILE})",
    None: "starting up",
}


def read_status():
    try:
        return json.loads(STATUS_FILE.read_text())
    except (OSError, ValueError):
        return None


def cmd_status(args):
    if args.host:
        try:
            host, port = split_host(args.host)
        except ValueError as e:
            die(str(e))
        try:
            st = query_target(args.host, host, port)
        except ValueError:
            die(f"{host}:{port} answered, but it isn't a gpu-yield status page")
        except OSError as e:
            if refused(e):
                die(f"{host} is on, but nothing answers on port {port}: gpu-yield isn't running "
                    "there, or its status page is turned off (on that PC: "
                    "gpu-yield config status_page true)")
            die(f"can't reach {host}:{port} ({getattr(e, 'reason', e)}). If it's asleep, "
                f"wake it with: gpu-yield wake {host_key(host, port)}")
        remember_host(host, port, st, args.host.lower().startswith("https://"))
        if st.get("redacted"):
            # Answered under a name that isn't the PC's own: only the public part.
            state = st.get("state")
            print(f"Host:     {host}, gpu-yield {clean_text(str(st.get('version')))}")
            print(f"AI:       {'ready' if st.get('ai_available') else 'not available'} "
                  f"({clean_text(str(STATE_TEXT.get(state, state)))})")
            if st.get("private"):
                print("Note:     private status is enabled on that PC.")
                return
            print(f"Note:     that PC shares its details only under its own name or IP "
                  f"address. Try its IP, or its own name (like NAME.local).")
            return
        try:
            print(f"Host:     {st.get('host')} ({host}), gpu-yield {st.get('version')}")
            print_status(st)
        except (TypeError, ValueError, AttributeError, KeyError):
            die(f"{host}:{port} sent a status this version can't read")
        return
    active = user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0
    st = read_status()
    print(f"Watcher:  {'running' if active else 'NOT running'}"
          + ("" if active else f"   (start: systemctl --user start {WATCHER_UNIT})"))
    if not st:
        print("No status yet.")
        return
    stale = time.time() - st.get("updated", 0) > 30
    st["memory"] = memory_readings() or st.get("memory")    # same PC: read it fresh
    print_status(st, "   (stale: last update " + ago(time.time() - st['updated']) + " ago)"
                 if stale else "")
    if st.get("version") and st["version"] != VERSION:
        print(f"Version:  watcher runs {st['version']}, this command is {VERSION} "
              f"(apply with: systemctl --user restart {WATCHER_UNIT})")
    if PAUSE_FILE.exists():
        print("Paused:   yes (gpu-yield resume to undo)")


def print_status(st, suffix=""):
    state = STATE_TEXT.get(st.get("state"), st.get("state"))
    if st.get("state") == "paused" and st.get("notice"):
        state = "paused by gpu-yield (see Note)"
    print(f"State:    {state} for {ago(time.time() - st.get('since', time.time()))}{suffix}")
    if st.get("games"):
        print(f"Games:    {', '.join(st['games'])}")
    if st.get("cooldown_remaining") is not None:
        print(f"Resumes:  in {st['cooldown_remaining']}s")
    if st.get("state") == "config_error":
        print(f"Fix:      gpu-yield doctor shows the error; edit {CONFIG_FILE}")
    elif st.get("model"):
        print(f"Model:    {st['model']} @ {st.get('context_length')} ctx: {st.get('model_status')}")
    else:
        print("Model:    none chosen (run: gpu-yield model)")
    if st.get("alias") and st.get("model"):
        print(f"Apps:     use the name {st['alias']} (always the loaded model)")
    if st.get("memory"):
        print(f"Memory:   {memory_line(st['memory'])}")
    if st.get("in_use"):
        print("Used:     right now")
    elif st.get("last_used"):
        print(f"Used:     {ago(time.time() - st['last_used'])} ago")
    if st.get("notice"):
        print(f"Note:     {st['notice']}")
    for client in st.get("clients") or []:
        print(f"Client:   {client['name']} ({client['state']})")
    for d in st.get("downloads") or []:
        if d.get("state") == "queued":
            print(f"Download: {d.get('name')} waiting for AI to resume")
        if d.get("state") == "running":
            total, done = d.get("total") or 0, d.get("completed") or 0
            progress = f"{100 * done // total}% of {size_text(total)}" if total else d.get("status", "")
            print(f"Download: {d.get('name')} {progress}"
                  + (" (while paused)" if d.get("helper") else ""))
    events = st.get("events") or []
    if events:
        print("Recent:")
        for e in events[:5]:
            n = f"  (×{e['count']})" if e.get("count", 1) > 1 else ""
            print(f"  {ago(time.time() - e.get('at', time.time())):>6} ago  {e.get('text', '')}{n}")


def cmd_explain(args):
    cfg = load_config()
    st = read_status() or {}
    print(f"Watcher: {st.get('state', 'no status')}, {st.get('model_status', 'unknown')}")
    if st.get("notice"):
        print(st["notice"])
    if PAUSE_FILE.exists():
        print("Pause takes priority. Run gpu-yield resume when ready.")
    games = scan_games(cfg)
    for pid, label in games.items():
        base = _basename(_read_cmdline(str(pid)).partition(b"\0")[0])
        source = ("Steam" if base == b"reaper" else "Wine GPU activity"
                  if label.endswith(WINE_SUFFIX) else "extra_processes")
        age = process_age(pid)
        print(f"  {clean_text(label)} ({source}, PID {pid}, {ago(age) if age is not None else 'unknown age'})")
    if not games:
        print("No matching process in the current scan.")
    if games or st.get("state") in ("gaming", "cooldown"):
        delay = st.get("cooldown_remaining")
        print(f"Cooldown: {delay if delay is not None else cfg['cooldown_seconds']}s. "
              f"Once unpaused and clear, start Ollama with {cfg['model'] or 'no preload'}.")
    for c in st.get("clients", []):
        print(f"Client {c['name']} {c['state']}")
