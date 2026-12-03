# 02: A worker's questions to the target are bounded and can be interrupted

**Blocked by:** none

**Status:** resolved

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 1 to 4, implementation decision "The worker's questions to the target do not hold its main thread", testing decision 1.

The bound is 60 seconds, for the worker's own connection only. Past it the connection is given up and the loop takes the path it already has for an unreachable target, with the lines it already writes.

## Acceptance criteria

- [x] Testing decision 1 passes: behind a forwarding socket of the test that stops forwarding, `work` and `run` end on SIGINT, and `work` on SIGTERM, within seconds; after the bound the worker says the target is unreachable, and `the target is reachable again` when forwarding resumes.
- [x] No new setting, no `statement_timeout`.
- [x] The test's bound does not make the suite a minute slower than it must be (say how in the test if a shorter bound is injected, and how that stays out of the documented interface).
- [x] `docs/operation.md` and `docs/open-points.md` no longer list this as open.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-02 (0083f49); in 0.6.0.
