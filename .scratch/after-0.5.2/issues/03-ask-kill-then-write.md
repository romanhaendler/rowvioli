# 03: A run that is ended stops reading: ask, kill, then write

**Blocked by:** 01

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 8 to 11, implementation decision "A run is asked before it is killed", testing decision 3. Build on the answer of ticket 01; where it contradicts the spec, the experiment wins and the difference is written into `## Comments` here.

Grace 5 seconds. No connector gets a timeout of its own (decision 43).

## Acceptance criteria

- [ ] Testing decision 3 passes: a run ended after `max_seconds` on a source view with `pg_sleep` leaves no query in the source's `pg_stat_activity` within seconds; the same with the worker killed, and with the run's target connection lost where the harness can produce it.
- [ ] A run that ignores the request is killed after the grace, as today.
- [ ] `docs/target.md` says "ask, kill, then write"; `docs/open-points.md` names the limit that remains (story 11).
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
