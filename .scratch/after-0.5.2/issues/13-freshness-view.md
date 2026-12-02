# 13: The promise measured: `_rowvioli.freshness`

**Blocked by:** 10

**Status:** resolved

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 42 to 44, 47 and 48, section "The promise measured" without the column `kept`, the view's part of testing decision 11. The view is added to the step to version 5 of ticket 10.

## Acceptance criteria

- [x] Over runs with fixed dates the share and the worst age are right for: a table always in time, one with a long gap, one younger than 30 days (measured since its first publish), one never published.
- [x] The upgrade test of ticket 10 still passes and the view exists after it.
- [x] `docs/operation.md` (story 47), `docs/definition.md` (story 48, and every other page that says "never older than") and `docs/target.md` say what the measure is.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-13 (fbe4644); in 0.6.0.
