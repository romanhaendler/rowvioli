# 04: What a worker says about a run is what the run's row says

**Blocked by:** 03

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 12 to 14, implementation decision "For a run it did not hear finish, the worker reads the run's row", testing decision 4.

## Acceptance criteria

- [ ] Testing decision 4 passes: with a row set to `ok` by the test while the worker lost the run, `run` answers `ok` with the row's counts and exits 0; the worker's line reads `ok`.
- [ ] `ended after max_seconds` never replaces an `ok` on `_rowvioli.runs` or `_rowvioli.tables`.
- [ ] The related entries in `docs/open-points.md` are closed.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
