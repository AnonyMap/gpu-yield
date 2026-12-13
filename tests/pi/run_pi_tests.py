#!/usr/bin/env python3
"""End-to-end tests of the pi extension (extras/pi/gpu-yield.ts) with the real pi.

A fake gpu-yield PC (status page + Ollama, in this process) plays each situation, and
pi runs against it in print and RPC mode. Needs pi installed:

    npm install --prefix /tmp/pi @earendil-works/pi-coding-agent
    PI_BIN=/tmp/pi/node_modules/.bin/pi python3 tests/pi/run_pi_tests.py

Without PI_BIN (or `pi` on PATH) it says so and exits 0, so the main suite doesn't need Node.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "extras" / "pi" / "gpu-yield.ts"
PI = os.environ.get("PI_BIN") or shutil.which("pi")


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass  # pi hanging up mid-stream isn't a failure


class FakePC:
    """gpu-yield's status page and Ollama's API, as pi and the extension see them."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}
        self.log = []
        fake = self

        class Base(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, obj, headers=()):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    return json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    return {}

        class Status(Base):
            def do_GET(self):
                with fake.lock:
                    s = dict(fake.state)
                    fake.log.append({"port": "status", "path": self.path, "host": self.headers.get("Host")})
                avail = s["state"] == "ai"
                alias = s.get("alias", "gpu-yield")
                snap = {"state": s["state"], "ai_available": avail,
                        "retry_after": 0 if avail else (600 if s["state"] == "paused" else 3),
                        # like gpu-yield: the fixed name and the name apps use are only
                        # reported once the model is ready
                        "model": s.get("model", ""), "alias": alias if avail else "",
                        "loaded_name": (alias or s.get("model")) if avail else None,
                        "context_length": s.get("context_length", 65536), "mac": "aa:bb:cc:dd:ee:ff",
                        "games": ["Test Game"] if s["state"] == "gaming" else [],
                        "model_status": "loaded" if avail else "", "version": "test", "port": 0}
                if s.get("redact") and not self.headers.get("Host", "").startswith("127."):
                    # what gpu-yield shows under a name that isn't the PC's own
                    snap = {k: snap[k] for k in ("state", "ai_available", "retry_after", "version", "port")}
                    snap["redacted"] = True
                self.reply(200, snap)

            def do_POST(self):
                b = self.body()
                with fake.lock:
                    fake.log.append({"port": "status", "path": self.path, "body": b,
                                     "password": self.headers.get("X-GPU-Yield-Password")})
                    if self.path == "/api/pause":
                        fake.state["state"] = "paused" if b.get("paused") else "ai"
                        return self.reply(200, {"message": "Resumed."})
                self.reply(404, {"error": "unknown action"})

        class Ollama(Base):
            def do_GET(self):
                with fake.lock:
                    s = dict(fake.state)
                if s["state"] != "ai":   # gpu-yield's stand-in, outside /v1
                    paused = s["state"] == "paused"
                    msg = "The AI on testpc is paused." if paused else "The AI on testpc is off: a game is running."
                    return self.reply(503, {"error": msg}, [("Retry-After", "600" if paused else "3")])
                self.reply(200, {"version": "0.0.0"})

            def do_POST(self):
                b = self.body()
                with fake.lock:
                    fake.log.append({"port": "ollama", "path": self.path, "body": b})
                    if self.path.endswith("/chat/completions") and fake.state.get("game_on_chat"):
                        fake.state.update(state="gaming", game_on_chat=False)  # a game starts mid-run
                    s = dict(fake.state)
                if self.path == "/api/show":
                    if s["state"] != "ai":
                        return self.reply(503, {"error": "busy"})
                    return self.reply(200, {"capabilities": s.get("caps", ["completion", "tools"])})
                if s["state"] != "ai":   # gpu-yield's stand-in
                    return self.reply(503, {"error": {"message": "The AI on testpc is off: a game is running.",
                                                      "type": "server_error", "code": "gpu_busy"}},
                                      [("Retry-After", "120")])
                if b.get("reasoning_effort") and "thinking" not in s.get("caps", []):
                    return self.reply(400, {"error": {"message": f'"{b.get("model")}" does not support thinking'}})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(delta, finish=None, usage=None):
                    d = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": b.get("model"),
                         "choices": [] if usage else [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    if usage:
                        d["usage"] = usage
                    self.wfile.write(b"data: " + json.dumps(d).encode() + b"\n\n")
                    self.wfile.flush()

                send({"role": "assistant", "content": ""})
                if b.get("reasoning_effort"):
                    send({"reasoning": "thinking"})
                send({"content": "Hello from gpu-yield"})
                send({}, "stop")
                send(None, usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.status = QuietServer(("127.0.0.1", 0), Status)
        self.ollama = QuietServer(("127.0.0.1", 0), Ollama)
        for srv in (self.status, self.ollama):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    def set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def reset(self, **kw):
        with self.lock:
            self.state = {"state": "ai", "model": "qwen3:14b", "alias": "gpu-yield",
                          "context_length": 32768, "caps": ["completion", "tools"], **kw}
            self.log = []

    def later(self, seconds, **kw):
        t = threading.Timer(seconds, self.set, kwargs=kw)
        t.daemon = True
        t.start()

    def chats(self):
        with self.lock:
            return [e["body"] for e in self.log if e["port"] == "ollama" and e["path"].endswith("/chat/completions")]

    def entries(self, port, path):
        with self.lock:
            return [e for e in self.log if e["port"] == port and e["path"] == path]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Agent:
    """A pi config dir with the extension set up for the fake PC."""

    def __init__(self, fake, host="127.0.0.1", ollama_port=None, status_port=None, more_hosts=(), **extra):
        self.dir = Path(tempfile.mkdtemp(prefix="pi-gpu-yield-"))
        cfg = {"hosts": [{"name": "testpc", "host": host,
                          "port": ollama_port or fake.ollama.server_address[1],
                          "statusPort": status_port or fake.status.server_address[1],
                          "password": "secret"}, *more_hosts], "waitMinutes": 1, **extra}
        (self.dir / "gpu-yield.json").write_text(json.dumps(cfg))

    def env(self):
        return dict(os.environ, PI_OFFLINE="1", PI_CODING_AGENT_DIR=str(self.dir))

    def cache(self):
        try:
            return json.loads((self.dir / "gpu-yield-cache.json").read_text())["testpc"]
        except (OSError, ValueError, KeyError):
            return {}

    def print_run(self, prompt="say hi", timeout=60, model="gpu-yield-testpc/gpu-yield", args=()):
        t = time.monotonic()
        r = subprocess.run([PI, "-e", str(EXT), "--print", "--model", model, *args, prompt],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, env=self.env(), timeout=timeout)
        return r, time.monotonic() - t

    def rpc_run(self, prompt, until, seconds, answer_select=None, actions=()):
        """Drive pi --mode rpc until `until(events)` is true or time runs out. `actions` are
        (condition(events), command) pairs: each command is sent once its condition holds."""
        pending = list(actions)
        p = subprocess.Popen([PI, "-e", str(EXT), "--mode", "rpc", "--model", "gpu-yield-testpc/gpu-yield"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, env=self.env())
        events, done = [], threading.Event()

        def send(obj):
            p.stdin.write(json.dumps(obj) + "\n")
            p.stdin.flush()

        def read():
            for line in p.stdout:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                events.append(e)
                if e.get("type") == "extension_ui_request" and e.get("method") == "select" and answer_select:
                    send({"type": "extension_ui_response", "id": e["id"], "value": answer_select})
                for act in list(pending):
                    if act[0](events):
                        pending.remove(act)
                        send(act[1])
                if until(events):
                    done.set()

        threading.Thread(target=read, daemon=True).start()
        send({"id": "1", "type": "prompt", "message": prompt})
        done.wait(seconds)
        time.sleep(0.5)
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
        return events


def assistant_texts(events):
    out = []
    for e in events:
        m = e.get("message") or {}
        if e.get("type") == "message_end" and m.get("role") == "assistant":
            out.append("".join(c.get("text", "") for c in m.get("content", []) if c.get("type") == "text"))
    return out


def notices(events):
    return [e.get("message", "") for e in events
            if e.get("type") == "extension_ui_request" and e.get("method") == "notify"]


# ------------------------------------------------------------------------------ tests

def test_request_shape(fake):
    """Ollama's output limit, no reasoning setting for a model that can't think, model details
    from gpu-yield's status page."""
    fake.reset()
    a = Agent(fake)
    r, _ = a.print_run()
    assert r.returncode == 0 and "Hello from gpu-yield" in r.stdout, r.stderr
    body = fake.chats()[-1]
    assert body["model"] == "gpu-yield", body
    assert "max_tokens" in body and "max_completion_tokens" not in body, body
    assert "reasoning_effort" not in body, body
    c = a.cache()
    assert c["context"] == 32768 and c["model"] == "qwen3:14b" and c["mac"] == "aa:bb:cc:dd:ee:ff", c
    assert body["max_tokens"] == 8192, body["max_tokens"]   # min(8192, context / 4)


def test_thinking_model(fake):
    """After a switch to a model that thinks, the reasoning level is sent; the output limit
    follows the context."""
    fake.reset(model="qwq:32b", context_length=16384, caps=["completion", "tools", "thinking"])
    a = Agent(fake)
    a.print_run()                      # learns the model
    r, _ = a.print_run()
    assert r.returncode == 0, r.stderr
    body = fake.chats()[-1]
    assert body.get("reasoning_effort"), body
    assert body["max_tokens"] == 4096, body["max_tokens"]


def test_waits_through_game(fake):
    """A run that starts during a game waits for it, then goes ahead: no 503s at all."""
    fake.reset(state="gaming")
    fake.later(4, state="cooldown")
    fake.later(7, state="ai")
    a = Agent(fake)
    r, took = a.print_run()
    assert r.returncode == 0 and "Hello from gpu-yield" in r.stdout, (r.stdout, r.stderr)
    assert "a game is running" in r.stderr and "ready again" in r.stderr, r.stderr
    assert 6 < took < 30, took
    assert len(fake.chats()) == 1


def test_paused_doesnt_wait(fake):
    fake.reset(state="paused")
    a = Agent(fake)
    r, _ = a.print_run()
    assert "paused" in r.stderr and r.returncode != 0, (r.stdout, r.stderr)
    assert "Waiting for" not in r.stderr, r.stderr


def test_unreachable_without_address(fake):
    """Never reached and asleep: says it can't wake it, doesn't wait."""
    a = Agent(fake, ollama_port=free_port(), status_port=free_port())
    r, _ = a.print_run()
    assert "not reachable" in r.stderr and "can't be woken" in r.stderr, r.stderr
    assert "Waiting for" not in r.stderr, r.stderr


def test_wakes_sleeping_pc(fake):
    """Known but asleep: sends a wake-up, waits, then goes ahead once it answers."""
    fake.reset()
    a = Agent(fake)
    a.print_run()                       # learns the PC's network card address
    sport, oport = free_port(), free_port()
    cfg = json.loads((a.dir / "gpu-yield.json").read_text())
    cfg["hosts"][0].update(port=oport, statusPort=sport)
    (a.dir / "gpu-yield.json").write_text(json.dumps(cfg))
    holder = {}

    def wake():                         # "the PC wakes up" on the new ports
        holder["s"] = QuietServer(("127.0.0.1", sport), fake.status.RequestHandlerClass)
        holder["o"] = QuietServer(("127.0.0.1", oport), fake.ollama.RequestHandlerClass)
        for srv in holder.values():
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    threading.Timer(5, wake).start()
    try:
        r, took = a.print_run()
        assert r.returncode == 0 and "Hello from gpu-yield" in r.stdout, (r.stdout, r.stderr)
        assert "waking it up" in r.stderr, r.stderr
    finally:
        for srv in holder.values():
            srv.shutdown()
            srv.server_close()


def test_hand_set_mac_wakes_never_reached_pc(fake):
    """A network card address set by hand wakes a PC the extension has never reached."""
    a = Agent(fake, ollama_port=free_port(), status_port=free_port(), waitMinutes=0)
    cfg = json.loads((a.dir / "gpu-yield.json").read_text())
    cfg["hosts"][0]["mac"] = "aa:bb:cc:dd:ee:ff"
    (a.dir / "gpu-yield.json").write_text(json.dumps(cfg))
    r, _ = a.print_run()
    assert "waking it up" in r.stderr and "Gave up" in r.stderr, r.stderr


def test_redacted_name_uses_address(fake):
    """Under a name gpu-yield doesn't call its own, details come from the PC's IP address."""
    fake.reset(redact=True, context_length=16384)
    a = Agent(fake, host="localhost")
    r, _ = a.print_run()
    assert r.returncode == 0, r.stderr
    assert a.cache().get("context") == 16384, a.cache()
    assert any(e["host"].startswith("127.0.0.1") for e in fake.entries("status", "/status"))


def test_carries_on_after_game(fake):
    """A game starts mid-run: pi gives up after its retries; the extension waits for the AI
    and carries on with the task."""
    fake.reset(game_on_chat=True)
    fake.later(22, state="ai")
    a = Agent(fake)
    events = a.rpc_run("say hi", lambda ev: "Hello from gpu-yield" in assistant_texts(ev), 70)
    texts = assistant_texts(events)
    assert "Hello from gpu-yield" in texts, (texts, notices(events))
    users = [e for e in events if e.get("type") == "message_end" and e["message"].get("role") == "user"]
    assert any("(gpu-yield)" in json.dumps(u["message"].get("content")) for u in users), users
    assert any("carries on" in n for n in notices(events)), notices(events)
    # stopped at the stand-in's first 503, not after pi's ~14 s of retries
    assert len(fake.chats()) == 2, len(fake.chats())


def test_stop_waiting(fake):
    """Choosing "Stop waiting" ends the run without sending it, and nothing carries on later."""
    fake.reset(state="gaming")
    a = Agent(fake)
    events = a.rpc_run("say hi", lambda ev: any(e.get("type") == "agent_settled" for e in ev), 20,
                       answer_select="Stop waiting")
    settled = [e for e in events if e.get("type") == "agent_settled"]
    assert settled and settled[0]["aborted"] is True, events[-5:]
    assert fake.chats() == []


def test_resume_command(fake):
    fake.reset(state="paused")
    a = Agent(fake)
    events = a.rpc_run("/gpu-yield resume", lambda ev: bool(notices(ev)), 15)
    assert notices(events) == ["Resumed."], notices(events)
    posts = fake.entries("status", "/api/pause")
    assert posts and posts[0]["body"] == {"paused": False} and posts[0]["password"] == "secret", posts


def test_thinking_off(fake):
    """Thinking switched off in pi is said to Ollama, which would otherwise let the model think."""
    fake.reset(caps=["completion", "tools", "thinking"])
    a = Agent(fake)
    a.print_run()                      # learns the model
    r, _ = a.print_run(args=("--thinking", "off"))
    assert r.returncode == 0, r.stderr
    assert fake.chats()[-1].get("reasoning_effort") == "none", fake.chats()[-1]


def test_name_settles_only_when_ready(fake):
    """While a game runs, gpu-yield doesn't report its fixed name; that mustn't replace the
    model name pi uses."""
    fake.reset(state="gaming")
    a = Agent(fake, waitMinutes=0)
    a.print_run()
    assert a.cache().get("id") in (None, "gpu-yield"), a.cache()
    fake.reset()
    a.print_run()
    assert a.cache().get("id") == "gpu-yield", a.cache()
    fake.reset(state="cooldown")
    a.print_run()
    assert a.cache().get("id") == "gpu-yield", a.cache()


def test_follows_model_without_fixed_name(fake):
    """With gpu-yield's fixed name off, pi follows the model the PC switches to."""
    fake.reset(alias="")
    a = Agent(fake)
    a.print_run()
    assert a.cache().get("id") == "qwen3:14b", a.cache()
    fake.set(model="llama3.1:8b")
    r, _ = a.print_run(model="gpu-yield-testpc/qwen3:14b")
    assert r.returncode == 0, r.stderr
    assert fake.chats()[-1]["model"] == "llama3.1:8b", fake.chats()[-1]["model"]


def test_status_page_closed(fake):
    """Status page off or firewalled: the AI port alone decides. No waking, no waiting when
    the AI answers; waiting through gpu-yield's stand-in when it doesn't."""
    fake.reset()
    a = Agent(fake, status_port=free_port())
    r, took = a.print_run()
    assert r.returncode == 0 and "Hello" in r.stdout and took < 10, (r.stderr, took)
    assert "waking" not in r.stderr, r.stderr
    fake.reset(state="gaming")
    fake.later(5, state="ai")
    r, took = a.print_run()
    assert r.returncode == 0 and "Hello" in r.stdout, r.stderr
    assert "a game is running" in r.stderr and len(fake.chats()) == 1, r.stderr


def test_status_page_closed_learns_abilities(fake):
    """Without the status page, the model's abilities still come from the AI port, and a
    pause there is reported rather than waited out."""
    fake.reset(caps=["completion", "tools", "thinking"])
    a = Agent(fake, status_port=free_port())
    a.print_run()
    assert "thinking" in a.cache().get("caps", []), a.cache()
    r, _ = a.print_run(args=("--thinking", "off"))
    assert fake.chats()[-1].get("reasoning_effort") == "none", fake.chats()[-1]
    fake.reset(state="paused")
    r, _ = a.print_run()
    assert "paused" in r.stderr and "Waiting for" not in r.stderr, r.stderr


def test_follow_keeps_thinking_level(fake):
    """Following a model switch keeps the thinking level the user chose."""
    fake.reset(alias="", caps=["completion", "tools", "thinking"])
    a = Agent(fake)
    a.print_run()
    fake.set(model="qwq:32b")
    r, _ = a.print_run(model="gpu-yield-testpc/qwen3:14b", args=("--thinking", "low"))
    assert r.returncode == 0, r.stderr
    body = fake.chats()[-1]
    assert body["model"] == "qwq:32b" and body.get("reasoning_effort") == "low", body


def test_no_carry_on_after_switching_model(fake):
    """A carry-on is for the model the task was on: switching away cancels it."""
    fake.reset(game_on_chat=True)
    fake.later(22, state="ai")
    other = {"name": "otherpc", "host": "127.0.0.1", "port": fake.ollama.server_address[1],
             "statusPort": fake.status.server_address[1]}
    a = Agent(fake, more_hosts=[other])
    carry = lambda ev: any("carries on" in n for n in notices(ev))
    events = a.rpc_run("say hi", lambda ev: False, 35,
                       actions=[(carry, {"id": "m", "type": "set_model", "provider": "gpu-yield-otherpc",
                                         "modelId": "gpu-yield"})])
    assert carry(events), notices(events)
    users = [e for e in events if e.get("type") == "message_end" and e["message"].get("role") == "user"]
    assert not any("(gpu-yield)" in json.dumps(u["message"].get("content")) for u in users), users


def main():
    if not PI:
        print("pi isn't installed (set PI_BIN); skipping the pi extension tests")
        return 0
    fake = FakePC()
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    only = sys.argv[1:]
    failed = 0
    for t in tests:
        if only and t.__name__ not in only:
            continue
        start = time.monotonic()
        try:
            t(fake)
            print(f"ok    {t.__name__} ({time.monotonic() - start:.0f} s)", flush=True)
        except Exception as e:      # noqa: BLE001 - report every failure
            failed += 1
            print(f"FAIL  {t.__name__}: {type(e).__name__}: {str(e)[:1500]}", flush=True)
    print("all passed" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
