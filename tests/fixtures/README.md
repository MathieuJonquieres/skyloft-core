# Test fixtures

Modules that behave like real ones, used by the conformance tests. They never ship and
are never installed outside a test (P09-03).

| Module | Provides | Requires | Behaviour |
|---|---|---|---|
| `fake-devices` | `devices.inventory@1.0` | — | `FAKE_DEVICES_MODE`: `happy`, `down`, `timeout`, `partial` |
| `fake-ai` | `ai.inference@1.0` | `devices.inventory@^1.0` | one model per reachable machine; degrades on timeout |
| `fake-chat` | — | `ai.inference@^1.0` | asks the model, returns the answer |
| `crash` | — | — | `register()` raises: the module fails, the core keeps serving |
| `container-fake` | — | — | `runtime = "container"`: unsupported until P08-07 |
