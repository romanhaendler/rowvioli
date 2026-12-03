# 12: A change log may forget: `log_keep`

**Blocked by:** 10, 11

**Status:** resolved

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 29 to 41, section "A change log may forget", testing decisions 9 and 10. The cases of ticket 11 are tests.

## Acceptance criteria

- [x] Testing decisions 9 and 10 pass.
- [x] A pruning that fails fails the run with a reason that names the log and the right; nothing is published.
- [x] A new decision in `docs/decisions.md` replaces "nothing is ever removed"; `GLOSSARY.md` ("Change log"), `docs/target.md` (story 39), `docs/definition.md` and `CHANGELOG.md` say the rule.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-12 (7fb681d); in 0.6.0.
