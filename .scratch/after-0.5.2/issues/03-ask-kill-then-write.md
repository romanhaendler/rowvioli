# 03: A run that is ended stops reading: ask, kill, then write

**Blocked by:** 01

**Status:** resolved

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 8 to 11, implementation decision "A run is asked before it is killed", testing decision 3. Build on the answer of ticket 01; where it contradicts the spec, the experiment wins and the difference is written into `## Comments` here.

Grace 5 seconds. No connector gets a timeout of its own (decision 43).

## Acceptance criteria

- [x] Testing decision 3 passes: a run ended after `max_seconds` on a source view with `pg_sleep` leaves no query in the source's `pg_stat_activity` within seconds; the same with the worker killed, and with the run's target connection lost where the harness can produce it.
- [x] A run that ignores the request is killed after the grace, as today.
- [x] `docs/target.md` says "ask, kill, then write"; `docs/open-points.md` names the limit that remains (story 11).
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Differences to the spec, from ticket 01's answer:

- **Not every way a run ends without publishing ends its read.** SIGINT cancels the statement the run waits for; a read
  that goes on inside the target's ingest (a `postgres` source stalling after its first batch, a later API page, a large
  file) and a read through `arrow-odbc` do not end on it, and are killed after the 5 s as before. Story 9 holds for a
  read that has not delivered its first batch; the rest is written into `docs/open-points.md` with story 11's limits.
- **The worker's reason wins by `record()`, not by the run knowing why.** The worker writes its reason only once the run
  has ended (asked or killed), and `record()` now replaces any reason but an `ok`: on the run unless it published, on
  the table unless a later run claimed it (was: only a row still `running` or `worker lost`, and the table only where
  the row was `running`). No line from the worker to the run, no new setting.
- **A run whose worker died records `worker lost`**, not the cancel it got: `orphaned()` sets a flag before it sends
  itself SIGINT, and `main` writes `worker lost` in its place. The status read `worker lost` before too, from the view.
- **The final line of an orphaned run is not made to tolerate the closed pipe** (ticket 01 asked for it): the row is
  written before that line, and the `BrokenPipeError` goes to a stderr nobody reads; the exit code is read by nobody.
- **Windows kills as before**, a run and an orphaned run alike: `Popen.send_signal(SIGINT)` is not supported there.
- **Ctrl+C of `run` and `work`, and SIGTERM of `run`, still kill at once** (decision 7, nothing recorded): the spec's
  decision names only `max_seconds` and the lost target connection, so those runs' reads stay in the open point.
- **The worker's line still says `failed` at the request**, as it said it at the kill; a run that publishes within the
  grace (a COMMIT past its commit point) keeps `ok` on its row, and the line is ticket 04's.
- **A run asked after `max_seconds` ends up to 5 s later** where it does not end when asked: `max_seconds` plus the grace.
- **Regression, fixed after the merge: a run that failed on its own was taken for lost.** A run writes its failure,
  says its answer and closes its connection, which frees its table; until the worker reads that line, `end_lost()`
  saw a table no longer `loading` and asked the run as one whose target connection was lost. Up to 0.5.2 that did no
  harm, since `record()` wrote only over a row still `running` or `worker lost`; with the loosened `record()` the
  run's own reason on its row and table became `connection to the target lost`, and with ticket 04 the answer too
  (`test_two_sources_whose_sealed_connections_are_swapped_both_fail`, the upgrade test of 0.4.1, `run` exiting 1).
  The fix is in `LOST`: a run counts as lost only while its row says `running`, or `worker lost` from a claim that
  found its lock free; a row the run closed itself is its answer on the way. `record()` keeps its rule.

Resolved on branch `after-0.5.2`, from t-03 (dd04538); in 0.6.0.
