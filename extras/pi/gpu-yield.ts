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
 *   { "hosts": [ { "name": "avignon", "host": "avignon.home" }, { "name": "hera", "host": "hera.home" } ] }
 * or GPU_YIELD_HOST=avignon.home for one PC. Each PC becomes provider "gpu-yield-<name>".
 * See extras/pi/README.md in the gpu-yield repository.
 */
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { getAgentDir } from "@earendil-works/pi-coding-agent";
import { createSocket } from "node:dgram";
import { lookup } from "node:dns/promises";
import { mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

type HostConfig = {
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
	wake: boolean; // wake a sleeping PC (Wake-on-LAN) when a run needs it
	maxTokens: number; // output limit per reply
};

type Status = {
	state?: string;
	ai_available?: boolean;
	retry_after?: number;
	model?: string;
	alias?: string;
	loaded_name?: string;
	context_length?: number;
	model_status?: string;
	games?: string[];
	notice?: string;
	mac?: string;
	redacted?: boolean;
	version?: string;
};

type Known = {
	id?: string; // the name pi asks for: gpu-yield's fixed name, or the model when that's off
	model?: string; // the model behind it, for display
	context?: number;
	caps?: string[]; // Ollama's capabilities of the loaded model: thinking, vision, tools…
	mac?: string;
	ip?: string;
};

const STATUS_KEY = "gpu-yield";
const RESUME_TEXT =
	"(gpu-yield) The model server was unavailable for a while (a game was running, or the PC was asleep) and is back now. Continue the task from where you stopped.";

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
		const host = h.host.trim();
		const name = slug(typeof h.name === "string" && h.name ? h.name : host.split(".")[0]);
		if (hosts.some((x) => x.name === name)) continue;
		hosts.push({
			name,
			host,
			port: Number(h.port) || 11434,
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
// the PC is asleep or gaming. Kept beside pi's own config.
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

async function getJson(url: string, timeoutMs: number, init?: RequestInit): Promise<any> {
	const res = await fetch(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
	const text = await res.text();
	let body: any;
	try {
		body = JSON.parse(text);
	} catch {
		body = { error: text.slice(0, 300) };
	}
	return { ok: res.ok, status: res.status, body };
}

async function fetchStatus(h: HostConfig, via = h.host): Promise<Status | undefined> {
	try {
		const host = via.includes(":") && !via.startsWith("[") ? `[${via}]` : via;
		const r = await getJson(`http://${host}:${h.statusPort}/status`, 3000);
		return r.ok && r.body && typeof r.body === "object" ? (r.body as Status) : undefined;
	} catch {
		return undefined; // asleep, off, or the status page is turned off
	}
}

async function fetchCaps(h: HostConfig, model: string): Promise<string[] | undefined> {
	try {
		const r = await getJson(`http://${h.host}:${h.port}/api/show`, 4000, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ model }),
		});
		return r.ok && Array.isArray(r.body?.capabilities) ? r.body.capabilities.map(String) : undefined;
	} catch {
		return undefined;
	}
}

function describe(h: HostConfig, st: Status | undefined): string {
	if (!st) return `${h.name}: not reachable (asleep, off, or not on this network)`;
	if (st.ai_available) return `${h.name}: ready${st.model ? ` · ${st.model}` : ""}${st.context_length ? ` · ${Math.round(st.context_length / 1024)}K context` : ""}`;
	const why =
		st.state === "gaming"
			? `a game is running${st.games?.length ? ` (${st.games.join(", ")})` : ""}`
			: st.state === "cooldown"
				? "a game just closed; the AI comes back shortly"
				: st.state === "paused"
					? "paused (gpu-yield resume, or /gpu-yield resume)"
					: st.model_status || "starting";
	return `${h.name}: not available: ${why}`;
}

function sendMagicPacket(mac: string, ip?: string): Promise<void> {
	const hex = mac.replace(/[:-]/g, "");
	if (!/^[0-9a-fA-F]{12}$/.test(hex)) return Promise.resolve();
	const packet = Buffer.concat([Buffer.alloc(6, 0xff), ...Array(16).fill(Buffer.from(hex, "hex"))]);
	const targets = new Set(["255.255.255.255"]);
	if (ip && /^\d+\.\d+\.\d+\.\d+$/.test(ip)) {
		targets.add(ip.replace(/\.\d+$/, ".255")); // the usual /24 home network
		targets.add(ip); // some Wi-Fi routers drop broadcasts to sleeping clients
	}
	return new Promise((resolve) => {
		const sock = createSocket("udp4");
		sock.once("error", () => {
			sock.close();
			resolve();
		});
		sock.bind(() => {
			sock.setBroadcast(true);
			let left = targets.size * 2;
			for (const addr of targets)
				for (const port of [9, 7])
					sock.send(packet, port, addr, () => {
						if (--left === 0) {
							sock.close();
							resolve();
						}
					});
		});
	});
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
	return new Promise((resolve) => {
		if (signal?.aborted) return resolve();
		const t = setTimeout(resolve, ms);
		signal?.addEventListener("abort", () => {
			clearTimeout(t);
			resolve();
		}, { once: true });
	});
}

// ---------------------------------------------------------------- the extension

export default function (pi: ExtensionAPI) {
	const cfg = loadConfig();
	const known = loadKnown();
	const byProvider = new Map(cfg.hosts.map((h) => [`gpu-yield-${h.name}`, h]));
	let resumeWatch: AbortController | undefined; // a pending carry-on after a game
	let resumes = 0; // carry-ons since the last reply that worked
	let warnedNoTools = "";
	let skipResume = false; // this run already waited and gave up: don't wait again after
	const MAX_RESUMES = 3;
	// pi's ctx (and pi itself) go stale when the session ends, is replaced or reloaded, and
	// touching them then throws. Work that outlives an event handler checks this first.
	let alive = false;
	const background = (work: () => Promise<unknown>) => {
		void work().catch((e) => {
			if (alive) console.error(`gpu-yield: ${(e as Error)?.message ?? e}`);
		});
	};

	/** pi's model entry for this PC, from what's known about the loaded model. */
	function register(h: HostConfig) {
		const k = known[h.name] ?? {};
		const caps = k.caps ?? [];
		const context = k.context || 65536;
		const id = k.id || "gpu-yield";
		pi.registerProvider(`gpu-yield-${h.name}`, {
			name: `gpu-yield (${h.name})`,
			baseUrl: `http://${h.host}:${h.port}/v1`,
			api: "openai-completions",
			apiKey: "ollama", // Ollama takes no key; pi needs one to list the model
			models: [
				{
					id,
					name: `${k.model || id} on ${h.name}`,
					// Ask for a reasoning level only when the model can think: Ollama refuses
					// reasoning_effort for one that can't. Unknown abilities count as "no".
					reasoning: caps.includes("thinking"),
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

	/** Read a PC's status, and the loaded model's abilities when Ollama is up. Re-registers
	 *  the provider if the model, its context or its abilities changed. */
	async function refresh(h: HostConfig): Promise<Status | undefined> {
		const k: Known = { ...(known[h.name] ?? {}) };
		const before = JSON.stringify(k);
		let st = await fetchStatus(h);
		if (!st) return undefined;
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
			if (st.alias !== undefined || st.model !== undefined) k.id = st.alias || st.model || k.id;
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

	function say(ctx: ExtensionContext, text: string, level: "info" | "warning" | "error" = "info") {
		if (!alive) return;
		if (ctx.hasUI) ctx.ui.notify(text, level);
		else console.error(`gpu-yield: ${text}`);
	}

	function showStatus(ctx: ExtensionContext, h: HostConfig, st: Status | undefined) {
		if (!alive) return;
		if (ctx.hasUI) ctx.ui.setStatus(STATUS_KEY, describe(h, st));
	}

	/**
	 * Wait until this PC's AI can answer: through a game and its cooldown, a model load,
	 * and (with wake on) a sleeping PC. "ready" if it already was, "back" if it came back,
	 * "stopped" if the user stopped waiting, "no" if it gave up or can't come back by itself
	 * (paused, or unreachable with no way to wake it).
	 */
	async function waitForAI(
		h: HostConfig,
		ctx: ExtensionContext,
		signal?: AbortSignal,
	): Promise<"ready" | "back" | "stopped" | "no"> {
		const deadline = Date.now() + cfg.waitMinutes * 60_000;
		let woke = false;
		let told = "";
		const stop = new AbortController();
		let userStopped = false;
		const onAbort = () => stop.abort();
		signal?.addEventListener("abort", onAbort, { once: true });
		// In the terminal, a small dialog offers to stop waiting; it closes itself when the
		// AI is back.
		let dialog: Promise<unknown> | undefined;
		const openDialog = (why: string) => {
			if (!ctx.hasUI || dialog) return;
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
		try {
			while (!stop.signal.aborted && alive) {
				const st = await refresh(h);
				if (!alive) return "no";
				showStatus(ctx, h, st);
				if (st?.ai_available) {
					if (told) say(ctx, `${h.name} is ready again`);
					return told ? "back" : "ready";
				}
				if (st?.state === "paused") {
					say(ctx, `${describe(h, st)}. Waiting won't help until it's resumed.`, "warning");
					return "no";
				}
				if (!st) {
					const k = known[h.name];
					const mac = h.mac || k?.mac;
					if (!cfg.wake || !mac) {
						say(ctx, `${describe(h, st)}.${mac ? "" : " It can't be woken from here yet: the PC's network card address is learned the first time it's reached while awake (or set \"mac\" in gpu-yield.json)."}`, "warning");
						return "no";
					}
					if (!woke) {
						await sendMagicPacket(mac, k?.ip);
						woke = true;
					}
				}
				const why = st ? describe(h, st).replace(/^[^:]+: not available: /, "") : "waking it up";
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
			signal?.removeEventListener("abort", onAbort);
			stop.abort(); // closes the dialog if it's still open
			await dialog;
		}
	}

	async function control(h: HostConfig, path: string, body: object): Promise<string> {
		if (!h.password)
			return `no control password for ${h.name}: set GPU_YIELD_PASSWORD (or "password" in gpu-yield.json) to the one from: gpu-yield config control_password -`;
		try {
			const r = await getJson(`http://${h.host}:${h.statusPort}${path}`, 10_000, {
				method: "POST",
				headers: { "Content-Type": "application/json", "X-GPU-Yield-Password": encodeURIComponent(h.password) },
				body: JSON.stringify(body),
			});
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
	});

	pi.on("model_select", async (_event, ctx) => {
		const h = hostFor(ctx);
		if (!h) {
			if (ctx.hasUI) ctx.ui.setStatus(STATUS_KEY, undefined);
			return;
		}
		showStatus(ctx, h, await refresh(h));
	});

	// Typing something new cancels a pending carry-on: the user has moved on.
	pi.on("input", async (event) => {
		if (event.source !== "extension") resumeWatch?.abort();
	});

	// Before each run: make sure the PC can answer, waiting through a game if needed.
	pi.on("before_agent_start", async (_event, ctx) => {
		const h = hostFor(ctx);
		if (!h) return;
		const st = await refresh(h);
		showStatus(ctx, h, st);
		const k = known[h.name];
		if (k?.caps && !k.caps.includes("tools") && warnedNoTools !== `${h.name}/${k.model}`) {
			// Ollama refuses any request with tools for such a model, and pi always sends them.
			warnedNoTools = `${h.name}/${k.model}`;
			say(ctx, `${k.model ?? "The model"} on ${h.name} can't use tools, which pi needs; Ollama will refuse. Pick a model with tool support in gpu-yield.`, "warning");
		}
		if (st?.ai_available) return;
		const got = await waitForAI(h, ctx, ctx.signal);
		if (got === "stopped") {
			skipResume = true;
			ctx.abort();
		} else if (got === "no") {
			// The request still goes out, so gpu-yield's own message says why it failed; it
			// isn't an interrupted task to carry on later.
			skipResume = true;
		}
	});

	// A game started during a run: pi retried for ~14 s and gave up. Wait for the AI in the
	// background, then carry on with the task.
	pi.on("agent_settled", async (event, ctx) => {
		const h = hostFor(ctx);
		// One-shot runs (pi -p, --mode json) end here anyway; nothing would carry on.
		const skip = skipResume;
		skipResume = false;
		if (!h || skip || event.aborted || !cfg.autoResume || ctx.mode === "print" || ctx.mode === "json") return;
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
		// gpu-yield's stand-in says "gpu_busy"; a PC going to sleep or off shows as a
		// connection failure.
		if (!/gpu_busy|\b503\b|connection error|ECONNREFUSED|ECONNRESET|fetch failed|ETIMEDOUT|EHOSTUNREACH|terminated/i.test(err)) return;
		if (resumes >= MAX_RESUMES) {
			say(ctx, `${h.name} keeps failing; not carrying on by itself again. Check /gpu-yield status, then ask again.`, "warning");
			return;
		}
		resumeWatch?.abort();
		const watch = new AbortController();
		resumeWatch = watch;
		say(ctx, `${h.name} became unavailable mid-task; the task carries on when it's back (type anything to cancel)`);
		background(async () => {
			const got = await waitForAI(h, ctx, watch.signal);
			if (!alive || watch.signal.aborted) return;
			resumeWatch = undefined;
			// Only when it was really away: if gpu-yield says the AI is fine but requests
			// still fail, carrying on would just fail again.
			if (got === "ready") {
				say(ctx, `${h.name} says its AI is available, but the request failed. Check /gpu-yield status, then ask again.`, "warning");
				return;
			}
			if (got === "back" && ctx.isIdle()) {
				resumes++;
				pi.sendUserMessage(RESUME_TEXT);
			}
		});
	});

	pi.on("session_shutdown", async () => {
		alive = false;
		resumeWatch?.abort();
	});

	pi.registerCommand("gpu-yield", {
		description: "gpu-yield: status | wake | resume | restart | refresh | cancel [pc]",
		getArgumentCompletions: (prefix: string) => {
			const words = ["status", "wake", "resume", "restart", "refresh", "cancel", ...cfg.hosts.map((h) => h.name)];
			const items = words.filter((w) => w.startsWith(prefix.split(" ").at(-1) ?? "")).map((w) => ({ value: w, label: w }));
			return items.length ? items : null;
		},
		handler: async (args: string, ctx) => {
			if (!cfg.hosts.length) {
				say(ctx, `No gpu-yield PCs set up. Add them to ${join(getAgentDir(), "gpu-yield.json")}, e.g. {"hosts": [{"name": "avignon", "host": "avignon.home"}]}, or set GPU_YIELD_HOST, then /reload`, "warning");
				return;
			}
			const [action = "status", which] = args.trim().split(/\s+/).filter(Boolean);
			const pick = (): HostConfig | undefined => {
				const h = which ? cfg.hosts.find((x) => x.name === which) : hostFor(ctx) ?? cfg.hosts[0];
				if (!h) say(ctx, `No gpu-yield PC named ${which}; known: ${cfg.hosts.map((x) => x.name).join(", ")}`, "warning");
				return h;
			};
			switch (action) {
				case "status":
				case "refresh": {
					const hosts = which ? [pick()].filter(Boolean) as HostConfig[] : cfg.hosts;
					const lines = await Promise.all(hosts.map(async (h) => describe(h, await refresh(h))));
					say(ctx, lines.join("\n"));
					const h = hostFor(ctx);
					if (h) showStatus(ctx, h, await refresh(h));
					return;
				}
				case "wake": {
					const h = pick();
					if (!h) return;
					const mac = h.mac || known[h.name]?.mac;
					if (!mac) {
						say(ctx, `${h.name}'s network card address isn't known yet: it's learned the first time the PC is reached while awake (or set "mac" in gpu-yield.json)`, "warning");
						return;
					}
					await sendMagicPacket(mac, known[h.name]?.ip);
					say(ctx, `Wake-up sent to ${h.name}`);
					const got = await waitForAI(h, ctx);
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
