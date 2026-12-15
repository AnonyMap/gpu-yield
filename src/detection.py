# ----------------------------------------------------------------------- game detection

def process_age(pid):
    """Seconds since a process started, or 0 if unknown."""
    try:
        start = int(_read_text(Path(f"/proc/{pid}/stat")).rsplit(")", 1)[1].split()[19])
        uptime = float(_read_text(Path("/proc/uptime")).split()[0])
        return uptime - start / os.sysconf("SC_CLK_TCK")
    except (ValueError, IndexError):
        return 0.0


_NO_CMDLINE = set()   # (pid, inode) of kernel threads and zombies: their cmdline stays empty
_GPU_EXES = []        # Windows programs outside Steam using the GPU, from the last scan
PF_KTHREAD = 0x00200000


def _never_has_cmdline(pid):
    """A kernel thread or a zombie: neither will ever have a command line."""
    try:
        fields = _read_text(Path(f"/proc/{pid}/stat")).rsplit(")", 1)[1].split()
        return fields[0] == "Z" or bool(int(fields[6]) & PF_KTHREAD)
    except (IndexError, ValueError):
        return False


def scan_games(cfg):
    """Return {pid: label} for every running game.

    Steam starts each game as `reaper SteamLaunch AppId=<id> -- <game command>` and the
    reaper lives as long as the game does, so it is a reliable "a game is running" flag.

    Windows games launched outside Steam (Heroic, Lutris, or a Heroic shortcut that hands
    off to an already-running Heroic and exits) have no reaper, but Wine/Proton keeps a
    `wineserver` process alive for as long as the game runs. It only counts when no Steam
    game is present, because Steam's Proton games run one too and `ignore_appids` must
    still be able to exempt them.
    """
    found = {}
    extra = {_norm_proc(x.encode()) for x in cfg["extra_processes"]}
    ignore = set(cfg["ignore_appids"])
    detect_wine = cfg["detect_wine"]
    steam_present = False             # Steam is running a game that counts
    wine_pids, exes = [], []
    try:          # scandir gives each /proc entry's inode for free: a reused pid gets a new one
        entries = [(e.name, e.inode()) for e in os.scandir("/proc") if e.name.isdigit()]
    except OSError:
        return found
    empty = set()
    for pid, inode in entries:
        if (pid, inode) in _NO_CMDLINE:
            empty.add((pid, inode))
            continue
        raw = _read_cmdline(pid)
        if not raw:
            # Half of /proc on a typical desktop is kernel threads, which never get a
            # command line. A process caught mid-exec (Steam starting a game) briefly has
            # none either, so only the kernel's own threads and zombies are remembered.
            if _never_has_cmdline(pid):
                empty.add((pid, inode))
            continue
        base = _basename(raw.partition(b"\0")[0])
        if base == b"reaper" and b"\0SteamLaunch\0" in raw:
            if len(raw) >= _CMDLINE_PEEK:
                raw = _read_cmdline(pid, full=True)
            argv = raw.rstrip(b"\0").split(b"\0")
            appid = next((a[6:].decode(errors="replace") for a in argv if a.startswith(b"AppId=")), "?")
            if appid == "0" or appid in ignore:
                continue      # not a game that counts; a Heroic game run beside it still does
            steam_present = True
            found[int(pid)] = game_label(appid, argv)
        elif extra and (_norm_proc(base) in extra or _norm_proc(_read_comm(pid)) in extra):
            found[int(pid)] = base.decode(errors="replace")
        elif detect_wine:
            if base == b"wineserver":
                wine_pids.append(int(pid))
            elif base[-4:].lower() == b".exe" and not _is_wine_helper(base):
                exes.append((pid, base.decode(errors="replace")))
    _NO_CMDLINE.clear()
    _NO_CMDLINE.update(empty)          # only those still present: the set can't grow
    _GPU_EXES.clear()
    if wine_pids and not steam_present:
        # Wine also runs briefly for things that aren't games: Steam's install scripts,
        # redistributable installers, Proton's own helpers. A game draws with the GPU, so
        # only a Windows program that has the GPU open counts.
        # A Windows program Steam ran under Proton for an ignored AppId is part of that
        # app, not a game: Steam marks it with STEAM_COMPAT_APP_ID. Only that mark counts,
        # and only for AppIds you listed: Heroic and Lutris (umu) set their own, often 0.
        gpu = [(pid, name) for pid, name in exes
               if _uses_gpu(pid) and not (ignore and _steam_appid(pid) in ignore)]
        _GPU_EXES[:] = [int(pid) for pid, _ in gpu]
        playing = [name for _, name in gpu]
        if playing:
            for pid in wine_pids:
                found[pid] = playing[0] + WINE_SUFFIX
    return found


WINE_SUFFIX = " (Wine, outside Steam)"
WINE_CONFIRM_SECONDS = 5
GPU_DEVICE_DIR = "/dev/dri/"


def _uses_gpu(pid):
    """True if the process has a GPU device (/dev/dri/renderD*, card*) open."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return False
    for fd in fds:
        try:
            if os.readlink(f"/proc/{pid}/fd/{fd}").startswith(GPU_DEVICE_DIR):
                return True
        except OSError:
            continue
    return False


def _steam_appid(pid):
    """The AppId Steam's Proton launch gave a process (STEAM_COMPAT_APP_ID), or None.
    SteamAppId isn't used: games started from a non-Steam shortcut inherit the shortcut's."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = f.read(1 << 20)
    except OSError:
        return None
    for var in (b"STEAM_COMPAT_APP_ID=",):
        m = re.search(rb"(?:^|\0)" + re.escape(var) + rb"(\d+)", env)
        if m:
            return m.group(1).decode()
    return None


def _is_wine_helper(base):
    name = base.lower()
    return name in _WINE_HELPERS or name.startswith(_WINE_HELPER_PREFIXES)


def game_running(cfg):
    return bool(scan_games(cfg))


_CMDLINE_PEEK = 4096

# Programs Wine itself runs inside every prefix; never the game.
_WINE_HELPERS = {s.encode() for s in (
    "services.exe", "winedevice.exe", "explorer.exe", "plugplay.exe", "svchost.exe",
    "rpcss.exe", "conhost.exe", "start.exe", "tabtip.exe", "rundll32.exe", "wineboot.exe",
    "winemenubuilder.exe", "steam.exe", "steamwebhelper.exe", "cmd.exe", "winedbg.exe",
    "regsvr32.exe", "msiexec.exe", "mscorsvw.exe", "iexplore.exe", "control.exe",
    # Proton's controller-navigation helper, and what Steam runs around installs
    "xalia.exe", "iscriptevaluator.exe", "steamerrorreporter.exe",
    "steamerrorreporter64.exe", "crashhandler.exe", "unitycrashhandler64.exe",
    # Windows game launchers, which can sit in the tray with the GPU open after a game
    # (only distinctive names: generic ones like launcher.exe can be a game's own)
    "battle.net.exe", "eadesktop.exe", "eabackgroundservice.exe",
    "ealauncher.exe", "upc.exe", "ubisoftconnect.exe", "uplaywebcore.exe",
    "galaxyclient.exe", "galaxyclient helper.exe", "epicgameslauncher.exe",
    "epicwebhelper.exe", "rockstarservice.exe", "socialclubhelper.exe")}
# Redistributable installers and uninstallers Steam and launchers run in the background.
_WINE_HELPER_PREFIXES = tuple(s.encode() for s in (
    "vc_redist", "vcredist", "dxsetup", "dotnet", "ndp", "physx", "oalinst",
    "directx", "unins", "ue4prereq", "ueprereq", "easyanticheat_setup"))


def _read_cmdline(pid, full=False):
    """Raw /proc/<pid>/cmdline. Reads only the first 4 KiB unless full; os.read avoids
    the cost of a Python file object, which dominates a scan of hundreds of processes."""
    try:
        fd = os.open(f"/proc/{pid}/cmdline", os.O_RDONLY)
    except OSError:
        return b""
    try:
        data = os.read(fd, _CMDLINE_PEEK)
        if full:
            while chunk := os.read(fd, 65536):
                data += chunk
        return data
    except OSError:
        return b""
    finally:
        os.close(fd)


def _read_comm(pid):
    """The kernel's process name, as `ps -e` prints it (cut to 15 characters)."""
    try:
        fd = os.open(f"/proc/{pid}/comm", os.O_RDONLY)
    except OSError:
        return b""
    try:
        return os.read(fd, 64).rstrip(b"\n")
    except OSError:
        return b""
    finally:
        os.close(fd)


def _basename(path):
    """Last component of a Linux or Windows path (Wine shows `Z:\\...\\Game.exe`)."""
    return path.rpartition(b"/")[2].rpartition(b"\\")[2]


def _norm_proc(name):
    """Case-insensitive, `.exe` optional, so "Game", "game.exe" and "Game.EXE" all match."""
    name = name.lower()
    return name[:-4] if name.endswith(b".exe") else name


# ---------------------------------------------------------------------------- game names

_label_cache = {}
_label_pending = set()
LABEL_WAIT = 0.5      # seconds a scan waits for a name before using "Steam AppId N"


def game_label(appid, argv):
    """`Name (AppId N)` for status and logs; looked up once per AppId. The lookup reads
    files in every Steam library folder, which may be a sleeping disk or a network share
    that hangs, so it runs on its own thread: the scan, and stopping Ollama for the game,
    never wait more than LABEL_WAIT for it."""
    if appid in _label_cache:
        return _label_cache[appid]
    if appid not in _label_pending:
        _label_pending.add(appid)

        def look_up():
            name = None
            try:
                name = steam_app_name(appid) or shortcut_name(appid) or command_name(argv)
            except Exception:      # a name is nice to have; never let it break detection
                pass
            _label_cache[appid] = f"{name} (AppId {appid})" if name else f"Steam AppId {appid}"
            _label_pending.discard(appid)

        t = threading.Thread(target=look_up, name="game-name", daemon=True)
        t.start()
        t.join(LABEL_WAIT)
    return _label_cache.get(appid, f"Steam AppId {appid}")


def steam_roots():
    roots = []
    for r in (HOME / ".local/share/Steam", HOME / ".steam/steam",
              HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        try:
            r = r.resolve()
        except OSError:
            continue
        if r.is_dir() and r not in roots:
            roots.append(r)
    return roots


def _read_text(path):
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def steam_app_name(appid):
    """Name from steamapps/appmanifest_<id>.acf in any Steam library folder."""
    for root in steam_roots():
        libraries = [root] + [Path(p) for p in re.findall(
            r'"path"\s+"([^"]+)"', _read_text(root / "steamapps/libraryfolders.vdf"))]
        for lib in libraries:
            m = re.search(r'"name"\s+"([^"]+)"',
                          _read_text(lib / "steamapps" / f"appmanifest_{appid}.acf"))
            if m:
                return m.group(1)
    return None


def parse_binary_vdf(data):
    """Steam's binary KeyValues format (shortcuts.vdf) -> nested dicts."""
    pos = 0

    def cstr():
        nonlocal pos
        end = data.index(b"\0", pos)
        s = data[pos:end].decode("utf-8", "replace")
        pos = end + 1
        return s

    def node():
        nonlocal pos
        out = {}
        while pos < len(data):
            kind = data[pos]
            pos += 1
            if kind == 0x08:
                return out
            key = cstr()
            if kind == 0x00:
                out[key] = node()
            elif kind == 0x01:
                out[key] = cstr()
            elif kind in (0x02, 0x03):           # int32 / float32
                out[key] = int.from_bytes(data[pos:pos + 4], "little")
                pos += 4
            elif kind == 0x07:                   # uint64
                out[key] = int.from_bytes(data[pos:pos + 8], "little")
                pos += 8
            else:
                raise ValueError(f"unknown VDF field type {kind}")
        return out

    return node()


def shortcut_name(appid):
    """Name of a non-Steam game added to the library (userdata/*/config/shortcuts.vdf)."""
    try:
        n = int(appid)
    except ValueError:
        return None
    for root in steam_roots():
        for f in (root / "userdata").glob("*/config/shortcuts.vdf"):
            try:
                tree = parse_binary_vdf(f.read_bytes())
            except (OSError, ValueError, IndexError):
                continue
            for entry in (tree.get("shortcuts") or {}).values():
                if not isinstance(entry, dict):
                    continue
                low = {k.lower(): v for k, v in entry.items()}
                u = low.get("appid")
                # Steam shows a shortcut's id as unsigned, signed, or as a 64-bit game id.
                if isinstance(u, int) and n in (u, u - 2**32, (u << 32) | 0x02000000):
                    return low.get("appname") or None
    return None


def command_name(argv):
    """Last resort: the Windows .exe in the launch command (Proton games)."""
    try:
        rest = argv[argv.index(b"--") + 1:]
    except ValueError:
        return None
    for arg in reversed(rest):
        base = _basename(arg)
        if base[-4:].lower() == b".exe" and not _is_wine_helper(base):
            return base[:-4].decode(errors="replace")
    return None
