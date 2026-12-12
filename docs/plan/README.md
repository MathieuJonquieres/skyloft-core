# Plan — how to use this folder

Single entry point for the build. **The core is finished before the first feature
module** ([ADR-015](../adr/ADR-015-core-first-and-sdk-freeze.md)): parts P01–P10, then
P20. The gate for 1.0 is [core-completeness.md](../planning/core-completeness.md).

## Files

| File | Content |
|---|---|
| [STATUS.md](STATUS.md) | Generated overview: one line per part, next actionable steps |
| `P01` … `P10` | Core track, one part per domain |
| `P20-module-track.md` | Every module after 1.0, one step per module |
| [JOURNAL.md](JOURNAL.md) | Long details, per step, so part files stay short |

## Conventions

- **Part**: `Pxx`, one domain, one file. `P01` specifications, `P02` runtime, `P03` shell,
  `P04` data, `P05` events, `P06` settings, `P07` HTTP, `P08` lifecycle, `P09` SDK,
  `P10` freeze, `P20` modules.
- **Step**: `Pxx-yy`. Numbers never change. Abandoned = ⏭️, never reused. A new step takes
  the next free number.
- **Heading** (the only line a script reads):

  ```text
  ### P04-02 ⬜ Encrypted secret store (deps: P04-01)
  ```

- **Status**: ⬜ todo · 🔄 in progress · ✅ done and verified · ⛔ blocked · ⏭️ dropped.
- **Dependencies**: exact step ids after `deps:`, `—` when none. A step starts only when
  all its dependencies are ✅. No cycles.
- **Body**: `Do`, `Verify`, `Notes` — three lines maximum. Anything longer goes to the
  journal under `## Pxx-yy`.

## Resume protocol (token saving)

1. Read [STATUS.md](STATUS.md) only. It lists the parts and the next actionable steps.
2. Pick the step, `grep -n "### Pxx-yy" docs/plan/`, then read **that section only**
   (under 10 lines).
3. Read a dependency's section only if it is not ✅ or if the step builds on its result.
4. Never re-read a whole part file, the roadmap or an ADR unless the step cites it.
5. After work: update the status in the heading, keep notes ≤ 2 lines, put the detail in
   the journal, run `uv run python scripts/plan_status.py`, commit `exec(Pxx-yy): …`.

## Dependency example

`P09-03` depends on `P09-02`, `P05-04`, `P07-01`: the conformance kit needs the contracts
defined, the job queue and streaming to exist. It cannot start before those three are ✅.
