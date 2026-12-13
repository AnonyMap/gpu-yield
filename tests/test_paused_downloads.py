"""1.13.7: downloading, listing and deleting models while the AI is paused, through a
private Ollama (PullHelper) that keeps the real one stopped and touches no GPU."""
import json
import os
import stat
import sys
import tempfile
import time
import types
from pathlib import Path

from _util import load, ok, wait

gy = load()
work = Path(tempfile.mkdtemp(prefix="gy-paused-"))
STORE = work / "store.json"         # the models "on disk", shared by every fake Ollama
ENVS = work / "envs.jsonl"          # the environment each `ollama serve` was started with
STORE.write_text(json.dumps({"models": [{"name": "qwen3.5:9b", "size": 6_600_000_000}],
                             "pull_delay": 0.02}))

# A stand-in `ollama` program: `serve` (a tiny server on OLLAMA_HOST) and `pull NAME`.
fake = work / "ollama"
fake.write_text(f"""#!{sys.executable}
import json, os, sys, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
STORE = {str(STORE)!r}
host, port = os.environ["OLLAMA_HOST"].rsplit(":", 1)

def store():
    return json.load(open(STORE))

def save(s):
    json.dump(s, open(STORE + ".tmp", "w")); os.replace(STORE + ".tmp", STORE)

if sys.argv[1] == "serve":
    with open({str(ENVS)!r}, "a") as f:
        f.write(json.dumps({{k: v for k, v in os.environ.items() if k.startswith(("OLLAMA_", "HTTPS_PROXY"))}}) + "\\n")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a): pass
        def reply(self, obj, code=200):
            d = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(d))); self.end_headers()
            self.wfile.write(d)
        def body(self):
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{{}}")
        def do_GET(self):
            if self.path == "/api/version": return self.reply({{"version": "fake"}})
            if self.path == "/api/tags": return self.reply({{"models": store()["models"]}})
            self.reply({{"error": "nope"}}, 404)
        def do_DELETE(self):
            name = self.body()["model"]; s = store()
            s["models"] = [m for m in s["models"] if m["name"] != name]; save(s); self.reply({{}})
        def do_POST(self):
            req = self.body()
            if self.path != "/api/pull": return self.reply({{"error": "nope"}}, 404)
            self.send_response(200); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
            def chunk(o):
                d = (json.dumps(o) + "\\n").encode(); self.wfile.write(b"%x\\r\\n%s\\r\\n" % (len(d), d)); self.wfile.flush()
            try:
                for done in range(0, 101, 10):
                    time.sleep(store()["pull_delay"])
                    chunk({{"status": "pulling", "digest": "sha256:x", "total": 1000, "completed": done * 10}})
                chunk({{"status": "success"}}); self.wfile.write(b"0\\r\\n\\r\\n")
                s = store(); s["models"].append({{"name": req["model"], "size": 1000}}); save(s)
            except (BrokenPipeError, ConnectionResetError):
                pass
    ThreadingHTTPServer((host, int(port)), H).serve_forever()
elif sys.argv[1] == "pull":
    req = urllib.request.Request(f"http://{{host}}:{{port}}/api/pull", data=json.dumps({{"model": sys.argv[2]}}).encode())
    with urllib.request.urlopen(req) as r:
        for line in r: pass
""")
fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
gy.OLLAMA_BIN = fake


def models():
    return [m["name"] for m in json.loads(STORE.read_text())["models"]]


def serve_starts():
    return [json.loads(x) for x in ENVS.read_text().splitlines()] if ENVS.exists() else []


class Down(gy.Ollama):        # the real Ollama is stopped while paused
    def active(self): return False
    def start(self): return True
    def stop(self): return True
    def ready(self): return False


gy.ensure_ollama_unit = lambda cfg: False
gy.CONFIG_DIR.mkdir(parents=True)
gy.CONFIG_FILE.write_text(gy.CONFIG_TEMPLATE)
gy.set_config_values({"model": "qwen3.5:9b", "port": 1, "status_port": 0})
gy.set_env_value("HTTPS_PROXY", "http://proxy.lan:3128")
w = gy.Watcher(gy.load_config())
w.ollama = Down(w.cfg)
w.state, w.games = "paused", []
gy.STATE_DIR.mkdir(parents=True, exist_ok=True)
gy.PAUSE_FILE.touch()

# --- listing: an unchecked GET never starts the helper; the password-checked one does
listing = w.api_models()
assert not w.helper.alive() and not listing["available"], "a GET mustn't start a process"
code, listing = w._api_models({})
assert code == 200 and listing["available"] and w.helper.alive(), listing
assert "qwen3.5:9b" in [m["name"] for m in listing["models"]]
w.helper.stop()
gy.PAUSE_FILE.unlink()                   # Resume pressed; the loop hasn't seen it yet
code, listing = w._api_models({})
assert not w.helper.alive(), "no helper beside the real Ollama starting up"
gy.PAUSE_FILE.touch()
ok("while paused, only a password-checked request starts the helper to list models "
   "(and not in the moment after Resume)")

# --- the main loop can't kill a helper that's starting, nor wait for it
w.helper_used = 0.0                                  # long idle, as after 10 minutes
real_start = gy.PullHelper.start
def slow_start(self):
    time.sleep(1.0)
    return real_start(self)
gy.PullHelper.start = slow_start
import threading
t = threading.Thread(target=w.models_client)
t.start()
time.sleep(0.2)
t0 = time.monotonic()
w.tend_helper(time.monotonic())                      # lands during the start
assert time.monotonic() - t0 < 0.1, "the loop waited for the start"
t.join()
w.tend_helper(time.monotonic())
assert w.helper.alive(), "a just-started helper isn't idle"
gy.PullHelper.start = real_start
ok("a helper that's starting is neither waited for nor stopped as idle by the main loop")

# --- download while paused, then use it
code, body = w._api_pull({"name": "qwen3.5:4b", "use": True})
assert code == 202 and "paused" in body["message"], body
wait(lambda: w.downloads["qwen3.5:4b"]["state"] == "done", msg="download while paused")
assert "qwen3.5:4b" in models()
env = serve_starts()[-1]
assert env["OLLAMA_HOST"].startswith("127.0.0.1:") and env["OLLAMA_LLM_LIBRARY"] == "cpu", env
assert env["OLLAMA_MODELS"] == str(gy.models_dir(w.cfg)) and env["OLLAMA_NOPRUNE"] == "1", env
assert "OLLAMA_VULKAN" not in env and env.get("HTTPS_PROXY") == "http://proxy.lan:3128", env
assert not w.ollama.active(), "the real Ollama stayed stopped"
w.process_actions()
assert w.cfg["model"] == "qwen3.5:4b" and w.state == "paused", (w.cfg["model"], w.state)
ok("while paused, a download runs in a private Ollama (this PC only, no GPU, same model "
   "folder) and the model is chosen, to load on resume")

# --- list and delete while paused, through the same helper
listing = w.api_models()
assert listing["available"] and {"qwen3.5:9b", "qwen3.5:4b"} <= {m["name"] for m in listing["models"]}
starts = len(serve_starts())
code, body = w._api_delete({"name": "qwen3.5:9b"})
assert code == 200 and "qwen3.5:9b" not in models(), body
assert len(serve_starts()) == starts, "the running helper is reused"
w.helper_used = 0.0
w._api_models({})
assert time.monotonic() - w.helper_used < 5, "using a running helper counts as use"
code, body = w._api_delete({"name": "qwen3.5:4b"})
assert code == 409 and "in use" in body["error"], body
ok("while paused, the model list and delete work too, reusing the same helper")

# --- it goes away: idle for 10 minutes, back on, or a game
now = time.monotonic()
w.tend_helper(now)
assert w.helper.alive(), "kept while paused and recently used"
w.tend_helper(now + 601)
assert not w.helper.alive(), "stopped after 10 idle minutes"
w.tend_helper(time.monotonic())                 # reaps it
w.models_client()
w.state = "ai"
w.tend_helper(time.monotonic())
assert not w.helper.alive(), "stopped when the AI is back on and nothing is downloading"
w.state = "paused"
ok("the helper stops when idle for 10 minutes, or once the AI is back on")

data = json.loads(STORE.read_text()); data["pull_delay"] = 0.3; STORE.write_text(json.dumps(data))
code, body = w._api_pull({"name": "big:70b"})
assert code == 202, body
wait(lambda: w.downloads["big:70b"]["completed"] > 0, msg="download under way")
w.state = "ai"                                  # resumed mid-download: it keeps going
w.tend_helper(time.monotonic())
assert w.helper.alive()
w.state = "paused"
w.games = ["Cyberpunk 2077"]                    # a game: downloads stop at once
w.tend_helper(time.monotonic())
assert not w.helper.alive()
wait(lambda: w.downloads["big:70b"]["state"] == "failed", msg="download stopped for the game")
assert "a game started" in w.downloads["big:70b"]["error"], w.downloads["big:70b"]
code, body = w._api_pull({"name": "big:70b"})
assert code == 409 and "game" in body["error"], body
w.games = []
data["pull_delay"] = 0.02; STORE.write_text(json.dumps(data))
ok("a resume doesn't cut a download off; a game stops it at once, and none start during one")

# --- refused where it can't work
w.cfg = dict(w.cfg, ollama_unit="ollama.service")
code, body = w._api_pull({"name": "x:1b"})
assert code == 409 and "ollama.service" in body["error"], body
w.cfg = dict(w.cfg, ollama_unit=gy.MANAGED_OLLAMA_UNIT)
w.state = "cooldown"
assert w._api_pull({"name": "x:1b"})[0] == 409
w.state = "paused"
ok("refused, with a reason, for an Ollama gpu-yield doesn't manage and during a cooldown")

# --- `gpu-yield model NAME` while paused
calls = []
gy.user_systemctl = lambda *a: calls.append(a) or types.SimpleNamespace(returncode=0, stdout="", stderr="")
gy.read_status = lambda: {"state": "paused", "games": []}
gy.os.geteuid = lambda: 1000
gy.cmd_model(types.SimpleNamespace(name="tiny:1b"))
assert "tiny:1b" in models() and gy.load_config()["model"] == "tiny:1b"
assert ("restart", gy.WATCHER_UNIT) in calls
assert serve_starts()[-1]["OLLAMA_LLM_LIBRARY"] == "cpu"
ok("`gpu-yield model NAME` while paused downloads it the same way and chooses it for resume")

# a game starting mid-download stops the command's download too
data = json.loads(STORE.read_text()); data["pull_delay"] = 0.5; STORE.write_text(json.dumps(data))
statuses = iter([{"state": "paused", "games": []}] * 3)
gy.read_status = lambda: next(statuses, {"state": "paused", "games": ["Some Game"]})
try:
    gy.cmd_model(types.SimpleNamespace(name="slow:7b"))
    raise AssertionError("should stop for the game")
except SystemExit:
    pass
assert "slow:7b" not in models() and gy.load_config()["model"] == "tiny:1b"
data["pull_delay"] = 0.02; STORE.write_text(json.dumps(data))
ok("`gpu-yield model` stops its download when a game starts, and doesn't choose the model")

gy.read_status = lambda: {"state": "paused", "games": ["Some Game"]}
try:
    gy.cmd_model(types.SimpleNamespace(name="other:1b"))
    raise AssertionError("should refuse during a game")
except SystemExit:
    pass
ok("...but not while a game is running")
# --- a pause gpu-yield made itself keeps its reason across a watcher restart
gy.STATE_DIR.mkdir(parents=True, exist_ok=True)
gy.PAUSE_FILE.write_text("The AI on pc is paused: an app keeps loading big:70b.")
gy.user_systemctl = lambda *a: types.SimpleNamespace(returncode=0, stdout="", stderr="")
w2 = gy.Watcher(gy.load_config())
w2.ollama = Down(w2.cfg)
w2.stop_evt.set()
w2.run()
assert w2.block_reason.startswith("The AI on pc is paused: an app keeps loading"), w2.block_reason
ok("gpu-yield's own pause keeps its reason across a watcher restart")
# --- a models folder given with ~ or relative: one place for everyone
for given in ("~/ai-models", "ai-models"):
    cfg = dict(gy.load_config(), ollama_env={"OLLAMA_MODELS": given})
    want = gy.HOME / "ai-models"
    assert gy.models_dir(cfg) == want, gy.models_dir(cfg)
    assert f'OLLAMA_MODELS={want}"' in gy.ollama_unit_text(cfg), "the service gets the same path"
    assert gy.PullHelper(cfg).env(1)["OLLAMA_MODELS"] == str(want)
ok("a models folder with ~ or a relative path is the same folder for the service and helper")
# ...but models already kept in the literal "~" folder (before 1.13.8) aren't lost
cfg = dict(gy.load_config(), ollama_env={"OLLAMA_MODELS": "~/old-models"})
legacy = gy.HOME / "~/old-models"
(legacy / "manifests").mkdir(parents=True)
assert gy.models_dir(cfg) == legacy and f'OLLAMA_MODELS={legacy}"' in gy.ollama_unit_text(cfg)
(gy.HOME / "old-models/manifests").mkdir(parents=True)          # moved over: the real one wins
assert gy.models_dir(cfg) == gy.HOME / "old-models"
ok("models in the old literal ~ folder keep being used until they're moved")

# --- restarts of the AI don't wait for a private download; watcher restarts do
w.downloads = {"x:1b": {"name": "x:1b", "state": "running", "helper": True}}
assert not w.transfers_running()
st = {"downloads": [{"name": "x:1b", "state": "running", "helper": True}]}
assert gy.busy_reason(st) and not gy.busy_reason(st, ai_only=True)
w.downloads = {}
ok("a download in the private Ollama doesn't hold up restarting the AI, but does a watcher restart")

# --- a plain look never waits for a start under way
w.helper.stop()
w.helper_lock.acquire()
t0 = time.monotonic()
assert w.models_client(start=False) is None and time.monotonic() - t0 < 0.1
w.helper_lock.release()
ok("listing models doesn't wait while the private Ollama is starting")

# --- status says who paused it, and shows downloads
import io, contextlib
out = io.StringIO()
with contextlib.redirect_stdout(out):
    gy.print_status({"state": "paused", "since": time.time(), "notice": "too big", "model": "m",
                     "downloads": [{"name": "y:7b", "state": "running", "total": 2_000_000_000,
                                    "completed": 500_000_000, "helper": True}]})
text = out.getvalue()
assert "paused by gpu-yield" in text and "Download: y:7b 25% of" in text and "(while paused)" in text, text
ok("status says when gpu-yield paused the AI itself, and shows running downloads")
print("paused download tests passed")
