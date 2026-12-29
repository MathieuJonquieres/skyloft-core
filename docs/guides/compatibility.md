# Compatibility policy

What a module author can rely on, and how the core says no when it must. Every rule
here is enforced by `tests/test_compat.py`, `tests/test_sdk_surface.py` and
`tests/test_contracts_versioned.py`.

## Three version numbers

| Number | Where | Meaning |
|---|---|---|
| SDK version | `skyloft.SDK_VERSION`, `sdk = "^1.0"` in `module.toml` | the Python and JavaScript surface a module imports |
| Module API major | `api = "1"` in `module.toml` | the manifest format and the module lifecycle |
| Contract version | `"devices.inventory@^1.0"` in `[provides]` / `[requires]` | one contract's protocol and DTOs |

## Rules

1. **Minors are additive.** A minor release adds names, optional parameters, optional DTO
   fields or contract members. It never removes, renames or changes the meaning of what
   exists. A breaking change is a major release.
2. **The SDK range is checked at load and at install.** A module declares a caret range
   (`^1.0` = `>=1.0,<2.0`). Outside it, the module is marked `failed` and the core keeps
   serving. The error names the side to upgrade:
   - `requires SDK ^1.4 but this core provides 1.2.0` → upgrade Skyloft;
   - `requires SDK ^1.0 but this core provides 2.0.0` → install a release of the module
     made for `^2.0`.
   `skyloft module lint` also refuses a range with no upper bound. A module that needs a
   given core, not only its SDK, adds `[requires] skyloft = "^1.2"`, checked the same way.
3. **The core loads module API N and N-1.** A core with API v2 loads v2 and v1 modules,
   warning on v1 (`skyloft module list` shows it). API v3 drops v1. A module newer than the
   core is refused with "upgrade Skyloft".
4. **Deprecation lasts one minor at least.** A deprecated SDK name keeps working, warns
   with its replacement and the removal version, and goes away at the next major only.
   Deprecated names leave `__all__` at once, so new code cannot pick them up.
5. **Contracts follow the same caret rule.** A consumer's range must admit the provider's
   version, or the consumer fails alone with both sides named.
6. **Upgrades can be undone.** See [upgrading](upgrade.md): a schema change takes a
   snapshot first, and the previous version restores it.
