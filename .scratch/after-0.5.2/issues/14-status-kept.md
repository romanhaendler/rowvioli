# 14: `rowvioli status` shows `kept`

**Blocked by:** 13

**Status:** resolved

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 45 and 46, the point "`rowvioli status` gets the column `kept`", the rest of testing decision 11.

## Acceptance criteria

- [x] `kept` stands between `due` and `status`, one decimal, in the form of the spec's example.
- [x] A role that may read only the status view gets an empty cell and no error.
- [x] The examples of `status` in README and `docs/` are copied from real output.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-14 (f67903a); in 0.6.0.
