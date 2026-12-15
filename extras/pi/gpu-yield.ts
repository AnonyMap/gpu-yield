/**
 * gpu-yield for pi: use a gaming PC's gpu-yield (Ollama) as a model provider.
 *
 * A plain OpenAI-compatible provider mostly works, but four things go wrong with gpu-yield:
 *  1. The model's abilities change. gpu-yield's fixed name ("gpu-yield") points at
 *     whichever model is loaded. Asking a model that can't think for a reasoning level
 *     makes Ollama refuse the request; assuming no thinking loses control of one that can.
 *     This extension reads the loaded model's abilities from Ollama and keeps pi's entry
 *     in step.
 *  2. The context length is gpu-yield's setting (65536 by default). pi has to know it, or
 *     pi's compaction comes too late and Ollama silently drops the start of the
 *     conversation. It's read from gpu-yield's status page.
 *  3. pi sends max_completion_tokens, which Ollama ignores; this uses max_tokens.
 *  4. While a game runs, gpu-yield answers 503 with Retry-After, but pi gives up after
 *     about 14 s. This waits for the AI (before a run, and after a game interrupts one),
 *     wakes a sleeping PC, and can carry on with the interrupted task.
 *
 * Setup: ~/.pi/agent/gpu-yield.json, for example
 *   { "hosts": [ { "name": "gaming-pc", "host": "gaming-pc.local" } ] }
 * or GPU_YIELD_HOST=gaming-pc.local for one PC. Each PC becomes provider "gpu-yield-<name>".
 * See extras/pi/README.md in the gpu-yield repository.
 */
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { getAgentDir } from "@earendil-works/pi-coding-agent";
import { createSocket } from "node:dgram";
import { lookup } from "node:dns/promises";
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { isIP } from "node:net";
import { networkInterfaces } from "node:os";
import { join } from "node:path";

type HostConfig = {
	token?: string;
	tls: boolean;
	statusTls: boolean;
	name: string;
	host: string;
	port: number; // Ollama's (the AI's) port
	statusPort: number; // gpu-yield's status page
	password?: string; // control password, for /gpu-yield resume and restart
	mac?: string; // network card, for waking; learned from the status page when omitted
};

type Config = {
	hosts: HostConfig[];
	waitMinutes: number; // how long to wait for the AI before giving up
	autoResume: boolean; // carry on with a task a game interrupted, once the AI is back
	wake: boolean; // wake a sleeping PC (Wake-on-LAN) when a request needs it
	maxTokens: number; // output limit per reply
};

type Status = {
	state?: string;
	ai_available?: boolean;
	retry_after?: number;
	model?: string;
	alias?: string;
	loaded_name?: string | null;
	context_length?: number;
	model_status?: string;
	games?: string[];
	notice?: string;
	mac?: string;
	redacted?: boolean;
	version?: string;
	/** The status page didn't answer; this came from the AI port alone. */
	aiPortOnly?: boolean;
};

type Known = {
	id?: string; // the name pi asks for: gpu-yield's fixed name, or the model when that's off
	model?: string; // the model behind it, for display
	context?: number;
	caps?: string[]; // Ollama's capabilities of the loaded model: thinking, vision, tools…
	mac?: string;
	ip?: string;
};

type WaitResult = "ready" | "back" | "stopped" | "no";

const STATUS_KEY = "gpu-yield";
const RESUME_TEXT =
	"(gpu-yield) The model server was unavailable for a while (a game was running) and is back now. Continue the task from where you stopped.";

// ---------------------------------------------------------------- configuration

function readJson(path: string): any {
	try {
		return JSON.parse(readFileSync(path, "utf8"));
	} catch {
		return undefined;
	}
}

function resolveSecret(value: unknown): string | undefined {
	if (typeof value !== "string" || !value) return undefined;
	const m = /^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$/.exec(value);
	return m ? process.env[m[1]] || undefined : value;
}

function slug(text: string): string {
	return text.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "pc";
}

function loadConfig(): Config {
	const file = readJson(join(getAgentDir(), "gpu-yield.json")) ?? {};
	const raw: any[] = Array.isArray(file.hosts) ? file.hosts : [];
	if (!raw.length && process.env.GPU_YIELD_HOST) raw.push({ host: process.env.GPU_YIELD_HOST });
	const hosts: HostConfig[] = [];
	for (const h of raw) {
		if (!h || typeof h.host !== "string" || !h.host.trim()) continue;
		const host = h.host.trim().replace(/^\[(.*)\]$/, "$1");
		// "gaming-pc.local" is "gaming-pc"; an address keeps all of itself
		const name = slug(typeof h.name === "string" && h.name ? h.name : isIP(host) ? host : host.split(".")[0]);
		if (hosts.some((x) => x.name === name)) continue;
		hosts.push({
			name,
			host,
			token: resolveSecret(h.token),
			tls: h.tls === true || !!h.token,
			statusTls: h.statusTls === true || !!h.token,
			port: Number(h.port) || (h.token ? 11436 : 11434),
			statusPort: Number(h.statusPort) || 11435,
			password:
				resolveSecret(h.password) ??
				process.env[`GPU_YIELD_PASSWORD_${name.toUpperCase().replace(/-/g, "_")}`] ??
				process.env.GPU_YIELD_PASSWORD,
			mac: typeof h.mac === "string" ? h.mac : undefined,
		});
	}
	const num = (v: unknown, d: number) => (typeof v === "number" && v >= 0 ? v : d);
	return {
		hosts,
		waitMinutes: num(file.waitMinutes, 30),
		autoResume: file.autoResume !== false,
		wake: file.wake !== false,
		maxTokens: num(file.maxTokens, 8192) || 8192,
	};
}

// What was last seen of each PC, so pi starts with the right model details even when
// the PC is asleep or gaming. Kept beside pi's own config. No secrets in it.
const CACHE = () => join(getAgentDir(), "gpu-yield-cache.json");

function loadKnown(): Record<string, Known> {
	return readJson(CACHE()) ?? {};
}

function saveKnown(known: Record<string, Known>) {
	try {
		mkdirSync(getAgentDir(), { recursive: true });
		const tmp = CACHE() + ".tmp";
		writeFileSync(tmp, JSON.stringify(known, null, 2));
		renameSync(tmp, CACHE());
	} catch {
		// a cache is nice to have
	}
}

// ---------------------------------------------------------------- talking to gpu-yield

function urlFor(host: string, port: number, path: string, tls = false): string {
	return `${tls ? "https" : "http"}://${isIP(host) === 6 ? `[${host}]` : host}:${port}${path}`;
}

async function getJson(url: string, timeoutMs: number, init?: RequestInit) {
	// No redirects: nothing here should go anywhere but the PC, least of all the password.
	const res = await fetch(url, { ...init, redirect: "error", signal: AbortSignal.timeout(timeoutMs) });
	const text = await res.text();
	let body: any;
	try {
		body = JSON.parse(text);
	} catch {
		body = { error: text.slice(0, 300) };
	}
	return { ok: res.ok, status: res.status, headers: res.headers, body };
}

function authHeaders(h: HostConfig): Record<string, string> {
	return h.token ? { Authorization: `Bearer ${h.token}` } : {};
}

async function fetchStatus(h: HostConfig, via = h.host): Promise<Status | undefined> {
	try {
		const r = await getJson(urlFor(via, h.statusPort, "/status", h.statusTls), 3000);
		return r.ok && r.body && typeof r.body === "object" ? (r.body as Status) : undefined;
	} catch {
		return undefined; // asleep, off, or the status page is turned off or firewalled
	}
}

/** Without the status page (turned off, or its port not opened), the AI port alone says
 *  whether the AI answers: Ollama answers, or gpu-yield's stand-in says it's busy. */
async function probeAI(h: HostConfig): Promise<Status | undefined> {
	try {
		const r = await getJson(urlFor(h.host, h.port, "/api/version", h.tls), 3000, { headers: authHeaders(h) });
		if (r.ok) return { state: "ai", ai_available: true, aiPortOnly: true };
		if (r.status === 503) {
			const retry = Number(r.headers.get("retry-after")) || 30;
			const notice = typeof r.body?.error === "string" ? r.body.error : undefined;
			return {
				// The stand-in asks for exactly 10 minutes when the AI is paused (or held off),
				// which waiting won't fix. A game asks for 2; a cooldown for what's left of it
				// plus 30 s, which a long cooldown can bring to 600 too, so its message decides.
				state: retry === 600 && !notice?.startsWith("A game just closed") ? "paused" : "busy",
				ai_available: false,
				retry_after: retry,
				notice,
				aiPortOnly: true,
			};
		}
		return undefined;
	} catch {
		return undefined;
	}
}

async function fetchCaps(h: HostConfig, model: string): Promise<string[] | undefined> {
	try {
		const r = await getJson(urlFor(h.host, h.port, "/api/show", h.tls), 4000, {
			method: "POST",
			headers: { ...authHeaders(h), "Content-Type": "application/json" },
			body: JSON.stringify({ model }),
		});
		return r.ok && Array.isArray(r.body?.capabilities) ? r.body.capabilities.map(String) : undefined;
	} catch {
		return undefined;
	}
}

function describe(h: HostConfig, st: Status | undefined): string {
	if (!st) return `${h.name}: not reachable (asleep, off, or not on this network)`;
	if (st.ai_available)
		return `${h.name}: ${st.model_status?.startsWith("idle") ? "idle (loads on request)" : "ready"}${st.model ? ` · ${st.model}` : ""}${st.context_length ? ` · ${Math.round(st.context_length / 1024)}K context` : ""}`;
	const why =
		st.state === "gaming"
			? `a game is running${st.games?.length ? ` (${st.games.join(", ")})` : ""}`
			: st.state === "cooldown"
				? "a game just closed; the AI comes back shortly"
				: st.state === "paused"
					? st.aiPortOnly && st.notice
						? st.notice
						: "paused (gpu-yield resume, or /gpu-yield resume)"
					: st.aiPortOnly
						? st.notice || "busy"
						: st.model_status || "starting";
	return `${h.name}: not available: ${why}`;
}

// ---------------------------------------------------------------- Wake-on-LAN

function ipv4ToInt(ip: string): number {
	return ip.split(".").reduce((n, part) => ((n << 8) | Number(part)) >>> 0, 0);
}

function intToIpv4(n: number): string {
	return [24, 16, 8, 0].map((s) => (n >>> s) & 255).join(".");
}

/** The broadcast address of the network this computer shares with `ip`, if it shares one.
 *  A PC on another network (away from home, over a VPN) can't be woken from here. */
function sharedBroadcast(ip: string | undefined): string | undefined {
	if (!ip || isIP(ip) !== 4) return undefined;
	const target = ipv4ToInt(ip);
	for (const addrs of Object.values(networkInterfaces())) {
		for (const a of addrs ?? []) {
			if (a.family !== "IPv4" || !a.netmask) continue;
			const mask = ipv4ToInt(a.netmask);
			if (mask === 0xffffffff) continue; // point-to-point, VPN tunnels
			if (((ipv4ToInt(a.address) & mask) >>> 0) === ((target & mask) >>> 0))
				return intToIpv4(((target & mask) | ~mask) >>> 0);
		}
	}
	return undefined;
}

/** The same packets as gpu-yield's own `wake`: to everyone on the local network, to the
 *  PC's network, and to the PC's address (some Wi-Fi routers drop broadcasts). */
function sendMagicPacket(mac: string, ip: string, broadcast: string): Promise<void> {
	const hex = mac.replace(/[:-]/g, "");
	if (!/^[0-9a-fA-F]{12}$/.test(hex)) return Promise.resolve();
	const packet = Buffer.concat([Buffer.alloc(6, 0xff), ...Array(16).fill(Buffer.from(hex, "hex"))]);
	const targets = new Set(["255.255.255.255", broadcast, ip]);
	return new Promise((resolve) => {
		const sock = createSocket("udp4");
		const done = () => {
			try {
				sock.close();
			} catch {
				// already closed
			}
			resolve();
		};
		sock.once("error", done);
		sock.bind(() => {
			sock.setBroadcast(true);
			let left = targets.size * 2;
			for (const addr of targets)
				for (const port of [9, 7])
					sock.send(packet, port, addr, () => {
						if (--left === 0) done();
					});
		});
	});
}

/** `work`'s result, or undefined after `ms` (without keeping pi running until then). */
async function within<T>(ms: number, work: Promise<T>): Promise<T | undefined> {
	let timer: any;
	const timeout = new Promise<undefined>((resolve) => {
		timer = setTimeout(resolve, ms);
	});
	try {
		return await Promise.race([work, timeout]);
	} catch {
		return undefined;
	} finally {
		clearTimeout(timer);
	}
}

function lookupQuick(host: string): Promise<string | undefined> {
	return within(2000, lookup(host, { family: 4 }).then((r) => r.address));
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
	return new Promise((resolve) => {
		if (signal?.aborted) return resolve();
		const t = setTimeout(resolve, ms);
		signal?.addEventListener(
			"abort",
			() => {
				clearTimeout(t);
				resolve();
			},
			{ once: true },
		);
	});
}

// ---------------------------------------------------------------- the extension

export default function (pi: ExtensionAPI) {
	const cfg = loadConfig();
	const known = loadKnown();
	const providerOf = (h: HostConfig) => `gpu-yield-${h.name}`;
	const byProvider = new Map(cfg.hosts.map((h) => [providerOf(h), h]));
	const MAX_RESUMES = 3;
	let resumeWatch: AbortController | undefined; // a pending carry-on after a game
	let resumes = 0; // carry-ons since the last reply that worked
	let skipResume = false; // this run already waited and gave up: don't wait again after
	let standinHit: HostConfig | undefined; // this run was stopped at gpu-yield's stand-in
	let footerTimer: ReturnType<typeof setInterval> | undefined;
	let warnedNoTools = "";
	// pi's ctx (and pi itself) go stale when the session ends, is replaced or reloaded, and
	// touching them then throws. Work that outlives an event handler checks this first.
	let alive = false;
	const background = (work: () => Promise<unknown>) => {
		void work().catch((e) => {
			if (alive) console.error(`gpu-yield: ${(e as Error)?.message ?? e}`);
		});
	};

	const idOf = (h: HostConfig) => known[h.name]?.id || "gpu-yield";

	/** pi's model entry for this PC, from what's known about the loaded model. */
	function register(h: HostConfig) {
		const k = known[h.name] ?? {};
		const caps = k.caps ?? [];
		const context = k.context || 65536;
		const id = idOf(h);
		pi.registerProvider(providerOf(h), {
			name: `gpu-yield (${h.name})`,
			baseUrl: urlFor(h.host, h.port, "/v1", h.tls),
			api: "openai-completions",
			apiKey: h.token ?? "ollama",
			models: [
				{
					id,
					name: `${k.model || id} on ${h.name}`,
					// Ask for a reasoning level only when the model can think: Ollama refuses
					// reasoning_effort for one that can't. Unknown abilities count as "no".
					reasoning: caps.includes("thinking"),
					// "off" has to be said, or Ollama lets a thinking model think anyway.
					thinkingLevelMap: { off: "none" },
					input: caps.includes("vision") ? ["text", "image"] : ["text"],
					cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
					contextWindow: context,
					maxTokens: Math.min(cfg.maxTokens, Math.floor(context / 4)),
					compat: {
						maxTokensField: "max_tokens", // Ollama ignores max_completion_tokens
						supportsDeveloperRole: false,
						supportsReasoningEffort: true,
						thinkingFormat: "openai",
					},
				},
			],
		});
	}

	// One check of a PC at a time; checks within `maxAgeMs` of the last one reuse it.
	const inFlight = new Map<string, Promise<Status | undefined>>();
	const lastCheck = new Map<string, { at: number; st: Status | undefined }>();

	/** Read a PC's status, and the loaded model's abilities when Ollama is up. Re-registers
	 *  the provider if the model, its context or its abilities changed. */
	function refresh(h: HostConfig, maxAgeMs = 0): Promise<Status | undefined> {
		const last = lastCheck.get(h.name);
		if (maxAgeMs && last && Date.now() - last.at < maxAgeMs) return Promise.resolve(last.st);
		const running = inFlight.get(h.name);
		if (running) return running;
		const p = doRefresh(h).finally(() => inFlight.delete(h.name));
		inFlight.set(h.name, p);
		return p.then((st) => {
			lastCheck.set(h.name, { at: Date.now(), st });
			return st;
		});
	}

	async function doRefresh(h: HostConfig): Promise<Status | undefined> {
		const k: Known = { ...(known[h.name] ?? {}) };
		const before = JSON.stringify(k);
		let st = await fetchStatus(h);
		if (!st) {
			// No status page: the AI port still tells what the model can do.
			st = await probeAI(h);
			if (st?.ai_available) {
				const caps = await fetchCaps(h, idOf(h));
				if (caps) k.caps = caps;
			}
			if (JSON.stringify(k) !== before) {
				known[h.name] = k;
				saveKnown(known);
				if (alive) register(h);
			}
			return st;
		}
		try {
			// The address is remembered for waking: a sleeping PC's name may not resolve.
			k.ip = (await lookup(h.host, { family: 4 })).address;
		} catch {
			// keep the last one
		}
		// Under a name that isn't the PC's own (a DNS alias, say), gpu-yield shows only
		// whether the AI is available. Asking by IP address gets the details.
		if (st.redacted && k.ip && k.ip !== h.host) st = (await fetchStatus(h, k.ip)) ?? st;
		if (!st.redacted) {
			// The name apps use is only settled once the model is ready: before that,
			// gpu-yield may not have pointed its fixed name at it yet.
			if (st.ai_available && st.loaded_name) k.id = st.loaded_name;
			else if (!k.id && st.alias) k.id = st.alias;
			if (st.model) k.model = st.model;
			if (st.context_length) k.context = st.context_length;
			if (st.mac) k.mac = st.mac;
		}
		if (st.ai_available) {
			const caps = await fetchCaps(h, k.id || "gpu-yield");
			if (caps) k.caps = caps;
		}
		if (JSON.stringify(k) !== before) {
			known[h.name] = k;
			saveKnown(known);
			if (alive) register(h);
		}
		return st;
	}

	function hostFor(ctx: ExtensionContext): HostConfig | undefined {
		return ctx.model ? byProvider.get(ctx.model.provider) : undefined;
	}

	/** With gpu-yield's fixed name off, the name changes with the model: follow it. */
	async function followModel(ctx: ExtensionContext, h: HostConfig) {
		const id = idOf(h);
		if (!ctx.model || ctx.model.id === id) return;
		const m = ctx.modelRegistry.find(providerOf(h), id);
		if (!m) return;
		// Switching model can reset the thinking level to a default; it's the same model
		// slot as far as the user is concerned, so keep theirs.
		const level = pi.getThinkingLevel();
		if (await pi.setModel(m)) pi.setThinkingLevel(level);
	}

	function say(ctx: ExtensionContext, text: string, level: "info" | "warning" | "error" = "info") {
		if (!alive) return;
		if (ctx.hasUI) ctx.ui.notify(text, level);
		else console.error(`gpu-yield: ${text}`);
	}

	function showStatus(ctx: ExtensionContext, h: HostConfig, st: Status | undefined, note = "") {
		if (!alive || !ctx.hasUI) return;
		ctx.ui.setStatus(STATUS_KEY, describe(h, st) + note);
	}

	/**
	 * Wait until this PC's AI can answer: through a game and its cooldown, a model load,
	 * and (with `wake`) a sleeping PC. "ready" if it already was, "back" if it came back,
	 * "stopped" if the user stopped waiting, "no" if it gave up or can't come back by itself
	 * (paused, or unreachable with no way to wake it).
	 *  - dialog: show a "Stop waiting" dialog. Only for a run that's waiting to start: in
	 *    the terminal a dialog takes the editor's place.
	 *  - patient: keep checking an unreachable PC instead of giving up at once.
	 */
	async function waitForAI(
		h: HostConfig,
		ctx: ExtensionContext,
		opts: {
			signal?: AbortSignal;
			dialog: boolean;
			wake: boolean;
			patient?: boolean;
			note?: string;
			/** gpu-yield's stand-in already answered: it was away, so ready now is "back". */
			away?: boolean;
		},
	): Promise<WaitResult> {
		const deadline = Date.now() + cfg.waitMinutes * 60_000;
		let woke = false;
		let wakeIp: string | undefined; // for a PC never reached: its address, looked up once
		let told = opts.away ? "away" : "";
		const stop = new AbortController();
		let userStopped = false;
		const onAbort = () => stop.abort();
		opts.signal?.addEventListener("abort", onAbort, { once: true });
		let dialog: Promise<unknown> | undefined;
		const openDialog = (why: string) => {
			if (!opts.dialog || !alive || !ctx.hasUI || dialog || stop.signal.aborted) return;
			dialog = ctx.ui
				.select(`Waiting for gpu-yield on ${h.name}: ${why}`, ["Stop waiting"], { signal: stop.signal })
				.then(() => {
					// Picked "Stop waiting", or dismissed it (Escape): either way, stop.
					if (stop.signal.aborted) return;
					userStopped = true;
					stop.abort();
				})
				.catch(() => {});
		};
		let first = true;
		try {
			while (!stop.signal.aborted && alive) {
				// The first check can be the one just made (before_agent_start, input).
				const st = await refresh(h, first && !opts.away ? 2000 : 0);
				first = false;
				if (!alive || stop.signal.aborted) break;
				showStatus(ctx, h, st, opts.note);
				if (st?.ai_available) {
					if (told) say(ctx, `${h.name} is ready again`);
					return told ? "back" : "ready";
				}
				if (st?.state === "paused") {
					// gpu-yield's own pause (a model that didn't fit, say) gives its reason.
					const why = st.notice && !st.aiPortOnly ? ` ${st.notice}` : "";
					say(ctx, `${describe(h, st)}. Waiting won't help until it's resumed.${why}`, "warning");
					return "no";
				}
				let why = st ? describe(h, st).replace(/^[^:]+: not available: /, "") : "";
				if (!st) {
					const k = known[h.name];
					const mac = h.mac || k?.mac;
					// Never reached yet (a "mac" set by hand): the name may still resolve. Only
					// looked up when it would be used, and not kept: an address is remembered
					// only when it came with a working status page.
					wakeIp ??= isIP(h.host) === 4 ? h.host : opts.wake && mac ? await lookupQuick(h.host) : undefined;
					const ip = k?.ip ?? wakeIp;
					const broadcast = sharedBroadcast(ip);
					if (opts.wake && mac && ip && broadcast) {
						if (!woke) await sendMagicPacket(mac, ip, broadcast);
						woke = true;
						why = "waking it up";
					} else if (opts.patient) {
						why = "not reachable";
					} else {
						const reason = !opts.wake
							? ""
							: !mac
								? " It can't be woken from here yet: the PC's network card address is learned the first time it's reached while awake (or set \"mac\" in gpu-yield.json)."
								: ip && !broadcast
									? " This computer isn't on the PC's network, so it can't wake it."
									: !ip
										? ` Its address isn't known, so it can't be woken (the name ${h.host} doesn't resolve while it's asleep; use its IP address as "host").`
										: "";
						say(ctx, `${describe(h, st)}.${reason}`, "warning");
						return "no";
					}
				}
				if (why !== told) {
					told = why;
					say(ctx, `Waiting for ${h.name}: ${why}`);
					openDialog(why);
				}
				if (Date.now() > deadline) {
					say(ctx, `Gave up waiting for ${h.name} after ${cfg.waitMinutes} minutes`, "warning");
					return "no";
				}
				const retry = Math.max(3, Math.min(st?.retry_after ?? 5, 15));
				await sleep(retry * 1000, stop.signal);
			}
			return userStopped ? "stopped" : "no";
		} finally {
			opts.signal?.removeEventListener("abort", onAbort);
			stop.abort(); // closes the dialog if it's still open
			await dialog;
		}
	}

	async function control(h: HostConfig, path: string, body: object): Promise<string> {
		if (!h.password)
			return `no control password for ${h.name}: set GPU_YIELD_PASSWORD (or "password" in gpu-yield.json) to the one from: gpu-yield config control_password -`;
		try {
			const r = await getJson(urlFor(h.host, h.statusPort, path, h.statusTls), 10_000, {
				method: "POST",
				headers: { "Content-Type": "application/json", "X-GPU-Yield-Password": encodeURIComponent(h.password) },
				body: JSON.stringify(body),
			});
			lastCheck.delete(h.name);
			return String(r.body?.message || r.body?.error || `HTTP ${r.status}`);
		} catch (e) {
			return `${h.name} didn't answer (${(e as Error).message})`;
		}
	}

	// Start with what was seen last time (no waiting on the network at startup).
	for (const h of cfg.hosts) register(h);

	pi.on("session_start", async (_event, ctx) => {
		alive = true;
		if (!cfg.hosts.length) return;
		// Fresh details in the background; the footer shows the PC behind the current model.
		background(async () => {
			const all = await Promise.all(cfg.hosts.map(async (h) => [h, await refresh(h)] as const));
			if (!alive) return;
			const h = hostFor(ctx);
			if (h) showStatus(ctx, h, all.find(([x]) => x === h)?.[1]);
		});
		// Keep the footer current while idle (a game starting or ending on the PC), in the
		// terminal and RPC clients only. Never wakes anything; a sleeping PC just times out.
		if (ctx.hasUI && !footerTimer)
			footerTimer = setInterval(
				() =>
					background(async () => {
						const h = alive ? hostFor(ctx) : undefined;
						if (!h || resumeWatch || !ctx.isIdle()) return;
						const st = await refresh(h, 2000);
						if (alive && hostFor(ctx) === h) showStatus(ctx, h, st);
					}),
				60_000,
			);
	});

	// A game started (or the AI was paused) during a run: gpu-yield's stand-in answers 503
	// with Retry-After, which pi would retry for ~14 s and then fail. Stop the run at once
	// instead; agent_settled then waits for the AI and carries on with the task.
	pi.on("after_provider_response", async (event, ctx) => {
		const h = hostFor(ctx);
		if (!h || event.status !== 503 || !event.headers?.["retry-after"]) return;
		lastCheck.delete(h.name); // what was known is out of date
		// Not when nothing would carry on, or the run already waited and gave up: then pi's
		// error, with gpu-yield's own message saying why, is the answer.
		if (!cfg.autoResume || skipResume || standinHit || ctx.mode === "print" || ctx.mode === "json") return;
		standinHit = h;
		ctx.abort();
	});

	pi.on("model_select", async (_event, ctx) => {
		resumeWatch?.abort(); // the task was for the model that was selected before
		const h = hostFor(ctx);
		if (!h) {
			if (ctx.hasUI) ctx.ui.setStatus(STATUS_KEY, undefined);
			return;
		}
		showStatus(ctx, h, await refresh(h, 2000));
	});

	pi.on("input", async (event, ctx) => {
		// Typing something new cancels a pending carry-on: the user has moved on.
		if (event.source !== "extension") resumeWatch?.abort();
		// Fresh model details before pi checks whether the conversation needs compacting,
		// which it does before the run starts: a smaller context on the PC counts at once.
		const h = hostFor(ctx);
		if (!h || event.streamingBehavior) return; // mid-run: the next run checks anyway
		// Not worth holding up the message for a PC that was just found unreachable, or
		// that doesn't answer quickly: the cached context is used then.
		const last = lastCheck.get(h.name);
		if (last && !last.st && Date.now() - last.at < 30_000) return;
		await within(1500, refresh(h));
		await followModel(ctx, h);
	});

	// Before each run: make sure the PC can answer, waiting through a game if needed.
	pi.on("before_agent_start", async (_event, ctx) => {
		skipResume = false;
		standinHit = undefined; // only this run's own stand-in answer counts
		const h = hostFor(ctx);
		if (!h) return;
		const st = await refresh(h, 2000);
		showStatus(ctx, h, st);
		await followModel(ctx, h);
		const k = known[h.name];
		if (st?.ai_available && k?.caps && !k.caps.includes("tools") && warnedNoTools !== `${h.name}/${k.model}`) {
			// Ollama refuses any request with tools for such a model, and pi always sends them.
			warnedNoTools = `${h.name}/${k.model}`;
			say(ctx, `${k.model ?? "The model"} on ${h.name} can't use tools, which pi needs; Ollama will refuse. Pick a model with tool support in gpu-yield.`, "warning");
		}
		if (st?.ai_available) return;
		// pi has no run to cancel yet (ctx.signal is unset here): the dialog is the way out.
		const got = await waitForAI(h, ctx, { dialog: true, wake: cfg.wake });
		if (got === "stopped") {
			skipResume = true;
			ctx.abort();
		} else if (got === "no") {
			// The request still goes out, so gpu-yield's own message says why it failed; it
			// isn't an interrupted task to carry on later.
			skipResume = true;
		} else {
			await followModel(ctx, h);
		}
	});

	// A game started during a run: pi retried for ~14 s and gave up. Wait for the AI in the
	// background, then carry on with the task.
	pi.on("agent_settled", async (event, ctx) => {
		const skip = skipResume;
		const hit = standinHit;
		skipResume = false;
		standinHit = undefined;
		const h = hostFor(ctx);
		// One-shot runs (pi -p, --mode json) end here anyway; nothing would carry on.
		if (!h || skip || !cfg.autoResume || ctx.mode === "print" || ctx.mode === "json") return;
		// Stopped by us at the stand-in: an interruption. Stopped by the user: not.
		if (event.aborted && hit !== h) return;
		if (!event.aborted) {
			const last = ctx.sessionManager
				.getBranch()
				.map((e: any) => e?.message)
				.filter((m: any) => m?.role === "assistant")
				.at(-1);
			if (last?.stopReason !== "error") {
				resumes = 0;
				return;
			}
			const err = String(last?.errorMessage ?? "");
			// gpu-yield's stand-in says "gpu_busy"; the PC going away mid-reply shows as a
			// connection failure.
			if (!/gpu_busy|\b503\b|connection error|ECONNREFUSED|ECONNRESET|fetch failed|ETIMEDOUT|EHOSTUNREACH|terminated/i.test(err)) return;
		}
		if (resumes >= MAX_RESUMES) {
			say(ctx, `${h.name} keeps failing; not carrying on by itself again. Check /gpu-yield status, then ask again.`, "warning");
			return;
		}
		resumeWatch?.abort();
		const watch = new AbortController();
		resumeWatch = watch;
		const leaf = ctx.sessionManager.getLeafId();
		say(ctx, `${h.name} became unavailable mid-task; the task carries on when it's back (type anything, or /gpu-yield cancel, to cancel)`);
		background(async () => {
			// No dialog (in the terminal it would take the editor's place), and no waking: a
			// PC that went to sleep mid-task was likely put to sleep on purpose.
			const got = await waitForAI(h, ctx, {
				signal: watch.signal,
				dialog: false,
				wake: false,
				patient: true,
				note: " · the task carries on when it's back",
				away: hit === h,
			});
			if (!alive) return;
			if (watch.signal.aborted) {
				if (hostFor(ctx) === h) showStatus(ctx, h, lastCheck.get(h.name)?.st); // drop the note
				return;
			}
			resumeWatch = undefined;
			// Only when it was really away: if gpu-yield says the AI is fine but requests
			// still fail, carrying on would just fail again.
			if (got === "ready") {
				say(ctx, `${h.name} says its AI is available, but the request failed. Check /gpu-yield status, then ask again.`, "warning");
				return;
			}
			// And only into the same conversation, on the same PC, if nothing else started.
			if (got === "back" && ctx.isIdle() && hostFor(ctx) === h && ctx.sessionManager.getLeafId() === leaf) {
				resumes++;
				pi.sendUserMessage(RESUME_TEXT);
			}
		});
	});

	// Moving elsewhere in the session: the interrupted task isn't where the user is now.
	pi.on("session_tree", async () => {
		resumeWatch?.abort();
	});

	pi.on("session_shutdown", async () => {
		alive = false;
		resumeWatch?.abort();
		if (footerTimer) clearInterval(footerTimer);
		footerTimer = undefined;
	});

	const ACTIONS = ["status", "wake", "resume", "restart", "refresh", "cancel"];

	pi.registerCommand("gpu-yield", {
		description: "gpu-yield: status | wake | resume | restart | refresh | cancel [pc]",
		getArgumentCompletions: (prefix: string) => {
			const words = prefix.split(/\s+/);
			const current = words.pop() ?? "";
			const lead = words.filter(Boolean).join(" ");
			if (words.filter(Boolean).length > 1) return null;
			const options = lead
				? ACTIONS.includes(lead) && lead !== "cancel"
					? cfg.hosts.map((h) => h.name)
					: []
				: [...ACTIONS, ...cfg.hosts.map((h) => h.name)];
			const items = options
				.filter((w) => w.startsWith(current))
				.map((w) => ({ value: lead ? `${lead} ${w}` : w, label: w }));
			return items.length ? items : null;
		},
		handler: async (args: string, ctx) => {
			if (!cfg.hosts.length) {
				say(ctx, `No gpu-yield PCs set up. Add them to ${join(getAgentDir(), "gpu-yield.json")}, e.g. {"hosts": [{"name": "gaming-pc", "host": "gaming-pc.local"}]}, or set GPU_YIELD_HOST, then /reload`, "warning");
				return;
			}
			let [action = "status", which] = args.trim().split(/\s+/).filter(Boolean);
			if (!ACTIONS.includes(action) && cfg.hosts.some((h) => h.name === action)) [action, which] = ["status", action];
			const pick = (): HostConfig | undefined => {
				const h = which ? cfg.hosts.find((x) => x.name === which) : (hostFor(ctx) ?? cfg.hosts[0]);
				if (!h) say(ctx, `No gpu-yield PC named ${which}; known: ${cfg.hosts.map((x) => x.name).join(", ")}`, "warning");
				return h;
			};
			switch (action) {
				case "status":
				case "refresh": {
					const hosts = which ? ([pick()].filter(Boolean) as HostConfig[]) : cfg.hosts;
					const lines = await Promise.all(hosts.map(async (h) => describe(h, await refresh(h))));
					say(ctx, lines.join("\n"));
					const h = hostFor(ctx);
					if (h) showStatus(ctx, h, await refresh(h, 2000));
					return;
				}
				case "wake": {
					const h = pick();
					if (!h) return;
					// Asked for explicitly, so it wakes the PC whatever the "wake" setting says.
					const got = await waitForAI(h, ctx, { dialog: true, wake: true });
					if (got === "ready" || got === "back") say(ctx, `${h.name} is ready`);
					return;
				}
				case "resume": {
					const h = pick();
					if (h) say(ctx, await control(h, "/api/pause", { paused: false }));
					return;
				}
				case "restart": {
					const h = pick();
					if (h) say(ctx, await control(h, "/api/restart", {}));
					return;
				}
				case "cancel":
					if (resumeWatch) {
						resumeWatch.abort();
						resumeWatch = undefined;
						say(ctx, "Won't carry on the interrupted task");
					} else say(ctx, "Nothing waiting");
					return;
				default:
					say(ctx, "Use: /gpu-yield [status|wake|resume|restart|refresh|cancel] [pc]", "warning");
			}
		},
	});
}
