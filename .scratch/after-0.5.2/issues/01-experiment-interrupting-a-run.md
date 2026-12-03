# 01: Experiment: what an interrupt does to a run

**Blocked by:** none

**Status:** resolved

**Model:** Opus

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

An experiment, no change to `src/`. Spec: implementation decision "A run is asked before it is killed".

Find out, with scripts under `experiments/` (next number, entry in `experiments/README.md`) against throwaway containers, what happens when a run process gets SIGINT (and SIGTERM) while it

- reads from a `postgres` source through ADBC (does the query leave the source's `pg_stat_activity`, and how fast),
- reads through `arrow-odbc` and through `httpx`, and through DuckDB (`file`),
- waits for a statement on its control connection in the target (staging, the diff),
- is inside COMMIT of the publish.

Also: what a run whose worker died (`orphaned` in the code) can do for itself before it exits.

## Acceptance criteria

- [x] The findings stand under `## Answer` in this file: per case what was sent, what was observed, and the consequence for ticket 03 (which signal, which grace, what cannot be interrupted).
- [x] The scripts can be run again by the commands in `experiments/README.md`.
- [x] Nothing under `src/` or `tests/` changed.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Answer

`experiments/10_interrupt.py` plays the worker: it starts `python -m rowvioli.load` as the worker does (a process group of
its own, pipes on stdin and stdout), holds the run at a step, signals the run process alone and watches for 15 s. Run on
macOS (every case but odbc) and on Linux in the image of `tests/odbc/run.sh` (every case), against Postgres 16; both
gave the same outcome in every case, the times below are Linux's. "Lock" is the table lock in the target, "query" the
run's query in the source's `pg_stat_activity`. No change to the program; the CHANGELOG has no entry, since a user
notices nothing.

**How it works.** On POSIX, the ADBC driver manager replaces Python's SIGINT handler with its own for the length of
every call that may block (execute, ingest, fetch) on the main thread; its handler cancels that call's statement
(`PQcancel`) and raises nothing. The statement fails with SQLSTATE 57014 and the run fails by its usual path: it
records a reason, says it, exits 0. Outside such a call Python's own handler raises `KeyboardInterrupt` at the next
bytecode, which the run also records. SIGTERM has no handler in a run process: it dies at once, as with `kill -9`.

| Case: the run is ... | SIGINT | SIGTERM |
|---|---|---|
| reading a `postgres` source before its first batch (a view with `pg_sleep` per row; the run is in the source's `execute`) | ends in 0.3 s; query gone at once (< 0.05 s); lock 0.2 s; records `function "slowly" raised an error (SQLSTATE 57014) in the source ... left out here` | ends at once; query still running after 15 s; lock at once; row stays `running` |
| reading a `postgres` source that stalls after 25 MB (the run is inside the target's ingest, batches already staged) | not ended after 15 s, killed; query still running; nothing recorded | as above |
| reading through `arrow-odbc` (psqlODBC, the same view) | not ended after 15 s, killed; query still running; nothing recorded | as above |
| reading through `httpx`, the first page slow | ends in 0.3 s; records `the driver gave no message while reading the source (KeyboardInterrupt)` | ends at once; row stays `running` |
| reading through `httpx`, the second page slow (fetched inside the target's ingest) | not ended after 15 s, killed; nothing recorded | as above |
| reading a file through DuckDB (a CSV of 20 million rows, inside the target's ingest) | ends after 10.1 s (6.0 s on macOS; uninterrupted it ran for more than 3 minutes); records `canceling statement due to user request` | ends at once; lock 0.1 s |
| waiting for the diff in the target (mirror locked by another session) | ends in 0.2 s; records `canceling statement due to user request` | ends at once; lock 1.3 s (the target's 2 s connection check) |
| inside COMMIT before the commit point (a deferred trigger with `pg_sleep`) | ends in 0.2 s; rolled back, nothing published; records `function exp_at_commit() raised an error (SQLSTATE 57014) in the target ... left out here` | ends at once; lock 1.0 s; rolled back |
| inside COMMIT after the commit point (waiting for a synchronous standby that never comes) | Postgres cancels only the wait, with a warning, and COMMIT succeeds: the run says `ok` with its counts, the row says `ok` | ends at once; the server process keeps waiting (that wait does not check the client): the row reads `running` and the lock is held after 15 s; the transaction is committed locally, so the row reads `ok` once the server process ends (Postgres's documented behaviour, not observed here) |

Why three do not end: during staging the blocking call is the *target's* ingest, so SIGINT cancels the target's COPY,
not the read; the run notices only when the connector hands over its next batch (a stalled source: never within the
watch; DuckDB: after its current batch). `arrow-odbc` blocks the main thread inside the ODBC driver, and Python's handler
waits for it to return.

**The worker dies (`orphaned`).** Today the thread that sees stdin end calls `os._exit(1)`: like SIGTERM, ends in 0.1 s,
the row stays `running`, a `postgres` source's query runs on past 15 s, the lock goes within the target's connection
check (0 to 1.2 s). Tried in the script without changing the program: the thread sends SIGINT to its own process, waits
5 s, then `os._exit(1)`. Then the run is asked as by the worker: before the first batch the source's query was gone at
once and the row recorded the reason; at the diff it recorded `canceling statement due to user request`; both ended
within 0.3 s. Its target connection still works, so it can record; its last line goes into a pipe nobody reads, and it
exited with code 1 (most likely a `BrokenPipeError` of that write; stderr was not captured). It has the same limits as
SIGINT from the worker, where the 5 s and `os._exit` end it.

**Consequences for ticket 03.**

- **Signal: SIGINT, to the run process alone** (it is in a process group of its own). It is the only signal the ADBC
  driver manager turns into a cancel; SIGTERM is no request, it is a kill. Not tried on Windows: there the driver
  manager's blocking call does not cancel, and `Popen.send_signal(SIGINT)` is not supported (Python's documentation), so
  Windows kills as today.
- **Grace: 5 s holds** where the run ended at all: every case that ended did so within 0.3 s, except DuckDB at 6 to 10 s,
  which the grace cuts to a kill. After the grace the kill is needed and stays.
- **What cannot be interrupted:** a source read inside the target's ingest (a stalling `postgres` source after its
  first batch, a later page of an API, a large file), `arrow-odbc` inside its driver, and a COMMIT past its commit point
  (the interrupt cannot undo it; the run's row is the truth, ticket 04). After the kill, a `postgres` or ODBC source
  keeps computing its query until it next writes to the closed socket or ends, since a source has no
  `client_connection_check_interval`: this is story 11's limit for `docs/open-points.md`.
- **Testing decision 3 holds for a view that sleeps before the first batch** (the `slowly` view of `tests/test_crashes.py`
  with `delay` from row 0). With rows delivered first (the `hold_filling` set-up), the query is not gone within seconds,
  neither after the interrupt nor after the kill: the test must not use that set-up.
- **The reason of an interrupted run is not about the interrupt today:** a withheld 57014 message, `canceling statement
  due to user request`, or `(KeyboardInterrupt)`. And `record()` in `work.py` replaces a reason only where the row is
  still `running` or says `worker lost`: a run that records its own failure on the interrupt keeps that reason, and
  the worker's `ended after max_seconds = ...` would no longer reach the row. "Ask, kill, then write" must make the
  worker's reason win, or the run must know why it was asked.
- **`orphaned()` can ask itself:** `os.kill(os.getpid(), signal.SIGINT)`, then the same 5 s and `os._exit(1)`; its final
  line to the worker must tolerate a closed pipe.

## Comments

Resolved on branch `after-0.5.2`, from t-01 (e640d51); in 0.6.0.
