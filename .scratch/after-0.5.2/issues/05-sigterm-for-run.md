# 05: `run` answers SIGTERM as it answers Ctrl+C

**Blocked by:** none

**Status:** ready-for-agent

**Model:** Sonnet

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 5 to 7, implementation decision "`run` handles SIGTERM as the loop handles SIGINT", testing decision 2. `work` keeps decision 33.

## Acceptance criteria

- [x] Testing decision 2 passes: one line that names the signal and the number of runs ended, exit code 143, no run process left.
- [x] `docs/operation.md` describes SIGTERM for `run` (story 7).
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
