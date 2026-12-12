# Plan journal

Long details live here, never in the step headings. One section per step, same id.

## P01-10

- Created the numbered tracker (`docs/plan/`), the generator
  (`scripts/plan_status.py`) and the consistency test.
- Encoded the user directive "finish the core before the modules" in ADR-015 and in the
  part order: P01–P10 are the core, P20 is the module track.
- Statuses are read from headings, so the overview is generated and cannot drift.

## P02-01 … P02-06

- Delivered as M1a: 36 tests, ruff clean, `skyloft serve` / `skyloft modules`.
- Error style is part of the spec: `path: field: message` plus a `hint:` line.
- `hello` ships as an SDK smoke test; it is not counted as a feature module.
