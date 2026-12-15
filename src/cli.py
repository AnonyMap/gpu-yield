def main():
    if sys.argv[1:2] == ["_post-update"]:   # internal step run by the new version after an update
        return cmd_post_update(None)
    p = argparse.ArgumentParser(prog=APP, description="Run Ollama while the GPU is idle; "
                                "stop it whenever a Steam game runs.")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="install Ollama, this tool and its services")
    s.add_argument("--model", help="model to keep loaded (asks if not given)")
    s.add_argument("--context", type=int, help="context length in tokens (default 65536)")
    s.add_argument("--backend", choices=list(CHOICES["backend"]), help="GPU backend (default auto)")
    s.add_argument("--reinstall", action="store_true", help="re-download Ollama (updates it)")
    s.add_argument("--skip-pull", action="store_true", help="don't download the model")
    s.add_argument("--no-firewall", action="store_true", help="don't touch the firewall")
    s.add_argument("-y", "--yes", action="store_true", help="accept all prompts")
    s.set_defaults(func=cmd_setup)
    for name, fn, text in (("run", cmd_run, "run the watcher (systemd does this)"),
                           ("restart", cmd_restart, "unload the model, free GPU memory, load it again"),
                           ("pause", cmd_pause, "keep the AI off until resume"),
                           ("resume", cmd_resume, "undo pause"),
                           ("doctor", cmd_doctor, "check the setup")):
        sub.add_parser(name, help=text).set_defaults(func=fn)
    sub.add_parser("explain", help="explain game detection and the current state").set_defaults(func=cmd_explain)
    cal = sub.add_parser("calibrate", help="benchmark verified contexts up to the current load")
    cal.add_argument("--apply", action="store_true", help="use the recommended context now")
    cal.set_defaults(func=cmd_calibrate)
    dash = sub.add_parser("dashboard", help="compare remote PCs in the terminal")
    dash.add_argument("hosts", nargs="*", help="status hosts or URLs (default: remembered hosts)")
    dash.add_argument("--watch", action="store_true", help="refresh every five seconds")
    dash.add_argument("--wake", metavar="HOST", help="send a wake request before refreshing")
    dash.set_defaults(func=cmd_dashboard)
    st = sub.add_parser("status", help="show the current state (here, or --host another PC)")
    st.add_argument("--host", help="ask another PC running gpu-yield (HOST or HOST:PORT)")
    st.set_defaults(func=cmd_status)
    wk = sub.add_parser("wake", help="wake a sleeping PC over the network (Wake-on-LAN)")
    wk.add_argument("target", nargs="?", help="hostname you've used with status --host, or a MAC")
    wk.add_argument("--no-wait", action="store_true", help="don't wait for it to come up")
    wk.set_defaults(func=cmd_wake)
    sub.add_parser("wol", help="show or turn on Wake-on-LAN for this PC").set_defaults(func=cmd_wol)
    sp = sub.add_parser("speed", help="measure how fast the loaded model reads and writes")
    sp.add_argument("--force", action="store_true", help="run even if the AI is in use")
    sp.set_defaults(func=cmd_speed)
    sub.add_parser("firewall", help="open the AI and status ports to the local network") \
        .set_defaults(func=cmd_firewall)
    up = sub.add_parser("update", help="update gpu-yield from GitHub (and optionally Ollama)")
    up.add_argument("--file", metavar="PATH", help="install from a local file instead of GitHub")
    up.add_argument("--check", action="store_true", help="only report what's available")
    up.add_argument("--ollama", action="store_true", help="also update Ollama")
    up.add_argument("--force", action="store_true", help="reinstall even if up to date")
    up.add_argument("--if-idle", action="store_true", help=argparse.SUPPRESS)  # auto-update
    up.set_defaults(func=cmd_update)
    m = sub.add_parser("model", help="choose or change the model (downloads it)")
    m.add_argument("name", nargs="?", help="Ollama model name; omit to pick from a list")
    m.set_defaults(func=cmd_model)
    c = sub.add_parser("config", help="show settings, or change one: config KEY VALUE")
    c.add_argument("key", nargs="?", help="setting name, or env.NAME for an Ollama variable")
    c.add_argument("value", nargs="?", help="new value (lists: comma-separated)")
    c.set_defaults(func=cmd_config)
    sub.add_parser("rollback", help="go back to the version before the last update") \
        .set_defaults(func=cmd_rollback)
    u = sub.add_parser("uninstall", help="remove the services")
    u.add_argument("--purge", action="store_true", help="also remove Ollama, config and state")
    u.set_defaults(func=cmd_uninstall)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
