# P09 — SDK and conformance

Goal: the public surface is final, documented, and proven sufficient by fixtures that
behave like real modules — before any real module exists.

### P09-01 ⬜ Final public SDK exports and reference (deps: P03-04, P05-06, P06-02, P07-05)
- **Do**: freeze `skyloft.sdk` and `@skyloft/sdk`, generated reference, deprecation notes.
- **Verify**: no core-internal import is reachable from the SDK; docs build.
- **Notes**: Anything not exported is private and may change.

### P09-02 ⬜ Contract protocols, DTOs and error models (deps: P09-01)
- **Do**: all contracts from the inventory, versioned, with caller-aware fields.
- **Verify**: a consumer on `^1.0` refuses a `2.0` provider with a clear message.
- **Notes**: New capability later = new contract, never a semantic change.

### P09-03 ⬜ Conformance kit and fixtures (deps: P09-02, P05-04, P07-01)
- **Do**: fake devices/ai/chat/container/crash modules; happy path, down, timeout, partial.
- **Verify**: every contract and lifecycle transition runs in CI.
- **Notes**: Fixtures live in `tests/fixtures/`, never ship.

### P09-04 ⬜ `module new` and template repository (deps: P09-03, P08-05)
- **Do**: scaffold manifest, backend, UI, tests, CI, README, signing.
- **Verify**: scaffold → build → pack → install on a clean instance.
- **Notes**: Two examples: minimal and tab+job.

### P09-05 ⬜ `module lint` (deps: P09-04)
- **Do**: manifest, SDK range, unknown contracts, bundled React, forbidden imports, size.
- **Verify**: each violation has a test and an actionable message.
- **Notes**: Runs in the template CI and before install.

### P09-06 ⬜ Authoring guide (deps: P09-04, P09-05)
- **Do**: one document from empty folder to signed release, including the no-user
  constraint and public routes.
- **Verify**: an outside author follows it and succeeds without asking a question.
- **Notes**: This is the acceptance test for the whole SDK.
