"""Offline regression tests of the standalone build. No sockets or running services."""
import hashlib
import io
import json
import subprocess
import threading
from types import SimpleNamespace as Args
from unittest.mock import patch

from _util import load, ok, wait

gy = load()
cfg = dict(gy.DEFAULTS, model="m", alias="", context_length=8192)
row = dict(name="m:latest", size=100, size_vram=100, context_length=8192)
assert gy.verified_fit([row], "m", 8192)
assert not gy.verified_fit([dict(row, digest="previous")], "m", 8192, "wanted")
for change in (dict(name="other"), dict(context_length=4096), dict(size_vram=60)):
    assert not gy.verified_fit([dict(row, **change)], "m", 8192)
# An Ollama that doesn't report the context still records a fit; calibration needs it.
assert gy.verified_fit([dict(row, context_length=None)], "m", 8192)
assert not gy.verified_fit([dict(row, context_length=None)], "m", 8192, strict=True)
w = gy.Watcher(cfg)
w.state, w.warm_status, w.mac = "ai", "ready", "fake"
w.warming = True
assert not w.snapshot(memory=False)["ai_available"]
w.warming = False
w.ollama.wait_ready = lambda *a: True
w.ollama.request = lambda *a, **kw: {}
w.ollama.warm = lambda name: None
w.ollama.loaded = lambda: [dict(row, name="other")]
w._warm_inner(0)
assert not gy.last_fit() and w.warm_status.startswith("failed")
waiting = threading.Event()
release = threading.Event()
calls = []


def tags(*a, **k):
    waiting.set()
    assert release.wait(3)
    return {}


w.ollama.request = tags
w.ollama.warm = calls.append
w.start_warm()
assert waiting.wait(3)
w.start_warm()
release.set()
wait(lambda: not w.warming)
assert calls == ["m"]
ok("only the newest warmup loads and mismatches never replace last fit")

profiles = dict(cfg, models={"library/m:latest": {"context_length": 4096}})
assert gy.with_profile(profiles, {"model": "m"})["context_length"] == 4096
assert gy.with_profile(profiles, {"model": "m", "context_length": 8192})["context_length"] == 8192
assert gy.config_problem(dict(cfg, models={"m": {"context_length": True}}))
idle = gy.Watcher(dict(cfg, idle_unload_minutes=20))
idle.state, idle.warm_status = "ai", "ready (m)"
idle.check_loaded([])
idle.check_loaded([])
assert idle.warm_status.startswith("idle") and not idle.warming
idle.check_loaded([row])
assert idle.warm_status.startswith("ready") and gy.keep_alive(idle.cfg) == "20m"
ok("normalized context profiles, explicit overrides and on-demand loading")

w = gy.Watcher(dict(cfg, resume_downloads=True))
w.state = "ai"
w.models_client = lambda: w.ollama
w.deleting.add("library/x:latest")
assert w._api_pull({"name": "x"})[0] == 409
w.deleting.clear()
with patch.object(gy.threading.Thread, "start", lambda self: None):
    assert w._api_pull({"name": "x"})[0] == 202
    assert w._api_pull({"name": "x:latest"})[0] == 409
    assert w._api_delete({"name": "x:latest"})[0] == 409
w.games = ["game"]
with patch.object(gy.urllib.request, "urlopen", side_effect=ConnectionError()):
    w._pull("x", w.ollama)
assert w.download_list()[0]["state"] == "queued"
reborn = gy.Watcher(w.cfg)
reborn.restore_downloads()
assert reborn.pending == {"x": False}
reborn.state = "gaming"
started = []
reborn._api_pull = started.append
reborn.resume_pending(100)
assert not started
reborn.state = "ai"
reborn.resume_pending(101)
wait(lambda: started)
assert started[0]["name"] == "x"
assert reborn._api_cancel({"name": "x"})[0] == 200
reborn.restore_downloads()
assert not reborn.pending
ok("download exclusion, game interruption, restart recovery and cancellation")

with patch.object(gy, "fetch_remote_status", side_effect=ConnectionRefusedError()):
    try:
        gy.cmd_wake(Args(target="test", no_wait=False))
        raise AssertionError("reported readiness on refusal")
    except SystemExit as e:
        assert e.code == 3
    gy.cmd_wake(Args(target="test", no_wait=True))
with patch.object(gy, "fetch_remote_status", return_value={"state": "gaming"}) as fetch:
    assert gy.dashboard_row("https://pc")[1] == "gaming"
    assert fetch.call_args.kwargs["tls"]
ok("wake readiness and HTTPS dashboard")

with patch.object(gy, "load_config", return_value=dict(cfg, ollama_unit="other")), \
        patch.object(gy, "game_running", return_value=False), patch.object(gy.os, "geteuid", return_value=1000), \
        patch.object(gy, "fetch_latest", return_value=("repo", b'VERSION = "99.0"')), \
        patch.object(gy, "print_whats_new"), patch.object(gy, "watcher_busy", return_value=True), \
        patch.object(gy, "install_script") as install:
    gy.cmd_update(Args(file=None, check=False, force=False, if_idle=True, ollama=False))
    install.assert_not_called()
ok("automatic update rechecks activity before installing")

local = dict(cfg, network_profile="local")
assert "OLLAMA_HOST=127.0.0.1" in gy.ollama_unit_text(local)
assert gy.Watcher(local).standin.local_only
assert gy.config_problem(dict(cfg, network_profile="restricted"))
restricted = dict(cfg, network_profile="restricted", tls_cert="cert", tls_key="key",
                  clients={"pi": hashlib.sha256(b"example").hexdigest()})
assert gy.config_problem(restricted) is None
assert gy.identify_client(restricted, "Bearer example") == "pi"
assert gy.identify_client(restricted, "") is None
q = gy.ClientQueue()
assert q.enter("pi", lambda: True)
t = threading.Thread(target=lambda: q.enter("other", lambda: True, 2))
t.start()
wait(lambda: len(q.snapshot()) == 2)
assert q.snapshot()[1]["state"] == "waiting"
q.leave()
t.join(3)
assert q.snapshot()[0]["name"] == "other"
q.leave()
ok("profiles, client identity and FIFO scheduling")

w = gy.Watcher(restricted)
w.state = "ai"
response = io.BytesIO(b'{"done":true}')
response.status = 200
response.getheader = lambda k: None
read_done = []


def gateway_handler(body):
    h = object.__new__(gy.InferenceHandler)
    h.server = Args(watcher=w, request_read=read_done.append)
    h.request = object()
    h.headers = {"Authorization": "Bearer example", "Content-Length": str(len(body))}
    h.rfile, h.wfile = io.BytesIO(body), io.BytesIO()
    h.command, h.path = "POST", "/api/chat"
    h.codes = []
    h.send_response = h.codes.append
    h.send_header = lambda *a: None
    h.end_headers = lambda: None
    return h


handler = gateway_handler(json.dumps({"model": "m", "keep_alive": -1,
                                      "options": {"num_ctx": 10**6}}).encode())
with patch.object(gy.http.client, "HTTPConnection") as http:
    http.return_value.getresponse.return_value = response
    handler.do_POST()
    assert handler.wfile.getvalue() == b'{"done":true}'
    assert not w.clients.snapshot()
    sent = http.return_value.request.call_args.args
    assert "Authorization" not in sent[-1]
    assert json.loads(sent[2]) == {"model": "m", "options": {"num_ctx": 8192}}
    assert read_done == [handler.request]   # the read deadline ends once the request is in
ok("inference response streams through the gateway and releases its slot")

for body, code in ((b'{"model":"big:70b"}', 403), (b'not json', 400), (b'[]', 400)):
    handler = gateway_handler(body)
    with patch.object(gy.http.client, "HTTPConnection") as http:
        handler.do_POST()
        http.assert_not_called()
    assert handler.codes == [code], (body, handler.codes)
assert gy.InferenceServer.DEADLINE <= 60
ok("gateway serves only the selected model, at its context, with a short read deadline")

gy.STATE_DIR.mkdir(parents=True, exist_ok=True)
key, pub = gy.STATE_DIR / "test.key", gy.STATE_DIR / "test.pub"
subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-out", key],
               check=True, capture_output=True)
subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", pub], check=True)
data = b"test release"
sig = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", key], input=data)
signed = dict(cfg, update_public_key=str(pub))
gy.verify_release(signed, data, sig)
try:
    gy.verify_release(signed, data + b"x", sig)
    raise AssertionError("accepted modified release")
except SystemExit:
    pass
cert = gy.STATE_DIR / "test.crt"
subprocess.run(["openssl", "req", "-new", "-x509", "-key", key, "-out", cert,
                "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
               check=True, capture_output=True)
tls = gy.tls_context(dict(restricted, tls_key=str(key), tls_cert=str(cert)))
client = gy.ssl.create_default_context(cafile=str(cert))
a, b, c, d = (gy.ssl.MemoryBIO() for _ in range(4))
server_side = tls.wrap_bio(a, b, server_side=True)
client_side = client.wrap_bio(c, d, server_hostname="localhost")
for _ in range(10):
    for side, output, incoming in ((client_side, d, a), (server_side, b, c)):
        try:
            side.do_handshake()
        except gy.ssl.SSLWantReadError:
            pass
        if output.pending:
            incoming.write(output.read())
    if client_side.version() and server_side.version():
        break
assert client_side.version() and client_side.version() == server_side.version()
client_side.write(b"status")
a.write(d.read())
assert server_side.read() == b"status"
key.unlink()
ok("TLS handshake and certificate validation over memory streams")
ok("OpenSSL release verification with a throwaway key")

st = dict(state="ai", model="m", loaded_name="m", ai_available=True, context_length=8192)
loads = [8192]


def speed(server, name, ctx, label):
    loads.append(ctx)
    return dict(context_length=ctx, write_tps=10 if ctx == 4096 else 8, read_tps=15)


with patch.object(gy, "local_connections", return_value=set()), patch.object(gy, "load_config", return_value=cfg), patch.object(gy, "read_status", return_value=st), \
        patch.object(gy, "game_running", return_value=False), patch.object(gy, "client_connections", return_value=0), \
        patch.object(gy.Ollama, "loaded", lambda self: [dict(row, context_length=loads[-1])]), \
        patch.object(gy, "speed_test", speed), patch.object(gy, "cmd_config") as apply:
    gy.cmd_calibrate(Args(apply=True))
    assert loads == [8192, 4096, 8192] and apply.call_args.args[0].value == "4096"
    assert json.loads(next((gy.STATE_DIR / "calibration").glob("*.json")).read_text())["recommended"] == 4096
ok("calibration stays within the verified ceiling and applies only on request")

private = gy.private_snapshot(dict(state="ai", ai_available=True, mac="mac", clients=["pi"], games=["game"],
                                   host="machine", model="m", events=["event"], peers=["peer"]))
assert private["ai_available"] and private["private"] and private["redacted"]
assert not set(private).intersection({"mac", "games", "host", "model", "clients", "events", "peers"})
w = gy.Watcher(dict(cfg, dashboard_hosts=["game.local"], control_password="local-password"))
with patch.object(gy, "load_hosts", return_value={"game.local": {"mac": "00:01:02:03:04:05"}}), \
        patch.object(gy, "send_magic_packet") as send:
    assert w.api("wake", {"target": "game.local"}, "")[0] == 403
    send.assert_not_called()
    assert w.api("wake", {"target": "game.local"}, "local-password")[0] == 202
    send.assert_called_once_with("00:01:02:03:04:05", None)
    assert "Control wake" in w.events[0]["text"]
assert gy.config_problem(dict(cfg, dashboard_hosts=["https://game.local:11435", "pc"])) is None
assert gy.config_problem(dict(cfg, dashboard_hosts=["bad host"]))
ok("private display, dashboard configuration, admin wake and control history")
