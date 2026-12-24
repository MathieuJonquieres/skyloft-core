# Contributing to Skyloft

Skyloft is a small core plus installable modules. Most new features belong in a
**module**, not here: see the [authoring guide](docs/guides/authoring.md). The core
changes only for a security issue, a correctness bug, a performance regression, a new
contract or a deprecation ([ADR-015](docs/adr/ADR-015-core-first-and-sdk-freeze.md)).

## Set up

```sh
uv sync --extra dev
uv run skyloft serve            # http://127.0.0.1:8000
```

## Before you open a pull request

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run python scripts/plan_status.py --check
uv run python scripts/hash_assets.py --check     # after editing skyloft/web/assets
uv run python scripts/sdk_reference.py --check   # after touching the SDK
uv run python scripts/scan_personal_data.py
```

The CI runs the same, plus a dependency audit and a container build.

## Rules

- English for code, docs and commit messages.
- A behaviour without a test is not done. Errors say `path: field: message` and give a
  `hint:` line, never a bare traceback.
- The SDK (`skyloft.sdk`, `@skyloft/sdk`) is frozen: adding a name is a minor release,
  removing or changing one is a major ([compatibility policy](docs/guides/compatibility.md)).
- Modules never import other modules; they use contracts.
- A module failure never takes the core down.
- No personal data in the repository: no real addresses, host names, user names or
  secrets. Docs use `192.0.2.x`, `example.org` and `<user>`.
- Commits: `exec(Pxx-yy): …` for a plan step (`docs/plan/`), otherwise `feat(core): …`,
  `fix(core): …` or `docs: …`.

## Security

Report a vulnerability privately through the repository's security advisories, not in a
public issue. The [threat model](docs/security/threat-model.md) lists what the core
defends and the limits it accepts.
