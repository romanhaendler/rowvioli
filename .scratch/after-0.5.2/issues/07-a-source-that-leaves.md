# 07: A source that leaves the definition leaves no connection behind

**Blocked by:** none

**Status:** resolved

**Model:** Sonnet

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 18 and 19, implementation decision "`apply` empties the connection and key id of a source it disables", testing decision 6.

## Acceptance criteria

- [x] Testing decision 6 passes: after the `apply` that drops the source its sealed connection and key id are empty in the target; applied again it loads.
- [x] The pages that describe what `apply` does to a removed source say it.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-07 (b279a39); in 0.6.0.
