# Running gpu-yield on one or more PCs

All the new settings are optional. Existing installations keep direct LAN access, permanent model residency and manual download recovery. Start with `gpu-yield status` and `gpu-yield doctor` on the gaming PC.

Use `gpu-yield config KEY VALUE` for a single setting. For tables or several related settings, edit `~/.config/gpu-yield/config.toml`. Put ordinary settings above the first table header, change existing keys in place, and put new tables at the end. Run `gpu-yield doctor` to check the file. When the machine is idle, run `systemctl --user restart gpu-yield` to apply hand edits. A restart interrupts inference and downloads.

## Several computers

Run these on the machine you want to use for monitoring. Substitute your own resolvable names.

```bash
gpu-yield status --host gaming-pc.local
gpu-yield status --host https://spare.local:11435
gpu-yield dashboard
gpu-yield dashboard --watch gaming-pc.local https://spare.local:11435
gpu-yield dashboard --wake gaming-pc.local
```

With no list, the terminal dashboard reads hosts remembered by the remote status command. It displays the model, GPU memory in GiB when available, and a management URL. Watch mode repeats every five seconds after the last refresh. An unreachable machine could be asleep, disconnected or have its status page turned off.

To show PCs together in a browser, add this top-level setting on the machine whose page you use.

```toml
dashboard_hosts = ["gaming-pc.local", "https://spare.local:11435"]
```

The watcher reads only those configured status endpoints, up to 16. A background worker waits 15 seconds between passes. Anyone with access to this page can see the summaries. **Manage** opens the other machine's page, where its own password applies. **Wake** appears for unreachable hosts after you unlock controls. First run `gpu-yield status --host HOST` on the monitoring machine while the other PC is awake to remember its MAC. A peer with private status won't supply a MAC.

### Wake exit codes

| Code | Meaning |
|---|---|
| 0 | Status confirms AI availability, including on-demand loading |
| 1 | AI unavailable, bad arguments or missing wake information |
| 2 | No response after sending a wake packet and waiting |
| 3 | Host refused status, or a MAC alone gave no address to check |

Use `gpu-yield wake gaming-pc.local && my-script` when the next command requires the AI. Use `--no-wait` for packet delivery only. A MAC-only invocation still sends the packet. A zero exit with `--no-wait` makes no readiness guarantee.

## Models and calibration

Run `gpu-yield calibrate` with the desired model fully loaded after two minutes of inactivity. Keep other clients idle. The benchmark changes Ollama's prompt cache. It measures token rates at 4096, 8192, 16384, 32768 and 65536 tokens up to the current verified context, ending at the original size. It skips larger sizes and stops on a game, changed selection or unconfirmed placement. It needs Ollama to report the loaded context and full GPU placement.

The recommendation is the largest tested context within 10% of the best generation rate. Results in `~/.local/state/gpu-yield/calibration/` are keyed by model, PCI device address, backend and reported VRAM. Rerun after hardware or model changes. With `--apply`, a changed recommendation updates the current context and restarts the watcher. If the model has a preset, `--apply` refuses: edit the preset instead. To restore a size each time you select a model, copy the printed preset to the config file.

```toml
[models."example:9b"]
context_length = 32768

[models."example:4b"]
context_length = 65536
```

Presets apply to model selection in setup, the CLI, the page and completed downloads marked for use. An explicit context in the same change wins. A model without a preset keeps the current context. The fallback uses the last verified combination. An ordinary restart keeps the active settings.

### Idle time and downloads

```bash
gpu-yield config idle_unload_minutes 30
gpu-yield config resume_downloads true
```

Managed Ollama releases idle models after the configured time. Clients can override Ollama's keep-alive per request. The watcher accepts an empty server after a successful load in this mode. The next request pays the loading cost. Set the timeout to 0 to keep the model resident.

With recovery enabled, the watcher saves page download names and their switch-on-completion flags in `~/.local/state/gpu-yield/pending.json`. It retries after a game, pause or watcher restart when AI service resumes and is idle. Ollama determines how much partial data it can reuse. Cancel on the page to remove a queued download. Ordinary download failures still need manual retry. Disabling recovery clears the saved queue on watcher startup. CLI model pulls are separate.

### Explaining a pause

Run `gpu-yield explain` on the gaming PC. Compare the recorded watcher state with a fresh scan of process IDs, ages and detection sources. A Wine candidate can appear during the five-second confirmation period. A manual pause takes priority over the cooldown. Check `gpu-yield status` for recent errors and `journalctl --user -u gpu-yield` for older entries.

## Network profiles

| Profile | Managed Ollama and game stand-in | Status page | Remote inference |
|---|---|---|---|
| `local` | IPv4 loopback | Loopback | Disabled |
| `trusted` (default) | All interfaces | IPv4 | Direct Ollama, normally HTTP 11434 |
| `restricted` | IPv4 loopback | IPv4 HTTPS | HTTPS gateway, normally 11436 |

Use `gpu-yield config network_profile local` for a single machine. Local and restricted profiles require managed Ollama and no custom OLLAMA_HOST. All LAN listeners depend on your firewall to limit access. The profile does not remove existing firewall rules. After changing ports, check the firewall and use `gpu-yield firewall` to open the current ports to your LAN if needed. Never forward the ports on your router.

### Permissions and privacy

- Anyone who can reach the page can monitor it. Leave `control_password` empty for read-only use. Set it with `gpu-yield config control_password -` to allow administration. Control dispatches record the operation, client address and response code in the event list and user journal.
- Set `private_status = true` to publish just availability, version, port and timing fields. This hides browser controls, model listings, client names, games, events and peer information. The local CLI still has details. Password-authenticated API operations remain available. Privacy mode does not restrict direct Ollama access.
- A restricted inference token only authorizes supported AI routes. Local applications still have direct access to Ollama over loopback. The status password and AI tokens serve different purposes.

### Restricted setup

1. Obtain a certificate chain and unencrypted private key in PEM format for the PC's hostname. Keep the key readable only by the service account. Install the issuing CA in each client's trust store. The same certificate is used for the gateway and page.
2. Generate one random token per application. This local command prints the client value and the digest to put on the server. Save the token privately and keep it out of the repository.

```bash
python3 - <<'PY'
import hashlib, secrets
token = secrets.token_urlsafe(32)
print("Client token", token)
print("Server digest", hashlib.sha256(token.encode()).hexdigest())
PY
```

3. Replace the example paths and digest below. Use a unique name and digest for each application.

```toml
network_profile = "restricted"
gateway_port = 11436
tls_cert = "~/.config/gpu-yield/server-chain.pem"
tls_key = "~/.config/gpu-yield/server-key.pem"

[clients]
pi = "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS"
```

4. Run the checks and restart described above. Open `https://gaming-pc.local:11435/` and use `https://gaming-pc.local:11436/v1` as the application base URL. Set the application's API key to the original client token. See the [pi instructions](../extras/pi/README.md#restricted-access). Remove a client entry and restart to revoke it. Keep at least one configured client in restricted mode.
5. If the listener fails, check certificate paths, key permissions, port availability and the watcher journal. Fix the configuration and restart. There is no automatic fallback to cleartext. To return to local-only use, set the profile to `local` and clear both TLS paths together.

For HTTPS on just the page, set the two TLS paths in the trusted profile. Direct Ollama remains HTTP. Use an explicit HTTPS URL with remote commands.

### Gateway limits

The gateway forwards fixed-length JSON requests up to 16 MiB, including streaming responses. A client has 60 seconds to send its whole request; after that a response can stream for as long as it takes. AI requests must name the selected model or its alias. The gateway sets `num_ctx` to the configured context and drops `keep_alive`, so a client can't load something that doesn't fit or keep it loaded. GET supports `/api/version`, `/api/tags`, `/api/ps` and `/v1/models`. POST supports `/api/show`, `/api/chat`, `/api/generate`, `/api/embed`, `/v1/chat/completions`, `/v1/completions` and `/v1/embeddings`. Use the status page for model administration.

One remote inference runs at a time. Other requests wait in arrival order for up to two minutes. The page lists active and waiting client names. The gateway does not store prompt content. Local direct requests bypass this queue. Games still take priority and queued requests receive a retry response.
