# 16: `rowvioli status --check`

**Blocked by:** 14

**Status:** resolved

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 54 to 60, section "The check", testing decision 13.

## Acceptance criteria

- [x] Testing decision 13 passes.
- [x] An unreachable target exits 1 with the message on stderr; plain `status` exits 0 whatever the state.
- [x] `docs/commands.md` and `docs/operation.md` describe the check with a cron example.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-16 (cac1014); in 0.6.0.
