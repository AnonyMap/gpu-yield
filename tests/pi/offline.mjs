// Run the extension with an isolated agent directory, mock pi API and in-memory fetch.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const dir = mkdtempSync(join(tmpdir(), "gy-pi-"));
try {
    const code = stripTypeScriptTypes(readFileSync(new URL("../../extras/pi/gpu-yield.ts", import.meta.url), "utf8"))
        .replace('import { getAgentDir } from "@earendil-works/pi-coding-agent";',
                 "const getAgentDir = () => " + JSON.stringify(dir) + ";");
    const { default: extension } = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
    const hosts = [{ name: "test", host: "127.0.0.1", token: "$GY_TEST_TOKEN" },
                   { name: "original", host: "127.0.0.1" }];
    process.env.GY_TEST_TOKEN = "test-only";
    writeFileSync(join(dir, "gpu-yield.json"), JSON.stringify({ hosts }));
    const providers = {}, events = {}, requests = [];
    let command;
    extension({
        registerProvider: (key, provider) => providers[key] = provider,
        on: (event, handler) => events[event] = handler,
        registerCommand: (key, value) => command = value,
    });
    assert.equal(providers["gpu-yield-test"].baseUrl, "https://127.0.0.1:11436/v1");
    assert.equal(providers["gpu-yield-test"].apiKey, "test-only");
    assert.equal(providers["gpu-yield-original"].baseUrl, "http://127.0.0.1:11434/v1");
    globalThis.fetch = async (url, init) => {
        requests.push({ url, init });
        return Response.json(url.endsWith("/status") ?
            { state: "ai", ai_available: true, context_length: 8192, model_status: "idle (loads on request)" } :
            { capabilities: ["tools"] });
    };
    await events.session_start({}, { hasUI: false });
    const output = [];
    await command.handler("status test", { hasUI: true, ui: { notify: msg => output.push(msg) } });
    await events.session_shutdown();
    assert.match(output.join(" "), /idle \(loads on request\)/);
    assert.equal(providers["gpu-yield-test"].models[0].contextWindow, 8192);
    assert(requests.some(r => r.url === "https://127.0.0.1:11436/api/show" &&
        r.init.headers.Authorization === "Bearer test-only"));
    assert(requests.some(r => r.url === "https://127.0.0.1:11435/status"));
    assert(requests.filter(r => !r.url.includes(":11436/")).every(r => !r.init.headers?.Authorization));
    assert(!readFileSync(join(dir, "gpu-yield-cache.json"), "utf8").includes("test-only"));
    console.log("PASS  pi offline profiles, token routing, idle status and context refresh");
} finally {
    rmSync(dir, { recursive: true, force: true });
}
