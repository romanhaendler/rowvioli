# 10: Schema version 5: the step from 4

**Blocked by:** 02, 03, 04, 05, 06, 07, 08, 09

**Status:** resolved

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec section "Schema version 5" without the view (ticket 13 adds it to this same, unreleased step), story 26, testing decision 8. The mechanism of decision 54 exists (`tests/test_upgrade.py`, `.scratch/migration/spec.md`).

Blocked by every ticket of 0.5.3 only so that the branch has a commit where 0.5.3 ends and no schema changed.

## Acceptance criteria

- [x] Testing decision 8 passes with the released 0.5.2 as the fixture: `status` before and after `init` shows the same tables, a run loads, a second `init` changes nothing.
- [x] `_rowvioli.tables` has the three columns, `_rowvioli.runs` the index by table and run, and the search for a dead run uses it; `init` prints the grants the step needs.
- [x] `docs/open-points.md` no longer lists the index as blocked; `CHANGELOG.md` says every worker is updated with this release.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-10 (3f511e7); in 0.6.0.
