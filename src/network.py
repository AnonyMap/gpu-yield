"""Optional TLS and a bounded FIFO for named inference clients."""


def tls_context(cfg):
    if cfg.get("tls_cert"):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(Path(cfg["tls_cert"]).expanduser(),
                                Path(cfg["tls_key"]).expanduser(), password="")
        return context


def listener(server_type, address, handler, cfg):
    context = tls_context(cfg)
    server = server_type(address, handler)
    try:
        if context:
            # Handshake in the timed worker, never on the accept loop.
            server.socket = context.wrap_socket(server.socket, server_side=True,
                                                do_handshake_on_connect=False)
        server.daemon_threads = True
        return server
    except Exception:
        server.server_close()
        raise


def identify_client(cfg, authorization):
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    return next((name for name, expected in cfg["clients"].items()
                 if hmac.compare_digest(expected, digest)), None)


class ClientQueue:
    """One remote inference at a time. Never hold a lock during I/O."""

    def __init__(self):
        self.cv = threading.Condition()
        self.active = None
        self.waiting = collections.deque()

    def enter(self, name, available, timeout=120):
        ticket = (name, object())
        with self.cv:
            self.waiting.append(ticket)
            try:
                if not self.cv.wait_for(lambda: not available() or
                                        (self.active is None and self.waiting[0] is ticket), timeout):
                    return False
                if not available():
                    return False
                self.active = (name, time.monotonic())
                return True
            finally:
                self.waiting.remove(ticket)
                self.cv.notify_all()

    def leave(self):
        with self.cv:
            self.active = None
            self.cv.notify_all()

    def snapshot(self):
        with self.cv:
            rows = [{"name": name, "state": "waiting"} for name, _ in self.waiting]
            if self.active:
                name, since = self.active
                rows.insert(0, {"name": name, "state": "active",
                                "seconds": int(time.monotonic() - since)})
            return rows


def gateway_body(cfg, body):
    """A remote client may use only the selected model, at the selected context, and may
    not change how long it stays loaded: a different model or a bigger context could go
    past what fits, which on a shared-memory board freezes the whole PC."""
    try:
        data = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        raise ValueError("Send a JSON request body")
    if not isinstance(data, dict):
        raise ValueError("Send a JSON request body")
    allowed = [m for m in (cfg["model"], cfg["alias"]) if m]
    if not any(same_model(str(data.get("model", "")), m) for m in allowed):
        raise ValueError(f"This gateway serves only {' or '.join(allowed) or 'the selected model'}")
    data.pop("keep_alive", None)
    options = data.get("options")
    if isinstance(options, dict) and "num_ctx" in options:
        options["num_ctx"] = int(cfg["context_length"])
    return json.dumps(data).encode()


class InferenceServer(PageServer):
    # For reading the request only (see request_read): a slow client can't hold a slot
    # before it has authenticated, and a long generation isn't cut off afterwards.
    DEADLINE = 60


class InferenceHandler(BaseHTTPRequestHandler):
    timeout = 15
    paths = {"GET": {"/api/version", "/api/tags", "/api/ps", "/v1/models"},
             "POST": {"/api/show", "/api/chat", "/api/generate", "/api/embed",
                      "/v1/chat/completions", "/v1/completions", "/v1/embeddings"}}

    def log_message(self, *args):
        pass

    def reject(self, code, reason, retry=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if retry:
            self.send_header("Retry-After", str(retry))
        self.end_headers()
        self.wfile.write(json.dumps({"error": reason}).encode())

    def do_GET(self):
        w = self.server.watcher
        name = identify_client(w.cfg, self.headers.get("Authorization", ""))
        if not name:
            return self.reject(401, "A client token is required")
        if self.path not in self.paths[self.command]:
            return self.reject(404, "Unsupported inference route")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if self.headers.get("Transfer-Encoding") or not 0 <= length <= 16 * 2**20:
            return self.reject(413, "Use a fixed request length up to 16 MiB")
        body = self.rfile.read(length)
        if len(body) != length:
            return
        self.server.request_read(self.request)
        inference = self.command == "POST" and self.path != "/api/show"
        if inference:
            try:
                body = gateway_body(w.cfg, body)
            except ValueError as e:
                return self.reject(400 if "JSON" in str(e) else 403, str(e))
        if w.state != "ai":
            return self.reject(503, w.standin.message, w.standin.retry_after)
        if inference and w.warming:
            return self.reject(503, "Model is loading", 5)
        if inference and not w.clients.enter(name, lambda: w.state == "ai" and not w.stop_evt.is_set()):
            return self.reject(503, "AI busy", 5)
        sent = False
        conn = http.client.HTTPConnection("127.0.0.1", w.cfg["port"], timeout=900)
        try:
            if inference:
                w.last_used = time.time()
            conn.request(self.command, self.path, body or None, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                self.send_response(response.status)
                for header in ("Content-Type", "Retry-After"):
                    if response.getheader(header):
                        self.send_header(header, response.getheader(header))
                self.end_headers()
                sent = True
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            if not sent:
                self.reject(503, "Ollama unavailable", 5)
        finally:
            conn.close()
            if inference:
                w.last_used = time.time()
                w.clients.leave()

    do_POST = do_GET


def start_gateway(watcher):
    cfg = watcher.cfg
    if cfg["network_profile"] != "restricted":
        return None
    try:
        server = listener(InferenceServer, ("0.0.0.0", cfg["gateway_port"]), InferenceHandler, cfg)
    except (OSError, ValueError) as e:
        watcher.event(f"Restricted inference unavailable: {e}", "error")
        return None
    server.watcher = watcher
    threading.Thread(target=server.serve_forever, daemon=True, name="inference").start()
    return server
