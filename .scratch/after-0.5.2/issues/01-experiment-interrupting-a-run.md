# 01: Experiment: what an interrupt does to a run

**Blocked by:** none

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

An experiment, no change to `src/`. Spec: implementation decision "A run is asked before it is killed".

Find out, with scripts under `experiments/` (next number, entry in `experiments/README.md`) against throwaway containers, what happens when a run process gets SIGINT (and SIGTERM) while it

- reads from a `postgres` source through ADBC (does the query leave the source's `pg_stat_activity`, and how fast),
- reads through `arrow-odbc` and through `httpx`, and through DuckDB (`file`),
- waits for a statement on its control connection in the target (staging, the diff),
- is inside COMMIT of the publish.

Also: what a run whose worker died (`orphaned` in the code) can do for itself before it exits.

## Acceptance criteria

- [ ] The findings stand under `## Answer` in this file: per case what was sent, what was observed, and the consequence for ticket 03 (which signal, which grace, what cannot be interrupted).
- [ ] The scripts can be run again by the commands in `experiments/README.md`.
- [ ] Nothing under `src/` or `tests/` changed.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
