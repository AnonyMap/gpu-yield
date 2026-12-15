# gpu-yield for pi: changelog

## 1.2.0 (unreleased)
- Connect to the restricted inference gateway over HTTPS with a per-host token.
- Support separate status HTTPS and show when an idle model loads on demand.

## 1.1.0 (2026-12-13)
- A game starting mid-task stops the request at gpu-yield's first "busy" answer, instead of after pi's three retries (about 14 seconds and three wasted requests); the task carries on when the AI is back, as before. One-shot runs (`pi -p`) still show gpu-yield's message.
- The footer is checked again every minute while pi is idle, so it follows games starting and ending.
- When gpu-yield paused the AI itself (a model that didn't fit, say), the warning gives gpu-yield's reason.

## 1.0.0 (2026-12-12)
First version.

- Each gpu-yield PC is a pi provider, `gpu-yield-<name>`, with the model's context length, thinking, image and tool abilities read from the PC and kept up to date when the model changes.
- Ollama's output limit (`max_tokens`) is used, a reasoning level is sent only to a model that can think, and thinking off is passed on as `none`.
- Waits for the AI before a request (game, cooldown, model loading), with a "Stop waiting" choice; wakes a sleeping PC on the same network.
- Carries on with a task that a game interrupted, once the AI is back.
- `/gpu-yield status | wake | resume | restart | refresh | cancel`, and the PC's state in the footer.
