# 22: Groups: one run, one publishing transaction

**Blocked by:** 12, 15, 21, 24

**Status:** wontfix

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 51, 61, 62, 71 to 74 and 76, the point "Run", testing decision 14 without the one moment of the source.

## Acceptance criteria

- [ ] Testing decision 14 passes: the polling reader never sees one table without the other's matching rows, both carry one `_loaded_at`, a failing table keeps both mirrors and both logs and both reasons read as specified.
- [ ] The safety limits are checked per table; `max_seconds` bounds the group's run; pruning (ticket 12) and the notification (ticket 15) happen per table in the one transaction.
- [ ] The worker's lines, `status` and `runs` keep their shape: one line and one row per table.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Left out of 0.6.0 by the owner on 2026-12-02: as long as only a `postgres` source can give one moment and every other group promises no more than one `_loaded_at`, the risk that a user reads more into `group` than it gives is too high. What was found stays in ticket 19 (`experiments/11_groups.py`).
