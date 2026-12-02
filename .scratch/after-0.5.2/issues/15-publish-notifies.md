# 15: A publish says so: `NOTIFY rowvioli_published`

**Blocked by:** 10

**Status:** resolved

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 49, 50, 52 and 53, section "A publish says so", testing decision 12. Story 51 belongs to ticket 22. Blocked by 10 only for the order of the releases.

## Acceptance criteria

- [x] Testing decision 12 passes: one message per publish with the counts of `runs`, also for a run that changed nothing, none for a run that failed.
- [x] `docs/target.md` has the channel beside `rowvioli_schema` with a `LISTEN` example and the sentence on who can listen.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-15 (d938bdb); in 0.6.0.
