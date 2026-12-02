# 11: `log_keep` and changes of key: the cases

**Blocked by:** none

**Status:** resolved

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec section "A change log may forget", the point "Changes of key". Text only: the rule applied within each stretch of one key, stated as cases beside the existing ones in `.scratch/schema-changes/cases.md` (same form), each with what the history view must answer before and after pruning.

## Acceptance criteria

- [x] The cases cover: a key that changed once and twice, a `D`/`I` pair written by a change of key older and younger than `log_keep`, a first key, a retired column in a pruned stretch.
- [x] Each case can be turned into a test of ticket 12 as it stands; anything the spec's rule gets wrong is named under `## Answer` here with the corrected rule.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Answer

The cases are section J of `.scratch/schema-changes/cases.md`, J1 to J10, each with its rows and dates. `.scratch/schema-changes/log-keep.sql` builds the history view as `write_log` does, prunes each case and compares the view at every moment from the cut-off on, before and after, and the newest row per key; it says "the same" for J1 to J9 on Postgres 16.

The spec's rule holds. Only its "ended" needs saying exactly, and ticket 12 builds it so:

- A row goes when its `_valid_to`, as the history view's branch for its stretch computes it (the stretch's cut, the stretch's key, before the `D` rows are left out), is older than now less `log_keep`, or when it is a `D` older than that. In SQL it is the view's inner query per branch, with `WHERE ended < $cutoff OR _op = 'D' AND _loaded_at < $cutoff` as the delete.
- Not over the whole log under the last key (J10): rows of an older stretch may lack the new key's columns (C14), fall into one partition, and lose a version that is still within `log_keep`.
- The comment on `_op` is left alone, also when stretches are emptied (J4): its moments are the cuts of the branches after them. Columns are never dropped, so a retired key column of an emptied stretch stays and `stretches()` still reads the comment (J9).

Not covered: the program itself. The cases were tried on a hand-written log and the view as the SQL builds it; ticket 12 turns them into tests through the seam. No changelog entry: nothing a user can notice changed.

## Comments

Resolved on branch `after-0.5.2`, from t-11 (c03b22f); in 0.6.0.
