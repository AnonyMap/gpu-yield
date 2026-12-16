# Changelog

`gpu-yield update` shows the entries between your version and the new one.

## 1.14.1 (2026-12-15)
Fixes from a review of 1.14.0.
- The inference gateway gives a client 60 seconds to send its request, not 20 minutes, and a long response is no longer cut off at 20 minutes. Gateway requests must use the selected model at its context and can't set keep_alive.
- A missing release signature is reported as such. Calibrate --apply refuses when the model has a preset. With idle unloading, a model killed for memory is still noticed. Fits are recorded again when Ollama doesn't report the context. A config error keeps answering apps on the LAN in the trusted profile.

## 1.14.0 (2026-12-14)
- Verify model placement before saving a fallback, serialize warmups, coordinate downloads and deletion, and recheck idle time before automatic installs.
- Added dashboard, explain and calibrate commands, per-model context presets, optional idle unloading and interrupted download recovery.
- Added loopback and restricted profiles, optional HTTPS, named inference clients, private status, control history and optional signed updates.
- Wake now exits nonzero when readiness cannot be confirmed unless --no-wait was requested.
- The standalone download is built from src/ with tools/build.py.

## 1.13.8 (2026-12-13)
Fixes from a review of 1.13.7's paused downloads and how they fit with the rest.

- **A wrong or outdated password on the status page counted twice while paused**, and a password changed on the PC was never forgotten by the browser: each visit while paused counted another failure, toward a lockout. The page now forgets a refused password and asks again.
- **A models folder set with `~` or a relative path** (`gpu-yield config env.OLLAMA_MODELS '~/ai-models'` with quotes, or written into the config file) went to the right place for downloads while paused but to a literal `~` folder for the AI, because systemd doesn't expand `~`. Both now use the same full path; the service is rewritten when gpu-yield restarts after the update. Models the AI already keeps in that literal `~` folder (inside your home folder) go on being used from there, so nothing is lost or downloaded again; `gpu-yield doctor` says how to move them.
- **Restarting the AI no longer waits for a download that runs in the private Ollama** (one started while paused, still going after Resume). It can't be cut off by that restart, so the page's Restart, `gpu-yield restart` and the automatic retry after running out of GPU memory go ahead. Watcher restarts (an update, a config change) still wait for it.
- **The page no longer shows "Can't reach the PC"** for a moment while the private Ollama is starting.
- **`gpu-yield status` says "paused by gpu-yield"** when it paused the AI itself (the Note says why), instead of "paused manually", and lists running downloads.
- **The private Ollama's output is kept** in `~/.local/state/gpu-yield/download-ollama.log`, for when it doesn't start.

## 1.13.7 (2026-12-13)
**Download models while the AI is paused.** Downloading, listing and deleting models used to need the AI running, so a pause (yours, or gpu-yield's own after a model that didn't fit) left you unable to fetch the smaller model that would fix it.

- **On the status page**, downloads, the model list and Delete now work while paused. gpu-yield starts a second, private copy of Ollama for them: it listens on this PC only, uses no GPU, shares the model folder, and runs under a 1 GB memory ceiling (where systemd allows one), first in line if RAM runs out, and stops with gpu-yield's service. The real Ollama stays stopped and the stand-in keeps answering apps on the network. "Download and use" chooses the model, which loads when you resume. The private copy is started only by a request with the control password, and stops 10 minutes after it was last used, when the AI is back on and its downloads are done, or at once when a game starts.
- **`gpu-yield model NAME`** works while paused the same way: it downloads the model and chooses it, and it loads (with the usual check that it fits) when you run `gpu-yield resume`. A game starting stops its download too.
- **A download cut off partway is reported as failed.** When Ollama stopped mid-download (a game starting, say), the download could be shown as finished. It now has to end with Ollama's own "success". Downloading it again soon continues where it stopped; Ollama clears unfinished downloads older than an hour when it starts.
- **gpu-yield's own pause keeps its reason across a watcher restart** (choosing a model, an update), instead of then saying "paused manually".
- Downloads still wait while a game runs or has just closed. With an Ollama that gpu-yield doesn't manage (`ollama_unit` changed), paused downloads are refused with that reason.

## 1.13.6 (2026-11-16)
Hardening from an independent audit of 1.13.5. Nothing was high severity, and nothing changes for users; the firewall rules apply the next time `gpu-yield firewall` or `setup` runs.

**Firewall**
- **The IPv6 limits now cover the status page's port too.** The rules that let only local IPv6 addresses reach an open port were added for the AI port alone. The status page isn't reachable over IPv6 today (it listens on IPv4 only), but a future version listening on IPv6 would have been reachable from the internet with no NAT in between. Every port that `gpu-yield firewall` opens now gets the same accept-local, reject-the-rest rules.

**Updates and installs**
- **Ollama downloads can't be redirected down to plain http.** The GitHub requests already refused a redirect from https to http; the package and checksum downloads now use the same rule, so no fetch made for an update can fall back to an unencrypted hop.
- **`GPU_YIELD_GITHUB_API` must be an https address.** The setting that points `update` at another source took plain http without complaint, sending every update fetch unencrypted. It's refused with a clear error now (loopback addresses are still allowed, for the tests).
- **A crash while writing a service file can't leave a half-written unit behind.** Unit files are swapped in atomically now, like the config and the script itself.

## 1.13.5 (2026-11-09)
Stability, bug and security fixes from an audit of the watcher's state handling, the setup, update and model flows, and game detection.

**Games always get the GPU**
- **A failed Ollama stop is retried.** If stopping Ollama failed when a game started (systemd slow or busy while the game loads), gpu-yield never tried again, and the game ran with the model still holding GPU memory. It now retries every few seconds. On the third failure it kills Ollama outright and stops the service, so systemd can't restart it during the game, and counts it stopped only once systemd confirms it.
- **A slow game-name lookup can't delay the stop.** The first time a game is seen, gpu-yield looks up its name in every Steam library folder. A library on a sleeping disk or an unreachable network share could hold up stopping Ollama, possibly indefinitely. The lookup now happens on the side: the game shows as "Steam AppId N" until its name arrives.
- **Ignoring a Steam app no longer hides other games.** Any ignored Steam app, such as Heroic added as a non-Steam shortcut and put on `ignore_appids`, switched off detection of Windows games outside Steam, so Heroic and Lutris games were missed. Now only games that count do that, and a Windows program is skipped only when Steam's Proton launch marks it with an AppId you listed (`STEAM_COMPAT_APP_ID`). Heroic and Lutris mark their own games differently, often with 0, so they still count.
- **Windows game launchers** (Battle.net, EA app, Ubisoft Connect, GOG Galaxy, Epic, Rockstar's service; generic names like `launcher.exe` aren't on the list, since a game can use them) don't count as games, so one left in the tray after a game doesn't keep the AI off.
- **Health checks that unload a model wait at most 5 seconds** for Ollama, so a stuck Ollama can't hold up game detection for a minute.

**Out-of-memory protection holds**
- **Restarting a stopped Ollama no longer undoes a give-up.** If Ollama was found stopped, after an out-of-memory kill or after a model that didn't fit was refused, gpu-yield restarted it and loaded the model straight away. That skipped the 5-minute wait and cancelled giving up on a model that keeps running out of memory, which could loop. Now Ollama is restarted without loading until the wait is over, and a second out-of-memory kill gives up as intended. A give-up also lasts through games, pauses and sleep, as its message says, until you change the model or context or run `gpu-yield restart`. If Ollama fails to start once, it's tried again within about 30 seconds.

**The fixed name for apps**
- **If gpu-yield can't save which model the fixed name points at** (a full disk, say), it no longer makes the copy. Before, the unrecorded copy looked like someone else's model from then on and was never repointed, so apps kept getting the old model. The record is also written atomically now.

**Setup, updates and models**
- **Updating Ollama keeps the AI running during the download.** `update --ollama`, setup's reinstall and automatic updates used to stop the AI before downloading, which can take minutes for ROCm, and for nothing if the download failed. Ollama is now downloaded and checked first, and the AI is stopped only to swap it in. An automatic update checks again before the swap that nothing is downloading, no app has used the AI in 15 minutes, and no model is loading.
- **Automatic updates wait for apps and downloads on this PC.** Only other machines used to count as using the AI, so an app on the same PC, or a `gpu-yield model` download, could be cut off by an automatic update. A connection from this PC that stays open counts now; gpu-yield's own checks don't.
- **Setup installs itself atomically**, and starts the watcher again if a later step fails. A full disk could leave a cut-off script that couldn't even run `rollback`, with the AI stopped.
- **`config` and `model` won't restart the watcher during a download or speed test** from the status page, which cut it off silently. They say so and change nothing, as `restart` already did.
- **`gpu-yield config env.OLLAMA_HOST` is refused.** gpu-yield sets it from the `port` setting, and changing it cut the watcher off from Ollama. One set earlier can still be removed with `gpu-yield config env.OLLAMA_HOST ""`.
- **A failed firewall step is reported.** If a `sudo` step failed, setup used to finish quietly without the rules, the IPv6 limit included. It now warns and says how to retry, and `gpu-yield firewall` exits with an error.
- **After an update, a watcher that's running but not set to start at boot** is restarted on the new version too.
- **`setup --model` checks the name before changing anything.** It used to save `--context` first and then say "nothing changed".
- **`gpu-yield restart` interrupted by a game or a pause** says so and exits normally, instead of reporting a failure.
- **With your own Ollama service and no `ollama` command,** `gpu-yield model` explains how to download the model instead of crashing.
- **Ctrl-C during an Ollama download** no longer leaves a half-unpacked copy behind, and `uninstall --purge` removes leftover copies too.

**Network**
- **The stand-in answers on IPv6 as well**, as Ollama does, so an app that reaches the PC over IPv6 during a game gets the 503 and its reason instead of a refused connection.

## 1.13.4 (2026-11-07)
Security and bug fixes from an audit of the status page, the parts that run on the PC, and glimmer-text. Nothing was high severity.

**Status page**
- **A website can no longer read the PC's details through your browser.** Through DNS rebinding, a website could get a browser to fetch the status page under a name the website controls and read the reply: the PC's name, network card address, games, models and events. The controls were already protected. Under a name that isn't the PC's own name or IP address, `/status` and the page now say only whether the AI can be used.
- **Password guessing from many addresses is contained.** A flood of guesses from over 1,000 addresses used to wipe every lockout. Now active lockouts are never forgotten. After 100 wrong passwords in 10 minutes across the whole network, new devices are refused for 10 minutes, while devices that gave the right password in the last day keep working. The lockout is logged in the recent events. Lockout events can't flood the recent-events list.
- **Opened under another name, status says so.** `gpu-yield status --host` shows only whether the AI is ready, and says to use the PC's IP address or its own name for details. `gpu-yield wake` explains why it doesn't know the network card address. The page hides the model line and the controls, instead of wrongly saying controls are off.
- **Absurdly nested JSON gets a 400.** It used to drop the connection and write a traceback to the log.
- **Deleting by Ollama's long name forms** (`library/qwen3:14b`, `registry.ollama.ai/library/...`) can't get round the check that protects the model in use and the fixed name for apps.

**On the PC**
- **Ollama's port is limited to local addresses on IPv6 too.** Ollama listens on IPv6 as well as IPv4. `gpu-yield firewall` used to limit only IPv4, and Fedora's desktop firewall lets high ports through. It now allows local IPv6 addresses (link-local and private) and refuses the rest. `doctor` flags a PC with internet-reachable IPv6 addresses (not private ones like `fd00::`) that doesn't have the rule yet. **Run `gpu-yield firewall` once** to add it.
- **Ollama downloads are checked against the checksums Ollama publishes.** Each download comes from one release, by version number, from GitHub. A package that doesn't match is refused and the working install is kept.
- **The GitHub token** (only used for private forks) is never carried by a redirect to another host, and a redirect from HTTPS down to plain HTTP is refused. It's no longer sent when checking Ollama's releases.
- **Ollama settings can't add lines to its service file.** `env.NAME` values with line breaks, and names that aren't valid environment variable names, are refused.
- **Passwords and tokens are only taken at a prompt** (`gpu-yield config control_password -`), not on the command line, where other users could see them while it runs and they'd stay in your shell history.
- **The install command in the README uses a private temporary folder.** Another user on the PC could plant a file at the old `/tmp/gpu-yield` path.

**glimmer-text**
- **It never overwrites or deletes a file it didn't download.** A file of yours with the build's name in the download folder used to be replaced, or reused and then deleted. It now stops with a message.
- **Planted links aren't followed when writing**, and the Modelfile is written in a private folder of its own.
- **Repo file names must be plain names.** Names with line breaks, escape codes or odd characters are left out, so they can't add lines to the Modelfile or write to your terminal.
- **Every download needs a checksum.** A file without one is refused. A resumed download must continue exactly where it stopped; if the server resumes in the wrong place, the partial file starts over. A partial download left by an older glimmer-text still carries on.
- **`remove` refuses gpu-yield's current model** with or without a `:latest` tag.
- **Problems writing to the download folder stop at once with the reason**, instead of being retried as network drops. A bad `--dir` is a message, not a traceback.
- **Retries:** the retry count starts over whenever the download makes progress, and retries after a server error are announced.

## 1.13.3 (2026-11-04)
Fixes from an audit of memory handling in gpu-yield, Ollama and the BC-250's kernel and driver.
- **Shared-memory chips: llama-server's prompt cache is capped.** The program Ollama runs each model in keeps finished conversations in ordinary RAM so it can resume them without re-reading, by default up to 8 GiB, plus up to 32 context snapshots per conversation. On a BC-250 that RAM is the GPU's memory too, with about 2 GB to spare once a 12 GB model is loaded, so hours of agent traffic could run the board low no matter what context apps asked for. gpu-yield now caps the cache at 512 MiB, which holds one Muse Glimmer conversation at 64K (about 7 KB a token), and keeps 4 snapshots. A saved conversation bigger than the cap is simply not kept, so models with bigger context memory get little cache. Switching between several long conversations may mean re-reading a prompt more often. Change it with `gpu-yield config env.LLAMA_ARG_CACHE_RAM N` (MiB); values llama-server can't read are refused, since they'd stop every model from loading.
- **Shared-memory chips: models load with direct I/O.** Ollama does this itself for integrated CUDA and ROCm GPUs, but not for Vulkan. Each reload no longer pushes the whole file through the page cache as well.
- **Fix: after giving up on a model that kept running out of memory, gpu-yield stopped checking what apps loaded,** including the fit and shared-memory checks, until the next restart, model change or game.
- **Out-of-memory messages are accurate when there is no RAM limit,** as on a BC-250. They used to say Ollama "went over its RAM limit (none set)" and point to `ollama_ram_limit`. They now say the PC ran out of memory, and what was using it.
- **When memory runs low with no load of gpu-yield's own to compare against,** the message says it can't tell whether the app's model is the cause, instead of clearing it. A load bigger than any model may take on the board is still blamed. gpu-yield now remembers the size of its last successful load of the current model and context, instead of forgetting it at every reload.
- `doctor` on a BC-250 notes TTM's pool of freed GPU memory. Linux counts it as in use until it's needed, by default up to half the memory, so free memory can read low after a model unloads. The note suggests `ttm.page_pool_size=262144`.
- Readings on shared-memory chips: "used by the GPU" no longer adds the fixed BIOS slice, which isn't part of the shared pool. The status page no longer repeats the same numbers as a separate RAM row. A BIOS slice over 512 MB now counts toward the model budget.
- Wording on shared-memory chips: `doctor` no longer says models that don't fit are "allowed with a warning", the model list tags oversized models "too big" instead of "> VRAM", and `glimmer-text` says such builds are refused instead of "would run from system RAM". `glimmer-text` counts a bigger BIOS slice like gpu-yield does.
- After gpu-yield gives up on a model, low memory and apps' oversized loads no longer quietly schedule it to load again.
- Blame on shared memory compares like with like: with nothing of gpu-yield's own to compare, an app's load is blamed only if it's bigger than the whole board can hold. gpu-yield's own model at a smaller context is never the cause, and its remembered size counts only for the same Ollama settings.
- "What's using memory" lists programs by their own memory, not memory-mapped files, so a mapped model file isn't counted twice.

## 1.13.2 (2026-11-04)
Fixes for a bug report from a BC-250: the AI was paused for hours, blaming an app's context that was *smaller* than gpu-yield's own.
- On a shared-memory chip, when memory runs low, an app's load is blamed only if it uses more memory than gpu-yield's own model and context, by Ollama's own figures. Those already passed the memory check, so a smaller context can't be the cause. Otherwise the model is still unloaded to keep the board from freezing, but nothing is blamed, the AI isn't paused, and gpu-yield tries again in 5 minutes.
- Low-memory messages now say what is using the memory: the GPU's share and the biggest programs.
- One low reading no longer counts: it takes two in a row, 15 s apart, unless memory is critically low (under about 0.4 GB).
- The pause notice says how to resume from another device (Resume on the status page, when controls are on), and that leaving the app's context unset works too.

## 1.13.1 (2026-11-03)
- Fix: on the BC-250 and other shared-memory chips, Ollama ran models entirely on the processor. These chips report themselves as integrated GPUs, and Ollama ignores those unless `OLLAMA_IGPU_ENABLE=1` is set. gpu-yield now sets it when the PC's only GPU is one of these, including APUs with a large BIOS graphics slice. It isn't set on PCs that also have a graphics card. Your own `env.OLLAMA_IGPU_ENABLE` setting still wins.
- `doctor` shows which GPUs Ollama found at its last start and how much memory it thinks each has free, from Ollama's own log, and flags an integrated GPU that Ollama ignored.
- When a model runs entirely on the processor, the advice now comes from Ollama's log. It no longer tells you to switch to Vulkan when you're already using it.

## 1.13.0 (2026-11-02)
- Shared-memory chips (the AMD BC-250 and most APUs, where the GPU borrows system memory) are handled properly. The status page, `status` and `doctor` show the shared pool and the GPU's use of it, instead of a tiny fixed slice. The model picker and restart reports measure against it. There's no "spilled to system RAM" warning, since that's how these chips work.
- A fit check for shared memory: a model whose file is bigger than the pool minus about 3 GB (about 12.5 GB on a 16 GB BC-250) is refused before it loads. One that leaves the rest of the PC less than 0.75 GB is unloaded. Either way, gpu-yield goes back to the last model that fit.
- On a BC-250: context storage defaults to 8 bits (q8_0), and `doctor` checks the board's known pitfalls: kernel versions, the GPU memory limit and BIOS split, IOMMU, GPU overrides, ROCm, Mesa, the clock governor, swap and zram, and persistent crash logs. It reports only; it never changes system settings.
- New, separate script `extras/glimmer-text`: lists the Muse Glimmer builds with a fit verdict for this PC, downloads only the text model (no image part) with resume and checksum verification, builds it in Ollama, and loads it through gpu-yield.

## 1.12.0 (2026-11-02)
- On ROCm, a model that doesn't fit entirely in the graphics card's memory is unloaded as soon as it loads, and gpu-yield goes back to the last model and context that fit, if that model is still downloaded, saying why in the recent events. Running part of a model from system RAM through ROCm stalled the driver and shut down the example PC twice. This covers model switches and context changes that make the model too big. `gpu-yield model` refuses such a model, and one that fails to load, without switching. `allow_partial_gpu = true` turns the check off; on Vulkan it only warns, as before.
- If an app loads a model or context that doesn't fit, it's unloaded once the app's request finishes, and gpu-yield reloads its own. If the app does it again, gpu-yield pauses the AI, and the stand-in and status page say why, until you fix the app and run `gpu-yield resume`.
- On ROCm, Ollama's service gets a RAM ceiling (`ollama_ram_limit`, a third of RAM by default), and it is always kept out of swap. If it goes over, Linux stops Ollama alone instead of the whole PC slowing to a crawl; gpu-yield says so, retries once, and stops reloading if it keeps happening. If RAM runs out anyway, Linux stops Ollama before Steam, Gaming Mode or a game.
- `doctor` shows both protections.

## 1.11.2 (2026-11-02)
- `gpu-yield model NAME` uses a model that's already on the PC as it is, instead of trying to download it again. That makes models you built yourself with `ollama create` (which exist on no server) work, such as a text-only copy of a model whose Hugging Face download includes a large image-understanding part.

## 1.11.1 (2026-11-02)
- Setup's model list now offers only models that fit at an agent's 64K context: `qwen3.5:9b` (recommended; about 10.5 GB, so it fits 12 GB cards), `gemma4:12b-it-qat` (needs a 16 GB card) and `qwen3.5:4b`. It flags a model too big for this PC's card. `gpt-oss:20b` is gone from the list: at 64K it nearly fills a 16 GB card, so loads could run out of memory, and it did poorly on real agent tasks. `qwen3.6:35b-a3b` is gone too: it doesn't fit a 16 GB card, and running it partly from system RAM on ROCm stalled the driver. Any model can still be chosen by name.
- The README explains why context, not download size, decides what fits, and which models to avoid on 16 GB cards.

## 1.11.0 (2026-11-02)
Fixes from a security audit, a bug review and a performance review.

Security:
- The stand-in that answers on Ollama's port during games could be made to use up the PC's memory by any device on the network. It now throws request bodies away as they arrive, and limits connections per device and how long each may take.
- Wrong control passwords lock out only the device guessing, for a minute, then two, four and so on up to an hour. Before, one device could keep everyone locked out.
- `gpu-yield config control_password -` asks for the password without showing it, or makes up a strong one, so it stays out of shell history and process lists. Error messages never print a password or token from the config.
- Websites can no longer read `/status` from your browser (it names the PC and its network card), and the page can't be shown inside another site.
- `status --host` and `wake` check what another PC sends back: size, shape and network card address, and they strip escape codes that could retitle your terminal, write to your clipboard or fake output.
- A request with an unexpected host name no longer runs a program on the PC each time.

Fixes:
- When gpu-yield started or resumed during a Windows game (Heroic, Lutris), it began loading the model for 5 seconds before noticing the game. Windows games now count at once whenever the AI isn't already running, or when they've been running a while.
- `setup --model NAME` saves the new model only once it has downloaded; a typo or failed download keeps the working one. Model names typed at setup are checked like everywhere else.
- Choosing the ROCm backend without its separate download kept Ollama on the CPU until a reinstall. Ollama stays on Vulkan until then, setup downloads ROCm when it's missing, and `doctor` says so.
- A config file error now also stops your own Ollama unit (if you use one), not just gpu-yield's.
- The automatic restart after running out of GPU memory could be skipped if the model or context was changed during a restart.
- `wake` waits until the AI is ready, not just the PC, and its exit code says whether it is.
- `status --host` and `wake` give a message instead of a Python error when something other than gpu-yield answers.
- The stand-in reads chunked request bodies too, so those clients get the 503 and its retry time instead of a dropped connection.
- `gpu-yield config` accepts values containing emoji.

Performance (about 70% less CPU time while a game runs):
- The status page and stand-in sleep until a connection arrives instead of waking twice a second.
- The status file is only rewritten when something besides memory readings changed.
- While a game runs, the watcher checks every 5 seconds instead of 2; a game ending only starts the cooldown anyway. Game starts are still caught within 2 seconds.
- Kernel threads, which make up about half the process list, are skipped after the first look.
- The watcher runs at a lower CPU priority than games.
- The status page stops polling while its browser tab is hidden.

## 1.10.0 (2026-10-31)
- Restart the AI: `gpu-yield restart` or the status page's *Restart the AI* button unloads the model, stops Ollama, waits until the GPU memory is actually free again, and reloads the model. It lists any other program still holding GPU memory, which is what a restart can't fix. It won't start while a download or speed test is running; the automatic one waits for it to finish.
- When a model fails to load because the GPU ran out of memory, gpu-yield restarts Ollama by itself once and tries again. If it still doesn't fit, it says which programs hold the memory and suggests a smaller context, instead of retrying the same failure.
- `gpu-yield doctor` lists the programs using GPU memory.

## 1.9.1 (2026-10-31)
Fixes from three independent reviews:
- Setup and `gpu-yield model` check settings before saving them. A bad value, such as `setup --context 64`, used to stay in the config and keep the AI off after the next restart. `model` refuses the fixed app name before downloading anything.
- A failed `setup --reinstall` no longer leaves the AI off until the next reboot.
- Port and context settings must be whole numbers: `port 11434.0` used to break the AI. A value out of range (such as `poll_seconds 0.01`) is refused instead of being saved.
- `gpu-yield config` can change a list written over several lines in the file, and keeps the file readable only by you.
- Automatic updates wait for status-page downloads and speed tests to finish, and "once a day" now counts time the PC spends asleep.
- `gpu-yield update` gives a message instead of a Python error when the connection drops mid-download.
- Status page: a website could reach the controls through your browser using a name like `<your-pc>.example.com`. Only the PC's own local names are accepted now.
- Status page: a few deliberately slow connections could keep it unreachable. Each request now has 15 seconds, and one device can have at most 6 connections open.
- Status page: a model chosen to switch to, or downloading with "use it" ticked, can no longer be deleted in the moment before the switch happens.
- Status page: the model list says why if it can't load, instead of showing "Loading…" forever. The "> VRAM" tag compares sizes in the same units. Times no longer show as "1h 60m".
- `wake` keeps waiting while a PC boots, instead of stopping at the first answer from a PC whose gpu-yield hasn't started yet.
- The fixed app name could get stuck on an old model if a game started at the moment it was being moved. Now it can't.
- An Ollama that takes more than a minute to start (after an update, or slow GPU setup) is no longer restarted over and over.
- A Windows game starting during the cooldown after another game counts at once, so the model doesn't start loading while it launches.
- Turning the status page off while gpu-yield was starting up could be missed.

## 1.9.0 (2026-10-31)
- The status page can be turned off: `gpu-yield config status_page false` (and `true` to bring it back). It takes effect within a few seconds without restarting the AI. `status --host` and `wake` from another PC say when they reach a PC whose page is off, instead of treating it as asleep.

## 1.8.0 (2026-10-31)
- A fixed model name for your apps: set your app's model to `gpu-yield` and it always gets whichever model is loaded, so switching models no longer means editing the app's settings. It's an Ollama copy of the model, so it takes no extra download or disk space. Change or turn it off with the `alias` setting. It never overwrites a model gpu-yield didn't create.
- Real memory readings: the status page, `status` and `doctor` show actual GPU memory and RAM use from the driver, including system RAM the driver has mapped for the GPU, instead of relying on Ollama's estimate.
- Speed test: a button on the status page (and `gpu-yield speed`) measures how fast the loaded model reads a long prompt and writes an answer, and keeps results so models can be compared. It asks first if the AI is in use, since a test replaces Ollama's cached conversation.
- Recent events: the status page and `status` list what happened lately, such as games starting (by program name), the AI coming back, model switches, downloads and errors.

## 1.7.1 (2026-10-31)
- The status page says which folder's drive the free space is for, and follows `OLLAMA_MODELS` if you've moved Ollama's model folder (it used to always measure the default `~/.ollama/models`).

## 1.7.0 (2026-10-31)
- The status page has controls: switch models, change the context length, download models by Ollama name or Hugging Face repo (or either site's URL) with live progress and cancel, delete models, and pause or resume the AI. Turn them on with `gpu-yield config control_password YOUR-PASSWORD` (at least 8 characters); without a password the page stays read-only. Ten wrong passwords in a minute lock the controls for the rest of that minute, and requests addressed to a name other than the PC's are refused.
- Wake on Wireless LAN: on Wi-Fi, `gpu-yield wol` checks whether the card can wake the PC and turns it on if so. `wake` also sends the wake-up signal directly to the PC's address, which some Wi-Fi routers need.
- The status page updates live instead of reloading every 5 seconds.

## 1.6.1 (2026-10-31)
- Fixed: the AI stopped for about a minute whenever Wine ran briefly for something that wasn't a game, such as Proton's `xalia.exe` helper or a Steam background task. A Windows program outside Steam now counts as a game only if it is using the GPU and keeps running for 5 seconds. Steam games are still detected instantly. If you turned `detect_wine` off because of this, you can turn it back on: `gpu-yield config detect_wine true`.

## 1.6.0 (2026-10-31)
- Status page for other computers: open `http://<this-pc>:11435` in a browser, or `gpu-yield status --host <this-pc>` from another PC running gpu-yield. JSON at `/status`. Open the port with `gpu-yield firewall`.
- Wake-on-LAN: `gpu-yield wol` turns it on for this PC; `gpu-yield wake <this-pc>` from another computer wakes it and waits until the AI is reachable.
- `gpu-yield config` lists settings; `gpu-yield config KEY VALUE` changes one, checks it, and applies it.
- New installs choose the GPU backend automatically (`backend = "auto"`): ROCm on GPUs ROCm supports, Vulkan otherwise. `doctor` warns when a GPU isn't supported by ROCm.
- Optional automatic updates: `gpu-yield config auto_update gpu-yield` (or `all` to include Ollama). Checked daily; installs only while no game is running and the AI hasn't been used for 15 minutes, and never reinstalls a version you rolled back from.
- `status` shows when the AI was last used.
- Config values that older versions accepted (numbers in quotes, a single AppId without brackets, a very short poll interval) are read with a warning instead of keeping the AI off.
- Tests run on GitHub for every change.

## 1.5.0 (2026-10-31)
- Ollama updates download next to the working install and only replace it once they run.
- Ollama can't keep the GPU if the watcher dies; a broken config keeps the AI off and tells clients why instead of crash-looping.
- The stand-in closes every connection, so clients reach Ollama as soon as it's back.
- Health checks every 15 s: reload a dropped model, restart a hung Ollama, note when a client loads a different model or context.
- `status` shows game names instead of AppIds.
- Faster game detection; status written to memory instead of disk.
- Test suite in `tests/`.

## 1.4.0 (2026-10-31)
- Setup asks which model to use instead of always installing gpt-oss:20b.
- `gpu-yield model` chooses or changes the model.

## 1.3.0 (2026-10-31)
- Windows games started outside Steam (Heroic, Lutris) are detected through Wine.

## 1.2.0 (2026-10-30)
- `gpu-yield update --file PATH` installs a local copy.

## 1.1.0 (2026-10-30)
- `gpu-yield update` and `gpu-yield rollback`.

## 1.0.0 (2026-10-30)
- First release: stops Ollama while a Steam game runs and reloads the model afterwards, with a 503 stand-in for clients.
