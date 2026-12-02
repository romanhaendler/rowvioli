# 04: What a worker says about a run is what the run's row says

**Blocked by:** 03

**Status:** resolved

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 12 to 14, implementation decision "For a run it did not hear finish, the worker reads the run's row", testing decision 4.

## Acceptance criteria

- [x] Testing decision 4 passes: with a row set to `ok` by the test while the worker lost the run, `run` answers `ok` with the row's counts and exits 0; the worker's line reads `ok`.
- [x] `ended after max_seconds` never replaces an `ok` on `_rowvioli.runs` or `_rowvioli.tables`.
- [x] The related entries in `docs/open-points.md` are closed.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

- **One path for every run the worker did not hear finish**: one it asked to end (`max_seconds`, its target connection
  lost), one that answered `connection to the target lost`, one that died after its claim. Each goes to `ended` once
  its process has ended, and `record()` writes the worker's reason where it has one (as before: not over an `ok`, and
  the update waits for a publish still committing), then reads the run's row; the line and the answer of `run` follow
  the row. A failed answer of a run the worker asked is not taken: the worker's reason wins, as on the row.
- **The line of a run ended after `max_seconds` moved** from the moment of the request to the run's end: up to 5 s
  later, its time shows when it ended (`2.3s`, not `2.0s`); a test that matched `2.0s` matches `2.\ds` now.
- **A run that died without a reason (kill -9) keeps its row `running`**, as before: the worker only reads it, so a
  publish still committing at that moment is not waited for (its line can say `worker lost` while the row becomes
  `ok`). Recording `worker lost` there would change the decision that the next claim closes such a row.
- **`docs/open-points.md` had no entry for this**: ticket 03 left the disagreement in its comments only. The rule is
  written into `docs/target.md` "Order when finishing" instead.
- **Story 14 is tested with a publish the test commits for the run** after the worker ended it, while the worker's
  reason waits for it (`test_a_run_that_publishes_as_it_is_ended_keeps_its_ok`). The test waits for the run's server
  process to be gone first: its own failure, blocked behind the same rows, would otherwise land after the commit.
- **Gap of ticket 02 closed**: the request of `run <source>` is asked by the loop through `ask()` on its own connection
  (`request()`), and the count for "tables wait out their pause" is part of the loop's question (`CLAIMABLE_AND_BUSY`),
  so `say_waiting()` opens no connection of its own. Ctrl+C and SIGTERM end both within seconds, the 60 s bound gives
  `the target gave no answer for 60 seconds`. Tested with `Gate` for the request; the pause line has no test of its own
  under a silent target, since it is asked by the same question as the loop's.
- **Fixed after the merge**: the `connection to the target lost` that replaced a run's own reason in the answer came
  from `end_lost()` mistaking a run that ended on its own for lost (see ticket 03's Comments). And
  `test_a_run_whose_worker_is_killed_ends_its_read_in_the_source` read the status as soon as it left
  `("loading", None)`: the orphaned run writes `worker lost` on its table before its connection lets go of the table, so
  the test waits for the status to leave `loading` instead.

Resolved on branch `after-0.5.2`, from t-04 (9714819); in 0.6.0.
