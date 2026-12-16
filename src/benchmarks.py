def speed_prompt():
    """About 2,000 tokens of plain notes, with a fresh first line so Ollama's prompt cache
    can't skip the reading."""
    lines = [f"Run {os.urandom(4).hex()}. Below are study notes."]
    for i in range(1, 61):
        topic = SPEED_TOPICS[i % len(SPEED_TOPICS)]
        lines.append(f"Note {i}: A short explanation of {topic}, written for a curious "
                     f"reader, covering the main idea, one surprising detail, and a common "
                     f"misunderstanding people have about {topic}.")
    lines.append("Summarize these notes in three sentences.")
    return "\n".join(lines)


def speed_test(ollama, name, context_length, label=None):
    """Read a ~2,000-token prompt and write 128 tokens; return the speeds."""
    r = ollama.request("/api/generate", {
        "model": name, "prompt": speed_prompt(), "stream": False, "keep_alive": keep_alive(getattr(ollama, "cfg", {})),
        "options": {"num_ctx": int(context_length), "num_predict": 128, "temperature": 0,
                    "seed": 1}}, timeout=600)
    pt, pd = r.get("prompt_eval_count") or 0, r.get("prompt_eval_duration") or 0
    gt, gd = r.get("eval_count") or 0, r.get("eval_duration") or 0
    if not (pt and pd and gt and gd):
        raise RuntimeError("Ollama didn't report timings")
    return {"model": label or name, "context_length": int(context_length), "at": time.time(),
            "prompt_tokens": pt, "read_tps": round(pt / (pd / 1e9), 1),
            "gen_tokens": gt, "write_tps": round(gt / (gd / 1e9), 1)}


def load_speed_results():
    try:
        data = json.loads(SPEED_FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


_speed_lock = threading.Lock()


def save_speed_result(result):
    with _speed_lock:
        results = [result] + load_speed_results()
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = SPEED_FILE.with_name(f".{SPEED_FILE.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(results[:20], indent=1))
            os.replace(tmp, SPEED_FILE)
        except OSError as e:
            log(f"couldn't save the speed test result: {e}")


ALIAS_FILE = STATE_DIR / "alias.json"


def alias_record():
    """The fixed-name copy gpu-yield made last: {"name", "digest"}; {} if none."""
    try:
        rec = json.loads(ALIAS_FILE.read_text())
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


class AliasRecordError(Exception):
    """The fixed name's ownership record couldn't be written."""


def save_alias_record(name, digest, *also):
    """`also`: other digests the copy may have, while it's being repointed (a copy that
    fails halfway must not leave the name looking like someone else's model)."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        write_private(ALIAS_FILE, json.dumps({"name": name, "digest": digest,
                                              "digests": [d for d in (digest, *also) if d]}))
        return True
    except OSError:
        return False


def alias_owns(rec, digest):
    """Is a model with this digest the fixed-name copy gpu-yield made?"""
    return bool(digest) and digest in set(rec.get("digests") or []) | {rec.get("digest")}


def tag_name(m):
    """A model's name in Ollama's /api/tags list (some versions only fill in "model")."""
    return m.get("name") or m.get("model") or ""


def same_model(a, b):
    """Ollama reports "qwen3.5" as "qwen3.5:latest", and also accepts it as
    "library/qwen3.5" or "registry.ollama.ai/library/qwen3.5": all the same model."""
    def norm(n):
        n = n.strip().lower()
        n = re.sub(r"^registry\.ollama\.ai/", "", n)
        n = re.sub(r"^library/", "", n)
        return n if ":" in n.rsplit("/", 1)[-1] else n + ":latest"
    return norm(a) == norm(b)


def write_status_file(status):
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, indent=1))
        os.replace(tmp, STATUS_FILE)
    except OSError:
        pass


def gpu_share(models):
    """Percent of the loaded model that sits in VRAM (100 = fully on the GPU)."""
    if not models:
        return None
    size = sum(m.get("size", 0) for m in models)
    vram = sum(m.get("size_vram", 0) for m in models)
    return round(100 * vram / size) if size else None


def http_error_detail(e):
    try:
        return json.loads(e.read()).get("error") or str(e)
    except Exception:
        return str(e)


def calibration_pick(rows):
    """Largest measured context within ten percent of peak generation speed."""
    floor = max(r["write_tps"] for r in rows) * 0.9
    return max(r["context_length"] for r in rows if r["write_tps"] >= floor)


def cmd_calibrate(args):
    cfg = load_config()
    st = read_status() or {}
    model, limit = cfg["model"], cfg["context_length"]
    name = st.get("loaded_name")
    if (not name or st.get("model") != model or st.get("context_length") != limit
            or not st.get("ai_available") or watcher_busy(idle_minutes=2) or game_running(cfg)):
        die("calibration needs your current model ready with no recent use, downloads or games")
    if limit < 4096:
        die("calibration needs at least 4096 tokens for the benchmark prompt")
    server = Ollama(cfg)
    if not verified_fit(server.loaded(), name, limit, strict=True):
        die("current model, context and full GPU placement must be confirmed before calibration")
    rows = []
    print("Context    Read tok/s   Write tok/s")
    try:
        for ctx in sorted({limit, *(x for x in (4096, 8192, 16384, 32768, 65536) if x < limit)}):
            if not calibration_allowed(cfg, name):
                die("calibration interrupted by a change of state")
            row = speed_test(server, name, ctx, label=model)
            if not verified_fit(server.loaded(), name, ctx, strict=True):
                die(f"could not confirm placement at {ctx}, stopping calibration")
            rows.append(row)
            print(f"{ctx:7}    {row['read_tps']:10.1f}   {row['write_tps']:11.1f}")
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:
        die(f"calibration interrupted: {e}")
    finally:
        if (not rows or rows[-1]["context_length"] != limit) and calibration_allowed(cfg, name):
            try:
                server.warm(name)
            except Exception as e:
                warn(f"Could not restore the original context: {e}")
    recommendation = calibration_pick(rows)
    hardware = {"device": main_gpu_pdev(), "backend": resolve_backend(cfg),
                "vram": (memory_readings() or {}).get("vram_total")}
    key = hashlib.sha256(json.dumps([hardware, model], sort_keys=True).encode()).hexdigest()[:20]
    folder = STATE_DIR / "calibration"
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / (key + ".json")
    write_private(record, json.dumps(dict(hardware=hardware, model=model, results=rows,
                                          recommended=recommendation), indent=2))
    print(f"Recommended context {recommendation}. Measurements saved in {record}")
    print(f'[models.{json.dumps(model)}]\ncontext_length = {recommendation}')
    if args.apply and recommendation != limit:
        if not calibration_allowed(cfg, name) or load_config() != cfg:
            die("settings or usage changed, leaving the recommendation unapplied")
        if any(same_model(m, model) for m in cfg["models"]):
            die(f"{model} has a context preset in {CONFIG_FILE}, which wins the next time it's "
                "selected: change context_length in that preset instead; nothing applied")
        cmd_config(argparse.Namespace(key="context_length", value=str(recommendation)))


def calibration_allowed(cfg, name):
    st = read_status() or {}
    return (st.get("state") == "ai" and st.get("loaded_name") == name
            and st.get("model") == cfg["model"] and st.get("context_length") == cfg["context_length"]
            and not st.get("clients") and not busy_reason(st) and not game_running(cfg)
            and not local_connections(cfg["port"])
            and not PAUSE_FILE.exists() and not client_connections(cfg["port"]))
