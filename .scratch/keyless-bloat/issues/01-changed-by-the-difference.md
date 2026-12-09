# 01: A table without a key is changed by its difference

**Blocked by:** None (can start immediately)

**Status:** resolved

**Model:** Sonnet

Spec: `.scratch/keyless-bloat/spec.md`. Evidence and the reasons: `research.md` in the same folder. The measured statements: `experiments/12_keyless_diff.sql`, `experiments/12_keyless_publish.sql`, experiment 12 in `docs/measurements.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program; see the spec's "Testing Decisions".

## What to build

The first row of the spec's "Who implements": the comparison, publishing, the half rule and the counts, with their tests. That is the spec's implementation decisions from "The comparison" to "Unchanged".

The care goes into two places: the delete reaches each row directly (a test holds it), and the run fails with its own reason and publishes nothing when the mirror moved between comparison and publishing.

## Acceptance criteria

- [ ] Every point of the spec's "Testing Decisions" is a test, in the files of its prior art.
- [ ] A table with a key behaves as before; the existing tests pass, changed only where they pinned the old counts of a table without a key.
- [ ] No new setting, no new object in the target, nothing in `bench/`.
- [ ] No documents in this ticket (ticket 02), except a new reason where the code's own list of reasons needs it.

## Comments

Resolved on branch `keyless-bloat`, from kb-01 (d149b44). Review fixes from kb-fix, shakedown fixes from kb-shake (`.scratch/shakedown/fourteenth-run.md`). The tests stand in one new file, `tests/test_keyless.py`, not in the files of their prior art; a rewrite of the mirror is tested with `ALTER COLUMN TYPE` under a held lock instead of `VACUUM FULL`; a key taken away is pinned as it behaves today, with and without a change log.
