# Building and checking gpu-yield

The downloadable `gpu-yield` is generated and checked into Git so the existing single-file installer, updater and offline installation keep working. Edit the source files under `src/`. The builder compiles each Python unit separately, joins them in the explicit order in `tools/build.py`, then compiles the result before writing. They share one runtime namespace. They are source units for the build, so don't import them separately. No bundler or third-party runtime package is needed.

| Source | Responsibility |
|---|---|
| core, config, detection | Version, defaults, config validation, machine and game discovery |
| ollama, downloads, memory, benchmarks | Managed service, private pull helper, placement and calibration |
| standin, page, network | Game responses, HTML and controls, TLS and remote inference |
| warmup, health, controls, transfers | Watcher mixins for model loading, polling, API actions and downloads |
| watcher | State machine, scheduling, service lifecycle and snapshots |
| commands, remote, diagnostics, setup, updates, cli | Local and remote commands, installation and argument parsing |

## Checks

From the repository root, run the following after editing.

```bash
python3 tools/build.py
python3 tools/build.py --check
python3 gpu-yield --version
python3 -B tests/test_management.py
node tests/pi/offline.mjs
python3 tests/run_tests.py
python3 tests/pi/run_pi_tests.py
```

The offline checks use temporary homes and mock services. Install OpenSSL for the release verification tests and Node 22.13+ for the offline extension tests. The full suite also requires loopback sockets, Python 3.11+, zstd and a Linux environment. The pi end-to-end runner needs pi on PATH or PI_BIN. Run the strict TypeScript check in the [CI workflow](../.github/workflows/tests.yml). Include the regenerated executable with source changes. A stale artifact fails CI.

For a release, also check the dashboard on a second PC, trigger a game during a download, close it and confirm recovery after cooldown. Check a real inference client with the selected profile and verify that a game frees the hardware. Mock tests cannot establish GPU or Wake-on-LAN behavior.

## Release signatures

Signing is optional. The project does not include a private key or enable signature enforcement on existing installations. Use an independently trusted public key. An initial download needs a separate trust check before running it.

A maintainer with an OpenSSL RSA signing key stored outside the checkout can prepare the artifact as follows.

```bash
python3 tools/build.py --check
python3 tools/sign.py /path/to/release-private.pem
openssl dgst -sha256 -verify /path/to/release-public.pem -signature gpu-yield.sig gpu-yield
```

Publish the exact bytes of `gpu-yield` and its binary `gpu-yield.sig` side by side in the configured release branch. Regenerate the signature whenever the script changes. Distribute the matching public key independently. Never commit the private key.

On a client, set `update_public_key` to the local PEM public key path. Use `gpu-yield update --check` to verify that the configured repository publishes the pair. Automatic and manual downloads require a valid signature before running the candidate's version check. For `update --file PATH`, place the signature at `PATH.sig`. Missing signatures, missing OpenSSL or a verification failure stop installation. Local rollback still uses the saved previous executable. Ollama updates retain their independent checksum checks.
