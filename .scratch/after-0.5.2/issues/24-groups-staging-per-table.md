# 24: Groups: each table of a run has its own staging and diff tables

**Blocked by:** 10

**Status:** wontfix

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Cut out of ticket 22 after ticket 19 (see its `## Answer`, "how the tickets should be cut"). The temporary tables `_stage` and `_diff` have fixed names in `src/rowvioli/load.py`, so one run process can hold them for one table only. Give each table of a run its own, so that ticket 22 can stage and diff several tables on one control connection. A change of structure only: nothing a user or a consumer sees changes, and no test changes its meaning.

## Acceptance criteria

- [x] One run process could hold the staging and diff tables of two target tables at once (the names derive from the table; say how in a comment where they are made).
- [x] No reason, line or page shows a name it did not show before, or the pages that name `_stage` / `_diff` are corrected.
- [x] The whole suite passes (`uv run pytest`) unchanged.

## Comments

Undone after the review of 2026-12-02: the names per table served only groups, which 0.6.0 leaves out, so the run is back to the fixed `_stage` and `_diff` of 0.5.2.
