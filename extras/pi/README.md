# gpu-yield for pi

An extension for the [pi coding agent](https://github.com/earendil-works/pi) that uses a gaming PC running gpu-yield as a model provider, and deals with the PC's AI coming and going.

## Why pi needs an extension

pi can talk to Ollama as a plain OpenAI-compatible provider, and a simple request works that way. Four things go wrong with gpu-yield in particular:

1. **Thinking.** gpu-yield's fixed model name `gpu-yield` points at whichever model is loaded. When pi is told the model can think, it sends a reasoning level, and Ollama refuses the whole request if the loaded model can't think. When pi is told it can't, a model that does think can't be controlled, not even switched off. The extension asks Ollama what the loaded model can do (thinking, images, tools) and keeps pi's entry in step when you switch models.
2. **Context length.** pi has to know how much conversation fits, or its automatic compaction comes too late and Ollama silently drops the start of the conversation. The extension reads gpu-yield's `context_length` from the status page, so you don't set it by hand.
3. **Output limit.** pi sends its limit as `max_completion_tokens`, which Ollama ignores. The extension uses `max_tokens`.
4. **Games.** While a game runs, gpu-yield answers with "busy, try again in 2 minutes", but pi gives up after about 14 seconds of retries. The extension waits for the AI instead: before a request (through the game, the cooldown and the model loading, with a "Stop waiting" choice, and waking a sleeping PC), and after a game interrupts a task partway, when it stops the request at gpu-yield's first "busy" (rather than after pi's retries) and carries on with the task once the AI is back.

pi's built-in llama.cpp support doesn't fit here: it manages its own `llama serve` server and would fight gpu-yield over the GPU.

## Install

On the computer where you run pi (not necessarily the gaming PC):

```bash
pi install git:github.com/AnonyMap/gpu-yield
```

That installs only this extension; gpu-yield itself stays on the gaming PC. `pi update --extensions` updates it (plain `pi update` updates pi itself).

Then tell it where your PCs are, in `~/.pi/agent/gpu-yield.json`:

```json
{
  "hosts": [
    { "name": "gaming-pc", "host": "gaming-pc.local" },
    { "name": "spare-board", "host": "spare-board.local" }
  ]
}
```

For one PC, setting `GPU_YIELD_HOST=gaming-pc.local` works instead of the file.

Run `pi`, pick the model with `/model` (each PC is a provider named `gpu-yield-<name>`, its model `gpu-yield`), or start with `pi --model gpu-yield-gaming-pc/gpu-yield`.

## Settings

All optional except `hosts`:

| Setting | Default | What it does |
|---|---|---|
| `hosts[].name` | first part of `host` | Name shown in pi; the provider is `gpu-yield-<name>`. |
| `hosts[].host` | | The PC's name or address. A `.local` name may not resolve while the PC sleeps; the extension remembers the address it last resolved to. |
| `hosts[].token` | none | Inference token or environment reference. Enables HTTPS for both ports and defaults inference to 11436. |
| `hosts[].statusTls` | false | Use HTTPS for the status page and controls. |
| `hosts[].tls` | false | Use HTTPS for inference. |
| `hosts[].port` | 11434 | gpu-yield's AI port. |
| `hosts[].statusPort` | 11435 | gpu-yield's status page port. |
| `hosts[].password` | `GPU_YIELD_PASSWORD` | The status page's control password, for `/gpu-yield resume` and `restart`. `"$NAME"` reads it from an environment variable. |
| `hosts[].mac` | learned | The PC's network card address, for waking it. Learned from the status page the first time the PC is reached. |
| `waitMinutes` | 30 | How long to wait for the AI before giving up. |
| `autoResume` | true | Carry on with a task a game interrupted, once the AI is back. |
| `wake` | true | Wake a sleeping PC when you send it a request. Only from a computer on the PC's own network. |
| `maxTokens` | 8192 | Longest reply, capped at a quarter of the context. |

What the extension last saw of each PC (model, context, abilities, network address) is kept in `~/.pi/agent/gpu-yield-cache.json`, so pi starts with the right details even while the PC is asleep or gaming.

## Restricted access

For a [restricted host](../../docs/operations.md#network-profiles), store its token in the pi process environment and reference it in `~/.pi/agent/gpu-yield.json`.

```json
{"hosts":[{"host":"gaming-pc.local","name":"gaming-pc","token":"$GAMING_PC_TOKEN"}]}
```

Use a hostname covered by the certificate. For a private CA, start pi with `NODE_EXTRA_CA_CERTS` pointing to its PEM certificate. Reload pi after configuration changes and restart it after changing environment variables. The status page still has its own optional control password. If only the status page uses TLS, set `statusTls` alone.

The footer shows when an idle model will load on demand. A private status display hides the context, model and MAC, so automatic discovery is limited. Keep the fixed name enabled and provide the MAC manually if you need Wake-on-LAN.

## Using it

The footer shows the PC behind the current model: ready (with its model and context), or why not. It's checked again every minute while pi is idle, so a game starting or ending shows up without sending anything.

`/gpu-yield` commands, each optionally followed by a PC's name (default: the current model's PC):

- `status` – every PC's state
- `wake` – send a wake-up and wait for the AI
- `resume` – resume a paused AI (needs the control password)
- `restart` – restart the AI (needs the control password)
- `refresh` – read the model details again
- `cancel` – don't carry on an interrupted task

When a game interrupts a task, the request stops at once (shown as aborted in pi), the footer says the task carries on when the AI is back, and you can keep using pi meanwhile. Sending anything else, switching model, moving elsewhere in the session or `/gpu-yield cancel` cancels the carry-on. It doesn't wake a PC that went to sleep mid-task (that was likely on purpose), and it stops carrying on after three tries in a row that fail.

While a request waits for the AI to come back, the "Stop waiting" dialog (or Escape) is the way to cancel it. RPC clients get it as a `select` request to answer.

## Good to know

- **The model needs tool support.** pi always sends its tools (read, write, edit, bash), and Ollama refuses a request with tools for a model that has none. The extension warns when the loaded model can't use tools. Models imported from a single file, such as `glimmer-text`'s builds, get their chat format guessed by Ollama, and tool support depends on that guess; check with `ollama show <model>` under Capabilities.
- **gpu-yield's fixed name** (the `alias` setting, on by default) keeps pi's model name the same whatever the PC runs. With it off, pi's model name is the model itself, and the extension switches pi to the new name before each request when the PC changes model.
- **After switching to a model that thinks**, pi's thinking level may start at "off" in a session that began with a model that doesn't. Set it with Shift+Tab or `/thinking`. With thinking off, the extension tells Ollama so (`reasoning_effort: "none"`); a model that can't stop thinking may refuse that, and then a level other than off works.
- **From another computer**, gpu-yield's AI and status ports have to be open on the PC (`gpu-yield firewall`). With only the AI port open, or the status page turned off, the extension still waits through games (gpu-yield's stand-in answers on the AI port) and reads the model's abilities, but can't read the context length, tell a game from a pause as precisely, or learn the address needed to wake the PC. If you reach the PC by a name that isn't its own (a DNS alias, say), gpu-yield shows only whether the AI is available under that name; the extension then asks by IP address for the details.
- **One-shot runs** (`pi -p`) wait for a game to end before starting, but don't carry on a task that a game interrupts, since pi exits when the run ends.

## Tests

Run `node tests/pi/offline.mjs` from the repository root with Node 22.13+ for the offline provider and token checks.

`tests/pi/run_pi_tests.py` runs the real pi against a simulated gpu-yield PC: the request's shape, thinking models and thinking off, waiting through a game, pauses, waking, the restricted status under another name, a closed status page, model names changing, carrying on after a game (and not after switching model), stopping the wait, and the commands. The waking test sends a wake-up packet for a made-up network card on the local network.

```bash
npm install --prefix /tmp/pi @earendil-works/pi-coding-agent
PI_BIN=/tmp/pi/node_modules/.bin/pi python3 tests/pi/run_pi_tests.py
```
