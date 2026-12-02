# 11: `log_keep` and changes of key: the cases

**Blocked by:** none

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec section "A change log may forget", the point "Changes of key". Text only: the rule applied within each stretch of one key, stated as cases beside the existing ones in `.scratch/schema-changes/cases.md` (same form), each with what the history view must answer before and after pruning.

## Acceptance criteria

- [ ] The cases cover: a key that changed once and twice, a `D`/`I` pair written by a change of key older and younger than `log_keep`, a first key, a retired column in a pruned stretch.
- [ ] Each case can be turned into a test of ticket 12 as it stands; anything the spec's rule gets wrong is named under `## Answer` here with the corrected rule.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
