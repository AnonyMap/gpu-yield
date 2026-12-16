# --- update

def parse_version(text):
    try:
        return tuple(int(x) for x in text.strip().lstrip("v").split("-")[0].split("."))
    except ValueError:
        return (0,)


def declared_version(source):
    m = re.search(rb'^VERSION = "([^"]+)"', source, re.M)
    return m.group(1).decode() if m else None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects without carrying the token to another host, and never from
    HTTPS down to plain HTTP."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if old.scheme == "https" and new.scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "refused a redirect to plain HTTP",
                                         headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and new.hostname != old.hostname:
            for h in ("Authorization", "authorization"):
                new_req.headers.pop(h, None)
                new_req.unredirected_hdrs.pop(h, None)
        return new_req


def github_get(cfg, path, raw=False, timeout=30, auth=True):
    """GET from GitHub's API. The token (for a private update repo) is sent only when
    `auth`, and only to GitHub's API itself."""
    api = urllib.parse.urlsplit(GITHUB_API)
    if api.scheme != "https" and api.hostname not in ("127.0.0.1", "localhost", "::1"):
        die(f"GPU_YIELD_GITHUB_API must be an https address, not {api.scheme}:// "
            "(only a loopback address may be plain http, for the tests)")
    headers = {
        "User-Agent": f"{APP}/{VERSION}",
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if auth and cfg["github_token"]:
        headers["Authorization"] = f"Bearer {cfg['github_token']}"
    req = urllib.request.Request(GITHUB_API + path, headers=headers)
    opener = urllib.request.build_opener(_SafeRedirect)
    with opener.open(req, timeout=timeout) as r:
        return r.read()


def fetch_latest(cfg):
    repo = cfg["update_repo"] or BUILTIN_REPO
    if not repo:
        die("no update source: set update_repo = \"owner/name\" in " + str(CONFIG_FILE))
    branch = cfg["update_branch"]
    try:
        data = github_get(cfg, f"/repos/{repo}/contents/{APP}?ref={branch}", raw=True)
        if cfg.get("update_public_key"):
            try:
                signature = github_get(cfg, f"/repos/{repo}/contents/{APP}.sig?ref={branch}", raw=True)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    die(f"{APP}.sig not found in {repo} on branch {branch}, and update_public_key "
                        "requires a signed release; nothing installed")
                raise
            verify_release(cfg, data, signature)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            die(f"{APP} not found in {repo} on branch {branch}. "
                "If the repo is private, set github_token in the config.")
        if e.code in (401, 403):
            die(f"GitHub refused the request ({e.code}: {http_error_detail(e)}). Check "
                "github_token; without one GitHub allows 60 requests an hour.")
        die(f"GitHub error {e.code}: {http_error_detail(e)}")
    except urllib.error.URLError as e:
        die(f"could not reach GitHub: {e.reason}")
    except (OSError, http.client.HTTPException) as e:   # connection dropped mid-download
        die(f"the download from GitHub was cut off ({e!r}); try again")
    return repo, data


def changelog_entries(text, old, new):
    """Sections of CHANGELOG.md ("## 1.6.0 ...") for versions after old, up to new."""
    out = []
    for section in re.split(r"^## ", text, flags=re.M)[1:]:
        version = section.split(None, 1)[0] if section.strip() else ""
        if parse_version(old) < parse_version(version) <= parse_version(new):
            out.append("## " + section.strip())
    return out


def print_whats_new(cfg, repo, old, new, max_lines=40):
    try:
        text = github_get(cfg, f"/repos/{repo}/contents/CHANGELOG.md?ref={cfg['update_branch']}",
                          raw=True, timeout=10).decode(errors="replace")
    except Exception:
        return      # the changelog is a nicety; never block an update on it
    lines = "\n\n".join(changelog_entries(text, old, new)).splitlines()
    if not lines:
        return
    print("\nWhat's new:")
    for line in lines[:max_lines]:
        print("  " + line)
    if len(lines) > max_lines:
        print(f"  ... (full list: https://github.com/{repo}/blob/{cfg['update_branch']}/CHANGELOG.md)")
    print()


def install_script(source, label, idle_cfg=None):
    """Validate a gpu-yield script, swap it in atomically, and let it migrate itself."""
    version = declared_version(source)
    if not version:
        die(f"{label} doesn't look like gpu-yield (no VERSION line); nothing changed")
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BIN_DIR / f".{APP}.new"
    tmp.write_bytes(source)
    tmp.chmod(0o755)
    check = run([sys.executable, str(tmp), "--version"])
    if check.returncode or check.stdout.strip() != version:
        tmp.unlink(missing_ok=True)
        die(f"{label} failed its self-test, so nothing changed:\n{check.stderr.strip()[-800:]}")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    installed = declared_version(BIN_PATH.read_bytes()) if BIN_PATH.exists() else None
    if idle_cfg and (game_running(idle_cfg) or watcher_busy(idle_minutes=15)):
        tmp.unlink(missing_ok=True)
        log("the PC got busy during validation; update postponed")
        return None
    # Keep the backup pointing at a genuinely different version: reinstalling the same
    # version (--force, or --file with an equal number) must not overwrite it.
    if installed and installed != version:
        shutil.copy2(BIN_PATH, PREVIOUS_FILE)
    os.replace(tmp, BIN_PATH)
    # The NEW code rewrites its own units and restarts the watcher, so changes to the
    # service files in a release take effect without re-running setup. Versions before
    # 1.1 have no _post-update step; restart the watcher directly for those.
    post = run([sys.executable, str(BIN_PATH), "_post-update"])
    if post.returncode == 0:
        print(post.stdout, end="", flush=True)
    else:
        user_systemctl("daemon-reload")
        if user_systemctl("is-enabled", "--quiet", WATCHER_UNIT).returncode == 0:
            user_systemctl("restart", WATCHER_UNIT)
        else:
            user_systemctl("try-restart", WATCHER_UNIT)
    return version


def cmd_post_update(args):
    try:
        cfg = load_config()
    except SystemExit:
        cfg = None          # the watcher itself waits safely for a broken config to be fixed
        log(f"WARNING: this version can't use your config file ({CONFIG_FILE}); the AI stays "
            "off until it's fixed. gpu-yield doctor shows the problem, or undo with: "
            "gpu-yield rollback")
    write_unit(WATCHER_UNIT, watcher_unit_text())
    if cfg:
        ensure_ollama_unit(cfg)
    user_systemctl("daemon-reload")
    # Restart it if it's set to start at boot, or simply running (started by hand): an old
    # watcher must not keep running against the new service files.
    enabled = user_systemctl("is-enabled", "--quiet", WATCHER_UNIT).returncode == 0
    if user_systemctl("restart" if enabled else "try-restart", WATCHER_UNIT).returncode == 0 \
            and (enabled or user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0):
        log("watcher restarted on the new version (the model reloads in a moment)")


def ollama_versions(cfg):
    installed = latest = None
    if OLLAMA_BIN.exists():
        m = re.search(r"(\d+\.\d+\.\d+)", run([str(OLLAMA_BIN), "--version"]).stdout)
        installed = m.group(1) if m else None
    try:
        latest = json.loads(github_get(cfg, "/repos/ollama/ollama/releases/latest",
                                       auth=False))["tag_name"].lstrip("v")
    except Exception:
        pass
    return installed, latest


def update_from_file(path):
    src = Path(path).expanduser()
    if not src.is_file():
        die(f"no such file: {src}")
    if BIN_PATH.exists() and src.resolve() == BIN_PATH.resolve():
        die(f"{src} is the installed copy; point --file at the new version instead")
    source = src.read_bytes()
    cfg = load_config()
    if cfg["update_public_key"]:
        try:
            verify_release(cfg, source, Path(str(src) + ".sig").read_bytes())
        except OSError as e:
            die(f"cannot read release signature: {e}")
    version = declared_version(source)
    if not version:
        die(f"{src} doesn't look like gpu-yield (no VERSION line); nothing changed")
    if parse_version(version) < parse_version(VERSION):
        log(f"note: {src} is version {version}, older than the installed {VERSION} (installing it anyway)")
    elif parse_version(version) == parse_version(VERSION):
        log(f"note: {src} has the same version number as the installed copy ({VERSION})")
    log(f"installing gpu-yield {version} from {src}")
    replaced = VERSION
    install_script(source, str(src))
    note_skip(replaced, version)
    log(f"gpu-yield is now {version}. Undo with: gpu-yield rollback")


def note_skip(replaced, installed):
    """Going back to an older version on purpose: automatic updates must not reinstall the
    one just left (or anything up to it). A manual `gpu-yield update` clears this."""
    if parse_version(installed) < parse_version(replaced):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SKIP_FILE.write_text(replaced)
        log(f"automatic updates will skip {replaced} and older")
    else:
        SKIP_FILE.unlink(missing_ok=True)


def auto_update_blocked(latest):
    """True if automatic updates were told (by a rollback) not to install this version."""
    try:
        return parse_version(latest) <= parse_version(SKIP_FILE.read_text())
    except OSError:
        return False


def cmd_update(args):
    if os.geteuid() == 0:
        die("run as your normal user, not with sudo")
    if args.file:
        if args.check or args.ollama:
            die("--file installs that file; it can't be combined with --check or --ollama")
        update_from_file(args.file)
        return
    cfg = load_config()
    if args.if_idle and game_running(cfg):
        log("a game is running; update postponed")
        return
    repo, source = fetch_latest(cfg)
    latest = declared_version(source)
    if not latest:
        die(f"the {APP} file in {repo} has no VERSION line")
    newer = parse_version(latest) > parse_version(VERSION)
    updated_self = False
    if newer and args.if_idle and auto_update_blocked(latest):
        log(f"skipping gpu-yield {latest}: you rolled back from it")
        newer = False

    managed = cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT
    o_installed, o_latest = ollama_versions(cfg) if managed else (None, None)
    o_newer = bool(o_installed and o_latest and parse_version(o_latest) > parse_version(o_installed))

    if args.check:
        print(f"gpu-yield: installed {VERSION}, latest {latest} in {repo}"
              + ("  -> update available" if newer else "  (up to date)"))
        if managed:
            print(f"Ollama:    installed {o_installed or '?'}, latest {o_latest or '?'}"
                  + ("  -> run: gpu-yield update --ollama" if o_newer else ""))
        if newer:
            print_whats_new(cfg, repo, VERSION, latest)
        return

    if newer or args.force:
        if newer:
            print_whats_new(cfg, repo, VERSION, latest)
        log(f"updating gpu-yield {VERSION} -> {latest} from {repo}")
        if args.if_idle and (game_running(cfg) or watcher_busy(idle_minutes=15)):
            log("the PC got busy during the download; update postponed")
            return
        if not install_script(source, f"version {latest} from {repo}", cfg if args.if_idle else None):
            return
        updated_self = True
        SKIP_FILE.unlink(missing_ok=True)   # a deliberate update ends any rollback hold
        log(f"gpu-yield is now {latest}. Undo with: gpu-yield rollback")
    else:
        log(f"gpu-yield {VERSION} is up to date")

    if args.ollama:
        if not managed:
            log("Ollama is managed outside gpu-yield; update it the way you installed it")
        elif not o_installed and not args.force:
            log("Ollama isn't installed; install it with: gpu-yield setup --reinstall")
        elif not o_latest and not args.force:
            log(f"couldn't check for a newer Ollama (you have {o_installed}); try again later")
        elif not o_newer and not args.force:
            log(f"Ollama {o_installed} is up to date")
        elif args.if_idle and game_running(cfg):
            log("a game started; Ollama update postponed")
        else:
            log(f"updating Ollama {o_installed} -> {o_latest} (backend {resolve_backend(cfg)})")
            staged = stage_ollama(resolve_backend(cfg))     # the AI keeps running meanwhile
            # A gpu-yield update in this same run restarted the watcher, so its model reload
            # is ours, not a sign of use.
            if args.if_idle and (game_running(cfg) or
                                 watcher_busy(idle_minutes=15, loading=not updated_self)):
                shutil.rmtree(staged, ignore_errors=True)
                log("the PC got busy during the download; Ollama update postponed")
                return
            was_running = user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0
            user_systemctl("stop", WATCHER_UNIT)
            try:
                swap_ollama(staged)
            finally:
                if was_running:
                    user_systemctl("start", WATCHER_UNIT)
    elif o_newer:
        log(f"Ollama {o_latest} is available (you have {o_installed}): gpu-yield update --ollama")


def cmd_rollback(args):
    if not PREVIOUS_FILE.exists():
        die("no previous version saved; rollback only works after an update")
    source = PREVIOUS_FILE.read_bytes()
    target = declared_version(source)
    current = BIN_PATH.read_bytes() if BIN_PATH.exists() else None
    log(f"rolling back gpu-yield {VERSION} -> {target}")
    replaced = VERSION
    install_script(source, "the saved previous version")
    if current:                       # so a second rollback undoes the first
        PREVIOUS_FILE.write_bytes(current)
    note_skip(replaced, target)
    log(f"gpu-yield is now {target}")


def verify_release(cfg, source, signature):
    """Verify exact script bytes against an independently installed public key."""
    try:
        with tempfile.TemporaryDirectory() as folder:
            sig = Path(folder) / "signature"
            sig.write_bytes(signature)
            subprocess.run(["openssl", "dgst", "-sha256", "-verify",
                            str(Path(cfg["update_public_key"]).expanduser()),
                            "-signature", str(sig)], input=source, capture_output=True,
                           check=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        die(f"release signature check failed ({e}); nothing installed")
