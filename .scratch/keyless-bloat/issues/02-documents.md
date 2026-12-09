# 02: The documents say what a table without a key costs now

**Blocked by:** None (can start immediately)

**Status:** resolved

**Model:** Sonnet

Spec: `.scratch/keyless-bloat/spec.md`, implementation decision "Documents" and user stories 6, 21 and 22. Evidence: `research.md` in the same folder and experiment 12 in `docs/measurements.md`. The spec decides the behaviour; ticket 01 builds it at the same time, so write from the spec and not from the code.

## What to build

The second row of the spec's "Who implements".

- A new decision in `docs/decisions.md` that replaces the price of decision 4.
- The pages on the target, on loading, on the definition (`key`, `max_delete_share`) and the open points.
- The glossary's entry for the diff.
- The CHANGELOG names the change of the counts.

## Acceptance criteria

- [ ] Every document the spec's decision "Documents" names says what it asks for; no other page still says that a table without a key is deleted and re-inserted on every run.
- [ ] Every number comes from `docs/measurements.md` or `research.md`.
- [ ] No change to the program or its tests. The tests of the documents (`tests/test_guide.py` and the like) pass.

## Comments

Resolved on branch `keyless-bloat`, from kb-02 (3f414c9): decision 59. Review fixes from kb-fix, shakedown fixes from kb-shake. The price decision 59 replaces is decision 3's; decision 4's (no change log) still holds, the spec named 4 by a slip. The experiment is section 18 of `docs/measurements.md` and number 12 under `experiments/`.
