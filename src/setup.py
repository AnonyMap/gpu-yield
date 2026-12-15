# --- setup

def ask(question, args, default=True):
    if args.yes:
        return default
    if not sys.stdin.isatty():
        return default
    suffix = " [Y/n] " if default else " [y/N] "
    answer = input(question + suffix).strip().lower()
    return default if not answer else answer.startswith("y")


def sudo(cmd):
    print(f"  $ sudo {' '.join(cmd)}")
    return subprocess.run(["sudo", *cmd]).returncode == 0


def open_no_downgrade(req, timeout):
    """Open a URL following redirects, but never down from https to plain http — the
    rule github_get follows: no fetch made for an update may fall back to an
    unencrypted hop."""
    return urllib.request.build_opener(_SafeRedirect).open(req, timeout=timeout)


def download(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP}/{VERSION}"})
    with open_no_downgrade(req, 60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, shown = 0, -1
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 // total
                if pct // 10 != shown:
                    shown = pct // 10
                    print(f"    {dest.name}: {pct}% of {total / 2**30:.1f} GiB", flush=True)
    if total and done != total:
        raise OSError(f"download of {url} stopped at {done} of {total} bytes")
    return dest


def ollama_download_base():
    """The download folder of Ollama's latest release, by version number, so the packages
    and the checksums that vouch for them come from the same release."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(f"{OLLAMA_RELEASES}/latest", method="HEAD",
                                 headers={"User-Agent": f"{APP}/{VERSION}"})
    try:
        urllib.request.build_opener(NoRedirect).open(req, timeout=30).close()
    except urllib.error.HTTPError as e:
        m = re.search(r"/releases/tag/(v[\w.+-]+)$", e.headers.get("Location") or "")
        if e.code in (301, 302, 303, 307, 308) and m:
            return f"{OLLAMA_RELEASES}/download/{m.group(1)}"
    except OSError:
        pass
    return f"{OLLAMA_RELEASES}/latest/download"


def published_checksums(base):
    """{file name: sha256} from the release's sha256sum.txt."""
    req = urllib.request.Request(f"{base}/sha256sum.txt", headers={"User-Agent": f"{APP}/{VERSION}"})
    with open_no_downgrade(req, 60) as r:
        text = r.read(1 << 20).decode("utf-8", "replace")
    sums = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(?:\./)?(\S+)", line.strip())
        if m:
            sums[m.group(2)] = m.group(1).lower()
    return sums


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def install_ollama(backend):
    """Download and unpack Ollama next to the current install, then swap it in."""
    swap_ollama(stage_ollama(backend))


def stage_ollama(backend):
    """Download, check and unpack Ollama next to the current install; returns the folder.
    The running Ollama is untouched, so the AI can keep working during the download.
    A failed or interrupted download leaves the old Ollama in place."""
    if platform.machine() != "x86_64":
        die(f"unsupported CPU architecture: {platform.machine()}")
    if not shutil.which("zstd"):
        die("zstd is needed to unpack Ollama but was not found")
    staging = OLLAMA_DIR.with_name(OLLAMA_DIR.name + ".new")
    previous = OLLAMA_DIR.with_name(OLLAMA_DIR.name + ".old")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    packages = ["ollama-linux-amd64.tar.zst"]
    if backend == "rocm":
        packages.append("ollama-linux-amd64-rocm.tar.zst")
        log("  (the ROCm package is large; this can take a few minutes)")
    keep = "the current Ollama install was left as it was" if OLLAMA_DIR.exists() else \
           "nothing was installed"
    try:
        base = ollama_download_base()
        sums = published_checksums(base)
        for pkg in packages:
            archive = CACHE_DIR / pkg
            try:
                if pkg not in sums:
                    raise OSError(f"the release lists no checksum for {pkg}")
                download(f"{base}/{pkg}", archive)
                if sha256_file(archive) != sums[pkg]:
                    raise OSError(f"{pkg} doesn't match its published checksum "
                                  "(a damaged or altered download)")
                r = run(["tar", "--zstd", "-xf", str(archive), "-C", str(staging)])
                if r.returncode:
                    raise OSError(f"could not unpack {pkg}: {r.stderr.strip()[-300:]}")
            finally:
                archive.unlink(missing_ok=True)
        new_bin = staging / "bin/ollama"
        if not new_bin.exists():
            raise OSError("the download did not contain bin/ollama")
        if run([str(new_bin), "--version"]).returncode:
            raise OSError("the downloaded Ollama does not run on this system")
    except (OSError, http.client.HTTPException) as e:   # URLError and timeouts are OSErrors
        shutil.rmtree(staging, ignore_errors=True)
        die(f"Ollama install failed ({e}); {keep}")
    except BaseException:                    # Ctrl-C: don't leave a half-unpacked copy
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return staging


def swap_ollama(staging):
    """Put a staged Ollama in place of the current one. Stop Ollama first."""
    previous = OLLAMA_DIR.with_name(OLLAMA_DIR.name + ".old")
    shutil.rmtree(previous, ignore_errors=True)
    if OLLAMA_DIR.exists():
        OLLAMA_DIR.rename(previous)        # old libraries must not mix with the new ones
    staging.rename(OLLAMA_DIR)
    shutil.rmtree(previous, ignore_errors=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    link = BIN_DIR / "ollama"
    if link.is_symlink() or not link.exists():
        link.unlink(missing_ok=True)
        link.symlink_to(OLLAMA_BIN)
    log(f"  installed {run([str(OLLAMA_BIN), '--version']).stdout.strip().splitlines()[-1]}")


def check_conflicts(args):
    if run(["systemctl", "is-active", "--quiet", "ollama.service"]).returncode == 0 or \
       run(["systemctl", "is-enabled", "--quiet", "ollama.service"]).returncode == 0:
        warn("a system-wide ollama.service exists. It would hold the port and keep "
             "using the GPU during games.")
        if ask("Disable it?", args):
            sudo(["systemctl", "disable", "--now", "ollama.service"])
    for unit in ("homebrew.ollama.service", "ollama.service"):
        if user_systemctl("is-enabled", "--quiet", unit).returncode == 0 or \
           user_systemctl("is-active", "--quiet", unit).returncode == 0:
            warn(f"user service {unit} also runs Ollama.")
            if ask(f"Disable {unit}?", args):
                user_systemctl("disable", "--now", unit)


def open_firewall(cfg, args):
    """Open the AI port and the status page port to the local network only."""
    if cfg["network_profile"] == "local":
        log("  local profile, no ports to open")
        return
    if run(["systemctl", "is-active", "--quiet", "firewalld"]).returncode:
        log("  firewalld not active; nothing to open")
        return
    ip, net = lan_address()
    if not net:
        warn("could not work out your LAN subnet; open the ports manually if Hermes can't connect")
        return
    ports = [cfg["gateway_port"] if cfg["network_profile"] == "restricted" else cfg["port"]]
    if page_port(cfg):
        ports.append(page_port(cfg))
    names = " and ".join(str(p) for p in ports)
    if not ask(f"Allow port{'s' if len(ports) > 1 else ''} {names} from your local network "
               f"({net}) only? Needs sudo.", args):
        return
    done = True
    for port in ports:
        rule = (f'rule family="ipv4" source address="{net}" '
                f'port port="{port}" protocol="tcp" accept')
        done &= sudo(["firewall-cmd", "--permanent", f"--add-rich-rule={rule}"])
    # Ollama listens on IPv6 as well (its 0.0.0.0 means both), and IPv6 addresses can be
    # reachable from the internet with no NAT in between. Allow only local IPv6 (link-local
    # and private), first, then refuse the rest; Fedora's desktop zone otherwise lets high
    # ports through. Every port opened above gets the same limits, the status page's
    # included, so a page that ever listens on IPv6 is covered from the start.
    rules = [f'rule priority="-10" family="ipv6" source address="{src}" '
             f'port port="{port}" protocol="tcp" accept'
             for src in ("fe80::/10", "fc00::/7") for port in ports]
    rules += [f'rule priority="-9" family="ipv6" port port="{port}" protocol="tcp" reject'
              for port in ports]
    for rule in rules:
        done &= sudo(["firewall-cmd", "--permanent", f"--add-rich-rule={rule}"])
    if done:
        done = sudo(["firewall-cmd", "--reload"])
    if done:
        log(f"  allowed from {net}; IPv6 limited to local addresses")
    else:
        warn("the firewall wasn't fully set up (a sudo step failed); apps may not reach the "
             "AI, or it may answer more widely than intended. Try again: gpu-yield firewall")
    return done


def enable_linger(args):
    user = os.environ.get("USER") or HOME.name
    if run(["loginctl", "show-user", user, "-p", "Linger", "--value"]).stdout.strip() == "yes":
        return
    if run(["loginctl", "enable-linger", user]).returncode:
        sudo(["loginctl", "enable-linger", user])


# (name, download GB, description, smallest card in GB that fits it at a 64K context)
# Context memory decides what fits: agents like Hermes need 64K, and on these models it
# costs 2-4 GB on top of the download. Gaming Mode's interface needs up to ~2 GB more.
MODEL_CHOICES = [
    ("qwen3.5:9b", 6.6, "recommended: ~10.5 GB at 64K context, so it fits 12 GB cards; "
                        "accepts images", 0),
    ("gemma4:12b-it-qat", 7.2, "alternative with built-in tool calling; ~12 GB at 64K", 16),
    ("qwen3.5:4b", 3.4, "smallest; quick answers, weak at multi-step tool use", 0),
]


def detect_memory():
    """(system RAM GiB, largest GPU VRAM GiB); either may be None. On a shared-memory chip
    the GPU's memory is the system's, so that's what's reported for it."""
    ram_b = total_ram()
    ram = ram_b / 2**30 if ram_b else None
    vram = None
    for f in DRM_DIR.glob("card*/device/mem_info_vram_total"):
        try:
            vram = max(vram or 0, int(_read_text(f)) / 2**30)
        except ValueError:
            pass
    if vram is not None and ram and (memory_readings() or {}).get("shared"):
        vram = ram           # shared-memory chip: the GPU's memory is the system's
    return ram, vram


def choose_model(args):
    """Ask which model to use. Returns a model name, "" for skip, or None if no one can answer."""
    if getattr(args, "yes", False) or not sys.stdin.isatty():
        return None
    ram, vram = detect_memory()
    hw = ", ".join(x for x in (f"{vram:.0f} GB VRAM" if vram else "",
                               f"{ram:.0f} GB RAM" if ram else "") if x)
    print(f"\nWhich model should stay loaded while the PC is idle?" + (f"  (this PC: {hw})" if hw else ""))
    for i, (name, size, blurb, card) in enumerate(MODEL_CHOICES, 1):
        # Cards report a bit under their advertised size (a "16 GB" card shows ~15.98).
        short = f"   [needs a {card} GB card at 64K context; this one has {vram:.0f} GB]" \
            if card and vram and vram < card * 0.9 else ""
        print(f"  {i}) {name:<16} {'~' + format(size, 'g') + ' GB':<8} {blurb}{short}")
    n = len(MODEL_CHOICES)
    print(f"  {n + 1}) another model (type its Ollama name)")
    print(f"  {n + 2}) none for now (choose later with: gpu-yield model)")
    while True:
        answer = input("Choice [1]: ").strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= n:
            return MODEL_CHOICES[int(answer) - 1][0]
        if answer == str(n + 1):
            name = input("Ollama model name (e.g. gemma4:12b): ").strip()
            if name:
                return name
        elif answer == str(n + 2):
            return ""
        else:
            print(f"Enter a number from 1 to {n + 2}.")


def pull_and_load(cfg, name):
    """Download a model and load it into VRAM. True if it's ready to use; otherwise
    "download" (the download failed) or "refused" (it didn't load, or didn't fit)."""
    managed = cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT
    exe = str(OLLAMA_BIN) if managed else (shutil.which("ollama") or "ollama")
    env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{cfg['port']}")
    try:
        installed = [tag_name(m) for m in
                     Ollama(cfg).request("/api/tags", timeout=10).get("models", [])]
    except Exception:
        installed = []
    if any(same_model(name, m) for m in installed):
        # Already here. It may be one you made yourself (ollama create), which exists on
        # no server, so asking Ollama to download it again would only fail.
        log(f"  {name} is already on this PC; not downloading it again")
    else:
        try:
            failed = subprocess.run([exe, "pull", name], env=env).returncode
        except FileNotFoundError:
            warn(f"there's no `ollama` command here to download it with. Download it with "
                 f"your own Ollama (ollama pull {name}), then run: gpu-yield model {name}")
            return "download"
        if failed:
            warn(f"download failed; check the name, then retry with: gpu-yield model {name}")
            return "download"
    if guards_shared_fit(cfg):
        try:
            size = next((m.get("size") for m in Ollama(cfg).request("/api/tags", timeout=10)
                         .get("models", []) if same_model(tag_name(m), name)), None)
        except Exception:
            size = None
        budget = shared_budget()
        if size and budget and size > budget:
            warn(f"{name} ({size_text(size)}) is too big for this PC's shared memory; models up "
                 f"to about {size_text(budget)} fit. Not loading it: running out freezes the "
                 "whole board.")
            return "refused"
    log("  loading it into VRAM...")
    o = Ollama(dict(cfg, model=name))
    try:
        o.warm()
        loaded = o.loaded()
        share = gpu_share(loaded)
        log(f"  loaded, {share}% on GPU" if share is not None else "  loaded")
        if guards_gpu_fit(cfg) and spilled(loaded):
            try:
                o.request("/api/generate", {"model": name, "keep_alive": 0}, timeout=60)
            except Exception:
                pass
            warn(f"{name} at context {cfg['context_length']} doesn't fit in GPU memory "
                 f"({share}% fit), so it was unloaded. On ROCm, running part of a model from "
                 "system RAM has stalled the driver and shut down a PC. Choose a smaller model, "
                 "or lower context_length (allow_partial_gpu = true overrides this).")
            return "refused"
        if guards_shared_fit(cfg):
            left = mem_available()
            if left is not None and left < SHARED_MIN_FREE:
                try:
                    o.request("/api/generate", {"model": name, "keep_alive": 0}, timeout=60)
                except Exception:
                    pass
                warn(f"{name} at context {cfg['context_length']} left only {size_text(left)} "
                     "of memory for the rest of the PC, so it was unloaded: on a shared-memory "
                     "board, running out freezes everything. Choose a smaller model or lower "
                     "context_length.")
                return "refused"
        if verified_fit(loaded, name, cfg["context_length"]):
            save_fit(name, cfg["context_length"])
        problem, msg = placement_note(o, name, share)
        if msg and shared_memory_gpu() and share:
            msg = (f"{100 - share}% of {name} runs on the CPU, because Ollama sees less GPU "
                   "memory than the board has; it will be slow. gpu-yield doctor checks the "
                   "GPU memory limit (ttm.pages_limit)")
        if msg:
            (warn if problem else log)(("" if problem else "  ") + msg)
    except Exception as e:
        warn(f"{name} downloaded, but loading it failed ({e}), so it wasn't switched to")
        return "refused"
    return True


def cmd_model(args):
    if os.geteuid() == 0:
        die("run as your normal user, not with sudo")
    cfg = load_config()
    old = cfg["model"]
    print(f"Current model: {old or 'none'}")
    name = args.name
    if not name:
        name = choose_model(args)
        if name is None:
            die("no terminal to ask in; give the name: gpu-yield model <name>")
        if not name:
            print("No change.")
            return
    try:
        name = normalize_model_name(name)
    except ValueError as e:
        die(str(e))
    if cfg["alias"] and same_model(cfg["alias"], name):
        die(f"{name} is the fixed name gpu-yield gives the loaded model for your apps; choose "
            f"the real model, or change that name first: gpu-yield config alias OTHER-NAME")
    o = Ollama(cfg)
    if not o.ready():
        st = read_status() or {}
        if st.get("state") == "paused" and not st.get("games") and PullHelper.possible(cfg):
            return model_while_paused(cfg, name, old)
        die(f"Ollama isn't running right now ({STATE_TEXT.get(st.get('state'), 'unknown state')}). "
            "Try again when no game is running" + ("." if PullHelper.possible(cfg)
                                                   else " and gpu-yield isn't paused."))
    if busy_reason(read_status()):
        die(f"{busy_reason(read_status())} is running on the status page; switching models "
            "restarts the watcher, which would cut it off. Try again when it's done")
    cfg.update(with_profile(cfg, {"model": name}))
    if pull_and_load(cfg, name) is not True:
        sys.exit(1)
    alias = change_settings(with_profile(cfg, {"model": name}))["alias"]
    user_systemctl("restart", WATCHER_UNIT)   # the watcher picks up the new model
    print(f"\nNow using {name}." + (f" Apps set to use {alias} follow automatically."
                                    if alias else f" Set your AI apps to use {name} too."))
    if old and old != name:
        print(f"The old model is still on disk; free the space with: ollama rm {old}")


def model_while_paused(cfg, name, old):
    """`gpu-yield model NAME` while paused: download it with a private Ollama (the AI stays
    off) and choose it. It's loaded, and checked for fit, when the AI is resumed."""
    if busy_reason(read_status()):
        die(f"{busy_reason(read_status())} is running on the status page; choosing a model "
            "restarts the watcher, which would cut it off. Try again when it's done")
    print("The AI is paused, so the model is downloaded now and loaded when you resume.")
    helper = PullHelper(cfg, owner="c")
    found = None
    try:
        if not helper.start():
            die("couldn't start Ollama to download with; try again after: gpu-yield resume")
        try:
            installed = helper.client.request("/api/tags", timeout=10).get("models", [])
        except Exception:
            installed = []
        found = next((m for m in installed if same_model(name, tag_name(m))), None)
        if found:
            log(f"  {name} is already on this PC; not downloading it again")
        else:
            env = dict(os.environ, OLLAMA_HOST=helper.client.base.removeprefix("http://"))
            pull = subprocess.Popen([str(OLLAMA_BIN), "pull", name], env=env)
            while pull.poll() is None:
                time.sleep(2)
                games = (read_status() or {}).get("games")
                if games:                # games come first, as for the page's downloads
                    pull.terminate()
                    pull.wait()
                    die(f"stopped: a game started ({', '.join(map(str, games))}). Run the same "
                        "command again afterwards; it continues where it stopped if that's soon.")
            if pull.returncode:
                warn(f"download failed; check the name, then retry with: gpu-yield model {name}")
                sys.exit(1)
            try:
                found = next((m for m in helper.client.request("/api/tags", timeout=10)
                              .get("models", []) if same_model(name, tag_name(m))), None)
            except Exception:
                found = None
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue the download.")
        sys.exit(130)
    finally:
        helper.stop()
    size, budget = (found or {}).get("size"), shared_budget()
    if guards_shared_fit(cfg) and size and budget and size > budget:
        warn(f"{name} ({size_text(size)}) is too big for this PC's shared memory; models up "
             f"to about {size_text(budget)} fit. It's downloaded, but not chosen: running out "
             "freezes the whole board.")
        sys.exit(1)
    if busy_reason(read_status()):       # started on the page meanwhile
        die(f"{name} is downloaded, but {busy_reason(read_status())} is running on the status "
            f"page now, and choosing it restarts the watcher. When that's done, run: "
            f"gpu-yield model {name}")
    alias = change_settings(with_profile(cfg, {"model": name}))["alias"]
    user_systemctl("restart", WATCHER_UNIT)   # the watcher picks up the new model, still paused
    print(f"\nChose {name}; it loads when you run: gpu-yield resume"
          + (f"\nApps set to use {alias} follow automatically." if alias
             else f"\nSet your AI apps to use {name} too."))
    if old and old != name:
        print(f"The old model is still on disk; free the space with the status page, "
              f"or after resuming: ollama rm {old}")


def fmt_setting(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (str, list, dict)):
        return json.dumps(value)
    return str(value)


def cmd_config(args):
    if not CONFIG_FILE.exists():
        die("no config yet; run: gpu-yield setup")
    if args.key is None:
        cfg = load_config()
        print(f"Settings ({CONFIG_FILE}):")
        for k in DEFAULTS:
            if k == "ollama_env":
                continue
            v = ('"(set)"' if cfg[k] else '""') if k in SECRET_SETTINGS else fmt_setting(cfg[k])
            if k == "backend" and cfg[k] == "auto":
                v += f"  (currently {resolve_backend(cfg)})"
            print(f"  {k:<22} {v}" + ("" if cfg[k] == DEFAULTS[k] else "   *changed"))
        for k, v in cfg["ollama_env"].items():
            print(f"  {'env.' + k:<22} {json.dumps(v)}")
        print("\nChange a setting:   gpu-yield config KEY VALUE")
        print("Ollama variables:   gpu-yield config env.NAME VALUE   (\"\" removes it)")
        print("Lists take commas:  gpu-yield config extra_processes \"game1,game2.exe\"")
        return
    key = args.key
    if args.value is None:
        cfg = load_config()
        if key.startswith("env."):
            print(json.dumps(cfg["ollama_env"].get(key[4:], "")))
        elif key in DEFAULTS:
            print(('"(set)"' if cfg[key] else '""') if key in SECRET_SETTINGS else fmt_setting(cfg[key]))
        else:
            die(f"unknown setting {key!r}; run gpu-yield config to list them")
        return
    if key == "model":
        die(f"use: gpu-yield model {args.value}   (it downloads the model as well)")
    if key in ("ollama_env", "models", "clients") or (key not in DEFAULTS and not key.startswith("env.")):
        die(f"unknown setting {key!r}; run gpu-yield config to list them")
    if key in SECRET_SETTINGS and args.value not in ("-", ""):
        # On the command line, other users can see it while it runs, and it's kept in
        # your shell history.
        die(f"type it at a prompt instead: gpu-yield config {key} -   (nothing changed)")
    if key in SECRET_SETTINGS and args.value == "-":
        # Typed at a prompt, so it stays out of shell history and process listings.
        import getpass
        if not sys.stdin.isatty():
            args.value = sys.stdin.readline().rstrip("\n")
        else:
            args.value = getpass.getpass(f"{key} (input hidden" + (
                "; press Enter to make up a strong one): " if key == "control_password" else "): "))
        if not args.value and key == "control_password":
            import secrets
            args.value = secrets.token_urlsafe(15)
            print(f"Generated password: {args.value}\n(Saved in the browser after you enter it "
                  "once on the status page.)")
    if key == "control_password" and args.value and len(args.value) < 8:
        die("use at least 8 characters for the control password; nothing changed")
    if key == "env.OLLAMA_HOST" and args.value != "":
        die("OLLAMA_HOST is set by gpu-yield from the port setting (gpu-yield config port "
            "N); changing it here would lose the AI's connection to Ollama. Nothing changed")
    if key not in LIVE_SETTINGS and \
            user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0:
        reason = busy_reason(read_status())
        if reason:
            die(f"{reason} is running, and this change restarts the watcher, which would cut "
                "it off. Try again when it's done; nothing changed")
    if key.startswith("env."):
        # llama-server stops on a value it can't read, and then no model loads at all.
        name, value = key[4:], args.value.strip()
        if value and name in ("LLAMA_ARG_CACHE_RAM", "LLAMA_ARG_CTX_CHECKPOINTS") and \
                not re.fullmatch(r"-?\d+", value):
            die(f"{name} must be a whole number (MiB for the cache; -1 means no limit); "
                "nothing changed")
        if value and name == "LLAMA_ARG_LOAD_MODE" and \
                value not in ("auto", "none", "mmap", "mlock", "mmap+mlock", "dio"):
            die("LLAMA_ARG_LOAD_MODE must be one of auto, none, mmap, mlock, mmap+mlock, dio; "
                "nothing changed")
        cfg = change_settings(env=(key[4:], args.value))
    else:
        try:
            value = parse_setting(key, args.value)
        except ValueError as e:
            die(f"{e}; nothing changed")
        cfg = change_settings({key: value})
    shown = json.dumps(cfg["ollama_env"].get(key[4:], "")) if key.startswith("env.") \
        else ('"(set)"' if cfg[key] else '""') if key in SECRET_SETTINGS else fmt_setting(cfg[key])
    print(f"{key} = {shown}")
    running = user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0
    if running and key in LIVE_SETTINGS:
        print("Applied within a few seconds; the AI keeps running.")
    elif running:
        user_systemctl("restart", WATCHER_UNIT)
        print("Applied (watcher restarted; the model reloads in a moment).")
    if key == "context_length":
        print(f"Set context_length and ollama_num_ctx to {cfg[key]} in Hermes's config too.")
    elif key == "backend":
        print("The ROCm backend is a separate download: if it isn't installed yet, Ollama keeps "
              "using Vulkan until you run: gpu-yield setup --reinstall")
    elif key == "status_page":
        print(f"Status page: {status_url(cfg)}" if page_port(cfg)
              else "Status page off. gpu-yield status still works on this PC; status --host "
                   "and wake from other PCs need the page.")
    elif key in ("port", "status_port"):
        print("If the firewall is on, open the new port with: gpu-yield firewall")
    elif key == "control_password":
        print(f"Controls on the status page are {'on' if cfg[key] else 'off'}"
              + (f": {status_url(cfg)}" if page_port(cfg)
                 else ", but the page itself is off (gpu-yield config status_page true)"))


def hermes_snippet(cfg):
    ip, _ = lan_address()
    restricted = cfg["network_profile"] == "restricted"
    if cfg["network_profile"] == "local":
        ip = "127.0.0.1"
    return f"""\
# ~/.hermes/config.yaml on the other computer
model:
  default: {cfg['alias'] or cfg['model'] or '<the model you choose with gpu-yield model>'}
  provider: custom
  base_url: {'https' if restricted else 'http'}://{ip or '<this-pc-ip>'}:{cfg['gateway_port'] if restricted else cfg['port']}/v1
  context_length: {cfg['context_length']}
  ollama_num_ctx: {cfg['context_length']}"""


def cmd_setup(args):
    if os.geteuid() == 0:
        die("run setup as your normal user, not with sudo (it asks for sudo when needed)")
    if tomllib is None:
        die("Python 3.11+ is required")
    if user_systemctl("show-environment").returncode:
        die("cannot reach the systemd user manager")

    log("1/8 Config")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        write_private(CONFIG_FILE, CONFIG_TEMPLATE)
        log(f"  wrote {CONFIG_FILE}")
    overrides = {k: v for k, v in (("context_length", args.context), ("backend", args.backend))
                 if v is not None}
    if args.model is not None:        # check it before changing anything
        try:
            normalize_model_name(args.model)
        except ValueError as e:
            die(f"{e}; nothing changed")
    cfg = change_settings(overrides) if overrides else load_config()
    # A new model is saved to the config only once it has downloaded (step 7), so a typo
    # or a failed download leaves the working model in place.
    new_model = args.model if args.model is not None else \
        (None if cfg["model"] else choose_model(args) or None)
    if new_model:
        try:
            new_model = normalize_model_name(new_model)
        except ValueError as e:
            die(f"{e}; nothing changed")
        if cfg["alias"] and same_model(cfg["alias"], new_model):
            die(f"{new_model} is the fixed name for your apps; choose the real model")
        if cfg["model"] and same_model(cfg["model"], new_model):
            new_model = None
    if new_model and args.skip_pull:          # you'll download it yourself
        cfg, new_model = change_settings({"model": new_model}), None
    managed = cfg["ollama_unit"] == MANAGED_OLLAMA_UNIT
    shown = f"{new_model} (downloaded in step 7)" if new_model else cfg["model"] or "none yet"
    log(f"  model {shown}, context {cfg['context_length']}, "
        f"backend {resolve_backend(cfg)}" + (" (auto)" if cfg["backend"] == "auto" else ""))

    log("2/8 Checking for other Ollama installs")
    check_conflicts(args)

    log("3/8 Ollama")
    staged = None
    if not managed:
        log(f"  using your own unit {cfg['ollama_unit']}")
    elif OLLAMA_BIN.exists() and not args.reinstall and backend_installed(cfg) is not False:
        log(f"  already installed at {OLLAMA_DIR} (--reinstall to update)")
    else:
        if OLLAMA_BIN.exists() and not args.reinstall:
            log("  the ROCm part of Ollama isn't installed yet; downloading it")
        staged = stage_ollama(resolve_backend(cfg))     # the AI keeps running meanwhile
    was_running = user_systemctl("is-active", "--quiet", WATCHER_UNIT).returncode == 0
    if was_running:
        user_systemctl("stop", WATCHER_UNIT)
    try:
        if staged:
            swap_ollama(staged)

        log("4/8 Services")
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        me = Path(__file__).resolve()
        if me != BIN_PATH.resolve():
            # Copy beside it, then swap: a full disk mustn't leave a cut-off script that
            # can't even run `gpu-yield rollback`.
            tmp = BIN_DIR / f".{APP}.new"
            shutil.copy2(me, tmp)
            tmp.chmod(0o755)
            os.replace(tmp, BIN_PATH)
        BIN_PATH.chmod(0o755)
        write_unit(WATCHER_UNIT, watcher_unit_text())
        ensure_ollama_unit(cfg)
        user_systemctl("daemon-reload")
    except BaseException:
        if was_running:              # a failed step keeps what worked before; keep the AI too
            user_systemctl("start", WATCHER_UNIT)
        raise
    r = user_systemctl("enable", "--now", WATCHER_UNIT)
    if r.returncode:
        die(f"could not start the watcher: {r.stderr.strip()}")
    enable_linger(args)
    log(f"  watcher running; installed as {BIN_PATH}")

    log("5/8 Firewall")
    if args.no_firewall:
        log("  skipped")
    else:
        open_firewall(cfg, args)

    log("6/8 Wake-on-LAN")
    enable_wol(args)

    log("7/8 Model")
    target, failed = new_model or cfg["model"], False
    if not target:
        log("  none chosen; pick one any time with: gpu-yield model")
    elif args.skip_pull:
        log("  skipped")
    elif not Ollama(cfg).wait_ready(60):
        st = read_status() or {}
        warn(f"Ollama isn't up (state: {STATE_TEXT.get(st.get('state'))}). "
             f"Download the model later with: gpu-yield model {target}")
        failed = bool(new_model)
    else:
        selection = with_profile(cfg, {"model": target}) if new_model and args.context is None else {"model": target}
        result = pull_and_load(dict(cfg, **selection), target)
        if result is True:
            if new_model:
                cfg = change_settings(selection)
                user_systemctl("restart", WATCHER_UNIT)
        else:
            failed = True
            if new_model:
                warn(f"kept {cfg['model'] or 'no model'}" + (
                    f"; try again with: gpu-yield model {new_model}" if result == "download"
                    else "; choose a model that fits with: gpu-yield model"))
            elif result == "refused":
                warn(f"your current model, {target}, doesn't fit; choose a smaller one with: "
                     "gpu-yield model")

    log("8/8 Done\n")
    print(hermes_snippet(cfg))
    page = status_url(cfg) if page_port(cfg) else "off"
    print(f"""
Status page: {page}

Useful commands:
  gpu-yield status      gpu-yield doctor      gpu-yield config
  gpu-yield pause       gpu-yield resume      gpu-yield model
  journalctl --user -u gpu-yield -f""")
    if failed:
        sys.exit(1)


def cmd_uninstall(args):
    try:
        cfg = load_config()
        where = models_dir(cfg)                # before --purge removes the config
    except SystemExit:
        cfg, where = None, HOME / ".ollama/models"
    rec = alias_record()
    if cfg and rec.get("name"):                # the fixed name's copy, if gpu-yield made it
        o = Ollama(cfg)
        try:
            entry = next((m for m in o.request("/api/tags", timeout=5).get("models", [])
                          if same_model(tag_name(m), rec["name"])), None)
            if entry and alias_owns(rec, entry.get("digest")):
                o.request("/api/delete", {"model": rec["name"]}, method="DELETE", timeout=30)
                print(f"Removed the fixed name {rec['name']} from Ollama.")
        except Exception:
            print(f"Ollama isn't running, so the fixed name {rec['name']} wasn't removed; "
                  f"once Ollama runs again: ollama rm {rec['name']}")
    user_systemctl("disable", "--now", WATCHER_UNIT)
    user_systemctl("stop", MANAGED_OLLAMA_UNIT)
    for unit in (WATCHER_UNIT, MANAGED_OLLAMA_UNIT):
        (UNIT_DIR / unit).unlink(missing_ok=True)
    user_systemctl("daemon-reload")
    BIN_PATH.unlink(missing_ok=True)
    link = BIN_DIR / "ollama"
    if link.is_symlink() and str(OLLAMA_DIR) in os.readlink(link):
        link.unlink()
    print("Services removed.")
    if args.purge:
        for d in (OLLAMA_DIR, OLLAMA_DIR.with_name(OLLAMA_DIR.name + ".new"),
                  OLLAMA_DIR.with_name(OLLAMA_DIR.name + ".old"), CONFIG_DIR, STATE_DIR, CACHE_DIR):
            shutil.rmtree(d, ignore_errors=True)
        print("Ollama install, config and state removed.")
    print(f"Downloaded models are kept in {where} (delete it to free the space).")
    print("If setup opened the firewall: sudo firewall-cmd --permanent --list-rich-rules, then "
          "--remove-rich-rule='<rule>' and sudo firewall-cmd --reload")
