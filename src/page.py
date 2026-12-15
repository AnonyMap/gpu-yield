# ------------------------------------------------------------------------- status page

STATUS_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>gpu-yield on __HOST__</title>
<noscript><meta http-equiv="refresh" content="5"></noscript>
<style>
:root { --bg:#f6f6f4; --fg:#1d1d1b; --mut:#6b6b66; --card:#fff; --line:#e3e3df; --field:#fff;
        --ok:#1f8a4c; --wait:#b7791f; --off:#8a8a85; --bad:#b3261e; --acc:#1d1d1b; --acc-fg:#fff; }
@media (prefers-color-scheme: dark) { :root { --bg:#141413; --fg:#ecece8; --mut:#9a9a94;
        --card:#1e1e1c; --line:#2e2e2b; --field:#161615; --ok:#3fbf73; --wait:#e0a83a;
        --off:#77776f; --bad:#f2766b; --acc:#ecece8; --acc-fg:#141413; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width:600px; margin:0 auto; padding:24px 16px 40px; }
h1 { font-size:15px; font-weight:600; color:var(--mut); margin:0 0 12px; }
h2 { font-size:17px; margin:0 0 12px; }
h3 { font-size:13px; font-weight:600; text-transform:uppercase; letter-spacing:.04em;
     color:var(--mut); margin:22px 0 8px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:18px 20px; margin-bottom:14px; }
.state { display:flex; align-items:center; gap:10px; font-size:21px; font-weight:600; }
.dot { width:12px; height:12px; border-radius:50%; flex:none; background:var(--off); }
.dot.ok { background:var(--ok); } .dot.wait { background:var(--wait); }
dl { display:grid; grid-template-columns:max-content 1fr; gap:6px 16px; margin:16px 0 0; }
dt { color:var(--mut); } dd { margin:0; overflow-wrap:anywhere; }
.note { margin-top:14px; padding:10px 12px; border-radius:8px; border:1px solid var(--line); }
.muted { color:var(--mut); font-size:14px; }
code { font-size:13px; background:var(--bg); padding:1px 5px; border-radius:4px; overflow-wrap:anywhere; }
button, input, select { font:inherit; color:inherit; }
button { border:1px solid var(--line); background:var(--field); border-radius:8px;
         padding:6px 12px; cursor:pointer; min-height:36px; white-space:nowrap; }
button.primary { background:var(--acc); color:var(--acc-fg); border-color:var(--acc); }
button.danger { color:var(--bad); }
button:disabled { opacity:.45; cursor:default; }
input[type=text], input[type=password], select { border:1px solid var(--line); background:var(--field);
         border-radius:8px; padding:7px 10px; min-height:38px; width:100%; }
.line { display:flex; gap:8px; align-items:center; }
.line > input, .line > select { flex:1; min-width:0; }
.models { list-style:none; margin:0; padding:0; }
.models li { display:flex; gap:8px; align-items:center; padding:8px 0; border-top:1px solid var(--line); }
.models li:first-child { border-top:0; }
.models .name { flex:1; min-width:0; overflow-wrap:anywhere; }
.tag { font-size:12px; border:1px solid var(--line); border-radius:999px; padding:1px 8px;
       color:var(--mut); white-space:nowrap; }
.tag.on { color:var(--ok); border-color:var(--ok); }
progress { width:100%; height:8px; accent-color:var(--ok); }
.job { padding:8px 0; border-top:1px solid var(--line); }
label.check { display:flex; gap:8px; align-items:center; font-size:14px; margin-top:8px; }
#msg { min-height:1.5em; margin:12px 0 0; font-size:14px; }
.events { list-style:none; margin:0; padding:0; font-size:14px; }
.events li { display:flex; gap:10px; padding:5px 0; border-top:1px solid var(--line); }
.events li:first-child { border-top:0; }
.events .when { color:var(--mut); flex:none; width:4.5em; text-align:right; }
.events .error .what { color:var(--bad); } .events .warn .what { color:var(--wait); }
table.speeds { width:100%; border-collapse:collapse; font-size:14px; margin-top:8px; }
table.speeds th { text-align:left; font-weight:600; color:var(--mut); font-size:12px; }
table.speeds td, table.speeds th { padding:5px 6px 5px 0; border-top:1px solid var(--line); }
table.speeds td.num, table.speeds th.num { text-align:right; }
#msg.err { color:var(--bad); }
footer { color:var(--mut); font-size:13px; }
a { color:inherit; }
[hidden] { display:none !important; }
</style></head><body><main>
<h1 id="title">gpu-yield on __HOST__</h1>

<section class="card" aria-live="polite">
  <div class="state"><span class="dot" id="dot"></span><span id="headline">Loading…</span></div>
  <dl id="rows"></dl>
  <div class="note" id="notice" hidden></div>
  <noscript><p class="muted">Turn on JavaScript for live updates and controls, or see <a href="/status">the raw status</a>.</p></noscript>
</section>

<section class="card" id="peerscard" hidden>
  <h2>Other computers</h2>
  <div id="peers"></div>
</section>

<section class="card" id="eventscard" hidden>
  <h2>Recent events</h2>
  <ul class="events" id="events"></ul>
  <button type="button" id="evmore" hidden style="margin-top:8px">Show all</button>
</section>

<section class="card" id="controls">
  <h2>Controls</h2>
  <div id="off" hidden>
    <p class="muted">Controls are off, so this page is read-only. To change models and settings
    from here, set a password on the PC:</p>
    <p><code>gpu-yield config control_password -</code></p>
  </div>
  <form id="unlock" hidden>
    <p class="muted">Enter the control password to change models and settings.</p>
    <div class="line"><input type="password" id="pw" autocomplete="current-password" aria-label="Control password">
    <button class="primary" type="submit">Unlock</button></div>
  </form>
  <div id="panel" hidden>
    <div class="line"><button id="pause" type="button"></button>
      <span class="muted" id="pausehint"></span></div>
    <div class="line"><button id="restart" type="button">Restart the AI</button>
      <span class="muted">Unloads the model, frees GPU memory, and loads it again.</span></div>

    <h3>Models on this PC</h3>
    <ul class="models" id="models"></ul>
    <p class="muted" id="disk"></p>

    <h3>Context length</h3>
    <div class="line"><select id="ctx" aria-label="Context length">
      <option value="8192">8K</option><option value="16384">16K</option>
      <option value="32768">32K</option><option value="65536">64K</option>
      <option value="131072">128K</option></select>
      <button id="ctxapply" type="button">Apply</button></div>
    <p class="muted">More context uses more memory. Set your AI apps to the same number.</p>

    <h3>Download a model</h3>
    <form id="pull"><div class="line">
      <input type="text" id="pullname" placeholder="e.g. qwen3.5:9b"
             aria-label="Model to download" autocapitalize="off" autocorrect="off" spellcheck="false">
      <button class="primary" type="submit">Download</button></div>
      <label class="check"><input type="checkbox" id="pulluse" checked> Use it when the download finishes</label>
    </form>
    <p class="muted">An Ollama name such as <code>qwen3.5:9b</code>, or a Hugging Face GGUF repo such as <code>hf.co/user/repo:Q4_K_M</code>. Pasting a link from either site works too.</p>
    <div id="jobs"></div>

    <h3>Speed test</h3>
    <div class="line"><button id="speedbtn" type="button">Test the loaded model</button>
      <span class="muted" id="speedstate"></span></div>
    <p class="muted">Reads about 2,000 tokens, then writes 128; takes a few seconds to a minute.
    <b>Reading</b> is how fast long prompts are taken in; <b>writing</b> is how fast answers appear.
    Best run while nothing else is using the AI: requests wait behind the test, and the next long
    conversation has to be re-read from the start.</p>
    <table class="speeds" id="speeds" hidden><thead><tr><th>Model</th><th class="num">Reading</th>
      <th class="num">Writing</th><th class="num">Context</th><th class="num">When</th></tr></thead>
      <tbody></tbody></table>

    <p class="muted"><a href="#" id="lock">Lock controls on this device</a></p>
  </div>
  <p id="msg" role="status"></p>
</section>

<footer>gpu-yield <span id="ver"></span> · <a href="/status">JSON</a></footer>
</main>
<script id="initial" type="application/json">__SNAPSHOT__</script>
<script>
"use strict";
const $ = id => document.getElementById(id);
const KEY = "gpu-yield-password";
let pw = null, snap = JSON.parse($("initial").textContent), models = null, modelsError = "", busy = false;
let ctxChoice = null, modelsKey = "", jobsKey = "", eventsKey = "", speedKey = "", tick = 0, allEvents = false, lastSpeed = null;   // unapplied dropdown choice; last drawn lists
try { pw = localStorage.getItem(KEY); } catch (e) {}

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "onclick") n.addEventListener("click", v); else if (v !== false && v != null) n.setAttribute(k, v);
  }
  for (const k of kids) n.append(k);
  return n;
}
function ago(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  const m = Math.floor(s / 60);
  return s < 90 ? s + "s" : s < 5400 ? Math.round(s / 60) + "m" : Math.floor(m / 60) + "h " + m % 60 + "m";
}
function gb1(bytes) { return (bytes / 1073741824).toFixed(1); }   // GiB, as cards and RAM are sold
function gb(bytes) { return bytes < 1e9 ? Math.max(1, Math.round(bytes / 1e6)) + " MB" : (bytes / 1e9).toFixed(bytes >= 1e10 ? 0 : 1) + " GB"; }
function say(text, err) { $("msg").textContent = text || ""; $("msg").className = err ? "err" : ""; }
function same(a, b) {
  const n = x => { x = (x || "").trim().toLowerCase(); return x.split("/").pop().includes(":") ? x : x + ":latest"; };
  return n(a) === n(b);
}

function renderStatus(s) {
  const host = s.host || location.hostname;
  document.title = "gpu-yield on " + host;
  $("title").textContent = "gpu-yield on " + host;
  $("ver").textContent = s.version || "";
  let tone = "off", head = s.state_text || s.state;
  if (s.ai_available) { tone = "ok"; head = (s.model_status || "").startsWith("idle") ? "Idle · loads on request" : "AI ready"; }
  else if (s.state === "ai") { tone = "wait"; head = "AI starting: " + (s.model_status || ""); }
  else if (s.state === "cooldown") { tone = "wait"; head = "Game closed, AI back in about " + (s.cooldown_remaining || 0) + " s"; }
  else if (s.state === "gaming") { head = "Game running, AI paused"; }
  else if (s.state === "paused") { head = "Paused"; }
  $("dot").className = "dot " + tone;
  $("headline").textContent = head;
  const rows = [];
  for (const c of s.clients || []) rows.push(["Client", c.name + " · " + c.state + (c.seconds != null ? " " + c.seconds + "s" : "")]);
  if (s.games && s.games.length) rows.push(["Game", s.games.join(", ")]);
  if (s.model) rows.push(["Model", s.model + " · " + s.context_length + " context"]);
  else if (!s.redacted) rows.push(["Model", "none chosen"]);
  if (s.model && s.alias) rows.push(["Apps use", s.alias + " (always the loaded model)"]);
  const m = s.memory;
  if (m && m.shared && m.ram_total) rows.push(["Shared memory", gb1(m.ram_used) + " / " + gb1(m.ram_total)
    + " GB, " + gb1(m.gtt_used || 0) + " GB of it used by the GPU"]);
  else if (m && m.vram_total) rows.push(["GPU memory", gb1(m.vram_used) + " / " + gb1(m.vram_total) + " GB"
    + (m.gtt_used > 1073741824 ? " (+" + gb1(m.gtt_used) + " GB of RAM mapped for the GPU)" : "")]);
  if (m && m.ram_total && !m.shared) rows.push(["RAM", gb1(m.ram_used) + " / " + gb1(m.ram_total) + " GB"]);
  if (s.in_use) rows.push(["In use", "yes, right now"]);
  else if (s.last_used) rows.push(["Last used", ago(s.last_used) + " ago"]);
  if (s.since) rows.push(["Since", ago(s.since) + " ago"]);
  $("rows").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, String(v))]));
  $("notice").hidden = !s.notice;
  $("notice").textContent = s.notice || "";
  const peers = s.peers || [];
  $("peerscard").hidden = !peers.length;
  $("peers").replaceChildren(...peers.map(([pc, state, model, memory, action]) =>
    el("div", { class: "line" },
      el("span", { style: "flex:1;overflow-wrap:anywhere" }, pc + " · " + state
        + (model !== "-" ? " · " + model : "") + (memory !== "-" ? " · " + memory + " GiB" : "")),
      action.startsWith("http") ? el("a", { href: action, rel: "noreferrer" }, "Manage")
        : pw && s.controls ? el("button", { type: "button", onclick: () =>
          act("wake", {target: pc}, "Sending wake packet…") }, "Wake") : "")));
  const ev = s.events || [];
  $("eventscard").hidden = !ev.length;
  const ek = JSON.stringify([ev.map(e => [e.at, e.text]), allEvents]);
  $("evmore").hidden = ev.length <= 6;
  $("evmore").textContent = allEvents ? "Show fewer" : "Show all " + ev.length;
  if (ek !== eventsKey || tick % 10 === 0) {
    eventsKey = ek;
    $("events").replaceChildren(...ev.slice(0, allEvents ? ev.length : 6).map(e => el("li", { class: e.kind || "info" },
      el("span", { class: "when" }, ago(e.at)),
      el("span", { class: "what" }, e.text + (e.count > 1 ? " (×" + e.count + ")" : "")))));
  }
}

function renderControls() {
  const s = snap;
  if (s.redacted) {           // opened under a name that isn't the PC's: no controls here
    $("off").hidden = $("unlock").hidden = $("panel").hidden = true;
    return;
  }
  $("off").hidden = !!s.controls;
  $("unlock").hidden = !s.controls || !!pw;
  $("panel").hidden = !s.controls || !pw;
  if (!s.controls || !pw) return;
  $("pause").textContent = s.paused ? "Resume the AI" : "Pause the AI";
  $("pausehint").textContent = s.paused ? "Paused until you resume it." : "Keeps the AI off until resumed, even after a reboot.";
  $("pause").disabled = busy;
  $("restart").disabled = busy || s.state !== "ai" || s.restarting || /^(restarting|starting|loading)/.test(s.model_status || "");
  if (![...$("ctx").options].some(o => o.value === String(s.context_length)))
    $("ctx").append(el("option", { value: String(s.context_length) }, String(s.context_length)));
  if (ctxChoice !== null && ctxChoice === String(s.context_length)) ctxChoice = null;
  $("ctx").value = ctxChoice !== null ? ctxChoice : String(s.context_length);   // keep a pending choice
  $("ctxapply").disabled = busy;

  // Redraw the lists only when they change, so a button isn't replaced under a tap or focus.
  const mk = JSON.stringify([models, modelsError, s.model, busy]);
  if (mk !== modelsKey) { modelsKey = mk; drawModels(s); }
  $("disk").textContent = models && models.disk_free ? gb(models.disk_free) + " free on the drive that holds " + models.models_dir : "";
  const jk = JSON.stringify(s.downloads || []);
  if (jk !== jobsKey) { jobsKey = jk; drawJobs(s); }
  const sp = s.speed || {};
  $("speedbtn").disabled = busy || sp.state === "running" || !s.ai_available;
  const res = sp.result;
  $("speedstate").textContent = sp.state === "running" ? "Testing " + sp.model + "…"
    : sp.state === "failed" ? "Failed: " + sp.error
    : sp.state === "done" && res ? "Reading " + res.read_tps + "/s, writing " + res.write_tps + "/s"
    : !s.ai_available ? "Needs the model loaded" : "";
  // Announce a test that finished since the last look (however quickly it ran), but not
  // results that were already there when the page opened.
  const outcome = sp.state === "running" ? null : sp.state + "|" + (res ? res.at : "") + "|" + (sp.error || "");
  if (outcome && lastSpeed !== null && outcome !== lastSpeed && sp.state !== "idle")
    say(sp.state === "done" && res ? "Speed test done: reading " + res.read_tps + " tokens/s, writing "
        + res.write_tps + " tokens/s." : "Speed test failed: " + sp.error, sp.state !== "done");
  if (outcome) lastSpeed = outcome;
  else if (lastSpeed === null) lastSpeed = "";
  const sk = JSON.stringify([s.speed_results, s.model]);
  if (sk !== speedKey || tick % 10 === 0) { speedKey = sk; drawSpeeds(s); }
}

function drawSpeeds(s) {
  const rs = s.speed_results || [];
  $("speeds").hidden = !rs.length;
  $("speeds").tBodies[0].replaceChildren(...rs.map(r => el("tr", {},
    el("td", {}, r.model + (same(r.model, s.model) ? " ●" : "")),
    el("td", { class: "num" }, r.read_tps + "/s"), el("td", { class: "num" }, r.write_tps + "/s"),
    el("td", { class: "num" }, String(r.context_length)), el("td", { class: "num" }, ago(r.at) + " ago"))));
}

function drawModels(s) {
  const list = $("models");
  if (!models) { list.replaceChildren(el("li", {}, el("span", { class: "muted" }, modelsError || "Loading…"))); }
  else if (!models.models.length) {
    list.replaceChildren(el("li", {}, el("span", { class: "muted" }, models.available ? "No models downloaded yet." : "Shown when no game is running.")));
  } else {
    list.replaceChildren(...models.models.map(m => {
      const inUse = same(m.name, s.model);
      const tags = [el("span", { class: "tag" }, gb(m.size))];
      if (models.vram_gb && m.size / 1073741824 > models.vram_gb) tags.push(el("span", { class: "tag", title: models.shared ? "Bigger than a model may take in this board's shared memory; gpu-yield refuses it" : "Bigger than this PC's video memory; part of it runs from system RAM" }, models.shared ? "too big" : "> VRAM"));
      if (inUse) tags.push(el("span", { class: "tag on" }, "in use"));
      return el("li", {}, el("span", { class: "name" }, m.name), ...tags,
        inUse ? "" : el("button", { type: "button", disabled: busy, onclick: () => act("model", { name: m.name }, "Switching to " + m.name + "…") }, "Use"),
        inUse ? "" : el("button", { type: "button", class: "danger", disabled: busy, onclick: () => {
          if (confirm("Delete " + m.name + " from this PC? (" + gb(m.size) + ")")) act("delete", { name: m.name }, "Deleting…");
        } }, "Delete"));
    }));
  }
}

function drawJobs(s) {
  $("jobs").replaceChildren(...(s.downloads || []).map(j => {
    const pct = j.total ? Math.round(100 * j.completed / j.total) : null;
    const text = j.state === "running" ? (pct != null ? pct + "% of " + gb(j.total) : j.status || "starting")
      : j.state === "queued" ? "Waiting for AI to resume" : j.state === "done" ? "downloaded" + (j.use ? ", switching to it" : "") : j.state === "cancelled" ? "cancelled" : "failed: " + (j.error || "");
    return el("div", { class: "job" },
      el("div", { class: "line" }, el("span", { class: "name", style: "flex:1;overflow-wrap:anywhere" }, j.name),
        ["running", "queued"].includes(j.state) ? el("button", { type: "button", onclick: () => act("cancel", { name: j.name }, "Cancelling…") }, "Cancel") : ""),
      j.state === "running" ? el("progress", pct != null ? { max: 100, value: pct } : {}) : "",
      el("div", { class: "muted" }, text));
  }));
}

async function act(action, body, pending) {
  busy = true; say(pending || "…"); renderControls();
  try {
    const r = await fetch("/api/" + action, { method: "POST",
      headers: { "Content-Type": "application/json", "X-GPU-Yield-Password": encodeURIComponent(pw || "") },
      body: JSON.stringify(body || {}) });
    const d = await r.json().catch(() => ({}));
    if (r.status === 403 && action !== "auth") { forget(); }
    if (!r.ok) {
      if (action === "auth") pw = null;   // not sent again by the refresh below
      if (d.busy && action === "speed" && confirm(d.error + " Run the speed test anyway?"))
        { busy = false; return act("speed", { force: true }, pending); }
      say(d.error || ("Error " + r.status), true); return false;
    }
    say(d.message || "");
    return true;
  } catch (e) { say("Couldn't reach the PC: " + e.message, true); return false; }
  finally { busy = false; await refresh(true, true); }
}
function forget() { pw = null; try { localStorage.removeItem(KEY); } catch (e) {} renderControls(); }

// `ask`: a fresh look the user asked for (opening, unlocking, an action). While the AI is
// paused, only these read the model list with the password, which may start the private
// Ollama that downloads; the timer's look just takes what's there.
async function refresh(withModels, ask) {
  try {
    const r = await fetch("/status", { cache: "no-store" });
    snap = await r.json();
    renderStatus(snap);
    if (pw && snap.controls && (withModels || !models)) {
      const m = ask && snap.state === "paused"
        ? await fetch("/api/models", { method: "POST", cache: "no-store",
            headers: { "Content-Type": "application/json", "X-GPU-Yield-Password": encodeURIComponent(pw) }, body: "{}" })
        : await fetch("/api/models", { cache: "no-store" });
      const d = await m.json();
      if (m.status === 403) { forget(); return; }   // changed on the PC: ask again
      models = m.ok ? d : null;
      modelsError = m.ok ? "" : "Couldn't list the models: " + (d.error || "error " + m.status);
    }
  } catch (e) { $("headline").textContent = "Can't reach the PC"; $("dot").className = "dot"; }
  renderControls();
}

$("unlock").addEventListener("submit", async ev => {
  ev.preventDefault();
  pw = $("pw").value;
  if (await act("auth", {}, "Checking…")) {
    try { localStorage.setItem(KEY, pw); } catch (e) {}
    $("pw").value = ""; say("Unlocked."); refresh(true, true);
  } else { pw = null; renderControls(); }
});
$("lock").addEventListener("click", ev => { ev.preventDefault(); forget(); say("Locked on this device."); });
$("pause").addEventListener("click", () => act("pause", { paused: !snap.paused }, snap.paused ? "Resuming…" : "Pausing…"));
$("restart").addEventListener("click", () => act("restart", {}, "Restarting…"));
$("ctx").addEventListener("change", () => { ctxChoice = $("ctx").value; });
$("ctxapply").addEventListener("click", () => act("context", { context_length: Number($("ctx").value) }, "Applying… the model reloads"));
$("pull").addEventListener("submit", ev => {
  ev.preventDefault();
  const name = $("pullname").value.trim();
  if (!name) return;
  act("pull", { name, use: $("pulluse").checked }, "Starting download…").then(ok => { if (ok) $("pullname").value = ""; });
});

$("speedbtn").addEventListener("click", () => act("speed", {}, "Starting the speed test…"));
$("evmore").addEventListener("click", () => { allEvents = !allEvents; renderStatus(snap); });

renderStatus(snap); renderControls(); refresh(true, true);
// Nothing to show in a hidden tab, so a phone or laptop left on the page costs the PC nothing.
setInterval(() => { if (document.hidden) return; tick++; refresh(tick % 5 === 0); }, 3000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(true, true); });
</script>
</body></html>
"""

MODEL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*(:[A-Za-z0-9._-]+)?")


PUBLIC_FIELDS = ("state", "ai_available", "retry_after", "cooldown_remaining", "version", "port")


def public_snapshot(snap, hint):
    """Only what a client needs to decide whether to call the AI now: for requests that
    name this PC by something other than its own name or address."""
    out = {k: snap[k] for k in PUBLIC_FIELDS if k in (snap or {})}
    out["redacted"] = True
    out["notice"] = ("Only the AI's availability is shown under this name, since another name "
                     "could belong to a website. For details and controls, open "
                     + hint.split("opened as ", 1)[-1].split(", since", 1)[0]
                     .replace(" or by the PC's IP address", " or the PC's IP address") + ".")
    return out


def normalize_model_name(text):
    """Accept an Ollama name, a Hugging Face repo, or either site's URL; return what
    `ollama pull` expects (hf.co/user/repo[:quant] for Hugging Face)."""
    if text is not None and not isinstance(text, str):
        raise ValueError("the model name must be text")
    t = (text or "").strip().split("?", 1)[0].split("#", 1)[0]
    t = re.sub(r"^(https?://)?(www\.)?(huggingface\.co|hf\.co)/", "hf.co/", t, flags=re.I)
    t = re.sub(r"^(https?://)?(www\.)?ollama\.com/(library/)?", "", t, flags=re.I)
    if t.startswith("hf.co/"):
        parts = t[len("hf.co/"):].split("/")
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError("a Hugging Face model needs both the user and the repo, "
                             "like hf.co/user/repo")
        name = "hf.co/" + parts[0] + "/" + parts[1]       # drop /tree/main, /blob/... etc.
        # A link to one .gguf file names its quantization: keep it, or Ollama would
        # download its default quantization instead of the file that was picked.
        m = re.search(r"[-.]((?:I?Q\d\w*|F16|BF16|F32))\.gguf$", parts[-1], re.I) \
            if len(parts) > 2 and ":" not in parts[1] else None
        t = name + (":" + m.group(1) if m else "")
    else:
        t = re.sub(r"/tags/?$", "", t.rstrip("/"))         # an ollama.com model's tags page
    t = t.rstrip("/")
    if len(t) > 200 or not MODEL_NAME_RE.fullmatch(t):
        raise ValueError("that doesn't look like an Ollama or Hugging Face model name")
    return t


def status_url(cfg):
    scheme = "https" if cfg["tls_cert"] else "http"
    host = "127.0.0.1" if cfg["network_profile"] == "local" else socket.gethostname()
    return f"{scheme}://{host}:{cfg['status_port']}/"


def private_snapshot(snap):
    out = {k: v for k, v in snap.items() if k in PUBLIC_FIELDS}
    out.update(redacted=True, private=True, notice="Private status. Details are available on this PC.")
    return out


class StatusServer:
    """The page other computers see: GET / (page), GET /status (JSON), GET /api/models,
    and, when a control password is set, POST /api/<action> to change things."""

    MAX_BODY = 16_384

    def __init__(self, port, watcher):
        self.port = port
        self.watcher = watcher
        self.server = None

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = APP
            timeout = 10

            def log_message(self, *args):
                pass

            def _send(self, code, body, ctype="application/json"):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body, indent=1).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                # Websites may not read it (it names the PC and its network card) or frame
                # the page (a framed page could be used to trick a click on a control).
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                snap = None
                if path in ("/status", "/status.json", "/"):
                    try:
                        snap = owner.watcher.snapshot()
                    except Exception as e:
                        snap = {"state": "error", "error": str(e)}
                    # A website can get a browser to fetch this page under a name it controls
                    # (DNS rebinding) and read the reply. Under a name that isn't this PC's,
                    # answer only whether the AI can be used, not what's on the PC.
                    if not owner.host_allowed(self.headers.get("Host", "")):
                        snap = public_snapshot(snap, owner.host_hint())
                if snap is not None and getattr(owner.watcher, "cfg", {}).get("private_status"):
                    snap = private_snapshot(snap)
                if path in ("/status", "/status.json"):
                    self._send(200, snap)
                elif path == "/":
                    self._send(200, render_status_page(snap), "text/html; charset=utf-8")
                elif path == "/api/models":
                    if getattr(owner.watcher, "cfg", {}).get("private_status"):
                        return self._send(403, {"error": "Private status"})
                    if not owner.host_allowed(self.headers.get("Host", "")):
                        return self._send(421, {"error": owner.host_hint()})
                    self._send(200, owner.watcher.api_models())
                else:
                    self._send(404, {"error": "not found"})

            do_HEAD = do_GET

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                if not path.startswith("/api/"):
                    return self._send(404, {"error": "not found"})
                # A website can make a browser send requests to this page under a name the
                # website controls (DNS rebinding); real visitors use the PC's name or IP.
                if not owner.host_allowed(self.headers.get("Host", "")):
                    return self._send(421, {"error": owner.host_hint()})
                # JSON only: a plain HTML form on another site can't send this content type
                # (or the password header) without the browser asking first, and we don't
                # answer that question.
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    return self._send(415, {"error": "send JSON"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 <= length <= owner.MAX_BODY:
                    return self._send(413, {"error": "request too large"})
                try:
                    data = json.loads(self.rfile.read(length) or b"{}")
                    if not isinstance(data, dict):
                        raise ValueError
                except (ValueError, RecursionError):      # RecursionError: absurdly nested
                    return self._send(400, {"error": "bad JSON"})
                # The page percent-encodes the password so any characters survive HTTP headers.
                password = urllib.parse.unquote(self.headers.get("X-GPU-Yield-Password", ""))
                self.server.request_read(self.request)
                code, reply = owner.watcher.api(path[len("/api/"):], data, password,
                                                client=self.client_address[0])
                self._send(code, reply)

            def do_OPTIONS(self):
                self._send(405, {"error": "cross-site requests aren't allowed"})

        # IPv4 only: `gpu-yield firewall` limits IPv4 to your network, but IPv6 addresses
        # are often reachable from the internet with no NAT in between. (Ollama itself
        # listens on IPv6 too; `gpu-yield firewall` limits that to local addresses.)
        try:
            cfg = getattr(owner.watcher, "cfg", {})
            address = "127.0.0.1" if cfg.get("network_profile") == "local" else "0.0.0.0"
            server = listener(PageServer, (address, self.port), Handler, cfg)
        except (ValueError, OSError) as e:
            log(f"status page could not use port {self.port}: {e}")
            return False
        server.daemon_threads = True
        self.server = server
        threading.Thread(target=server.serve_forever, name="status-page", daemon=True).start()
        return True

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def host_hint(self):
        # Worked out once: lan_address() runs `ip`, and any device can send a bad name.
        if getattr(self, "_hint", None):
            return self._hint
        ip, _ = lan_address()
        me = socket.gethostname().split(".", 1)[0]
        scheme = "https" if getattr(self.watcher, "cfg", {}).get("tls_cert") else "http"
        where = f" ({scheme}://{ip}:{self.port}/)" if ip else ""
        self._hint = (f"the controls only work when this page is opened as "
                      f"{scheme}://{me}.local:{self.port}/ or by the PC's IP address{where}, since "
                      "another name could belong to a website")
        return self._hint

    @staticmethod
    def host_allowed(host_header):
        """The PC's own name (with or without a domain), an IP address, or localhost."""
        host = host_header.strip().lower()
        host = host[1:].split("]", 1)[0] if host.startswith("[") else host.rsplit(":", 1)[0] \
            if host.count(":") == 1 else host
        if not host:
            return False
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            pass
        host = host.rstrip(".")
        full = socket.gethostname().lower()
        me = full.split(".", 1)[0]
        if host in ("localhost", me, full):
            return True
        # Not "<name>.anything": a website could point <name>.its-own-domain.com at this
        # PC (DNS rebinding). Only domains that can't be bought or that your network uses.
        name, _, domain = host.partition(".")
        return name == me and (domain in LOCAL_DOMAINS or domain in search_domains())


LOCAL_DOMAINS = {"local", "lan", "home", "home.arpa", "localdomain", "internal", "localhost"}


def search_domains():
    """Your network's own domains (from DHCP, via /etc/resolv.conf), e.g. "fritz.box"."""
    out = set()
    for line in _read_text(Path("/etc/resolv.conf")).splitlines():
        parts = line.split()
        if parts and parts[0] in ("search", "domain"):
            out.update(d.lower().rstrip(".") for d in parts[1:])
    return out


class QuietServer(ThreadingHTTPServer):
    """Sleeps until a connection arrives. The stock serve_forever wakes twice a second to
    check whether it should stop, which costs wakeups during a game for nothing."""

    def __init__(self, *args, **kw):
        self._stopping, self._running, self._done = False, False, threading.Event()
        super().__init__(*args, **kw)

    def serve_forever(self, poll_interval=None):
        self._running = True
        try:
            while not self._stopping:          # set before the thread started: exit at once
                self.handle_request()          # blocks: self.timeout is None
        finally:
            self._done.set()

    def shutdown(self):
        self._stopping = True
        try:      # wakes the blocked select at once, whatever address the server is bound to
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self._running and not self._done.wait(1):
            try:                               # fallback: a connection of our own
                socket.create_connection(("127.0.0.1", self.server_address[1]), timeout=1).close()
            except OSError:
                pass
            self._done.wait(4)


class PageServer(QuietServer):
    """At most MAX_CLIENTS connections at a time and PER_CLIENT from one address, each cut
    off after DEADLINE seconds however slowly it trickles in, so neither a flood nor a few
    deliberately slow connections can take the page away from everyone else."""
    request_queue_size = 64
    MAX_CLIENTS = 32
    PER_CLIENT = 6
    DEADLINE = 8

    def __init__(self, *args, **kw):
        self.slots = threading.BoundedSemaphore(self.MAX_CLIENTS)
        self.per_ip = collections.Counter()
        self.ip_lock = threading.Lock()
        self.timers = {}
        super().__init__(*args, **kw)

    def process_request(self, request, client_address):
        ip = client_address[0]
        with self.ip_lock:
            crowded = self.per_ip[ip] >= self.PER_CLIENT
            if not crowded:
                self.per_ip[ip] += 1
        if crowded or not self.slots.acquire(blocking=False):
            if not crowded:
                self._leave(ip)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            self._leave(ip)
            raise

    def request_read(self, request):
        """The whole request is in: the deadline was for reading it, not for the work it
        asks for (deleting a model can take Ollama longer)."""
        timer = self.timers.get(request)
        if timer:
            timer.cancel()

    def _leave(self, ip):
        with self.ip_lock:
            self.per_ip[ip] -= 1
            if self.per_ip[ip] <= 0:
                del self.per_ip[ip]

    def process_request_thread(self, request, client_address):
        def cut():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(self.DEADLINE, cut)
        timer.daemon = True
        self.timers[request] = timer
        timer.start()
        try:
            super().process_request_thread(request, client_address)
        finally:
            timer.cancel()
            self.timers.pop(request, None)
            self.slots.release()
            self._leave(client_address[0])


    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], OSError):   # a visitor hung up or was cut off
            return
        super().handle_error(request, client_address)


class StandInServer(PageServer):
    """The stand-in's limits: apps like Hermes may open more connections than a browser."""
    MAX_CLIENTS = 64
    PER_CLIENT = 16


class StandInServer6(StandInServer):
    """IPv4 and IPv6 at once, as Ollama listens: an app that reaches the PC over IPv6
    gets the 503 and its reason, not a refused connection. `gpu-yield firewall` limits
    IPv6 on this port to local addresses."""
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (OSError, AttributeError):
            pass
        super().server_bind()



def render_status_page(snapshot):
    data = json.dumps(snapshot).replace("<", "\\u003c")     # can't close the <script> early
    return STATUS_PAGE.replace("__HOST__", html.escape(str(snapshot.get("host", "")))) \
                      .replace("__SNAPSHOT__", data)
