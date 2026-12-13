# gpu-yield for pi: changelog

## 1.0.0 (2026-12-12)
First version.

- Each gpu-yield PC is a pi provider, `gpu-yield-<name>`, with the model's context length, thinking, image and tool abilities read from the PC and kept up to date when the model changes.
- Ollama's output limit (`max_tokens`) is used, a reasoning level is sent only to a model that can think, and thinking off is passed on as `none`.
- Waits for the AI before a request (game, cooldown, model loading), with a "Stop waiting" choice; wakes a sleeping PC on the same network.
- Carries on with a task that a game interrupted, once the AI is back.
- `/gpu-yield status | wake | resume | restart | refresh | cancel`, and the PC's state in the footer.
