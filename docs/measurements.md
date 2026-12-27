# Measurements

All numbers were taken on 2026-11-11 with the scripts in `experiments/`, except section 9, which was taken on 2026-11-12 with the throwaway prototype.

## Set-up

- PostgreSQL 16 (`postgres:16-alpine`) in a Docker container on macOS, limited to 2 CPUs and 2 to 4 GB of memory.
- No tuning unless stated. `work_mem` is the default 4 MB in experiments 01 and 02 and 256 MB in 03 and 06.
- Every number is a single measurement. Expect a spread of well over 10 %.
- Experiments 1 to 6 run inside the database. Reading from a source, the network and the COPY from a client are **not** included there. "Filling the staging table" is an `INSERT ... SELECT` inside Postgres and only stands in for the write cost of a COPY. Experiment 8 is the exception: it fills the staging table from a Python client on the same machine.
- The test table has 16 columns (integers, decimals, dates, short texts). A change set is 1 % updated, 0.1 % deleted and 0.1 % inserted rows.

## 1. Compare and publish in one transaction

Experiment `01_publish.sql`. This is the first variant of the design: both comparison queries run inside the publishing transaction. Staging table is unlogged.

| Step | 10⁶ rows | 10⁷ rows |
|---|---|---|
| Fill the staging table | 0.5 s | 10.6 s |
| Find deleted rows, write to change log | 0.8 s | 9.9 s |
| Find inserted and updated rows, write to change log | 1.0 s | 24.9 s |
| Apply to the mirror (delete, then insert) | 0.2 s | 24.5 s |
| **Whole publishing transaction** | **1.9 s** | **59 s** |
| Comparison only, nothing changed | 0.5 s | 13 s |
| Without a key: delete all, insert all, one transaction | 2.9 s | 40 s |

After publishing, mirror and staging table were identical row by row (`EXCEPT` returned nothing).

Applying the diff took a conspicuous 16 s for the delete step alone at 10⁷ rows. The freshly written change-log rows had no statistics at that point. Experiment 3 analyses the diff table first and the same step takes 6 s. The cause was not investigated further.

## 2. Row comparison on a wide table

Experiment `02_wide_table.sql`. 900 columns (300 each of integer, `numeric(12,2)` and 8-character text), 100,000 rows, 784 MB per table. The change is placed in the last column, the worst case for a column-by-column comparison.

| Query | Duration |
|---|---|
| Join on the key only, no comparison | 0.5 s |
| `ROW(...) IS DISTINCT FROM ROW(...)` over all 900 columns, nothing changed | 5.7 s |
| The same, 1 % of the rows changed in the last column | 4.8 s |
| Alternative: `md5(s::text) <> md5(m::text)` | 9.4 s |
| Alternative: `EXCEPT` | 223 s |
| Row comparison without parallel query, `work_mem` 4 MB | 6.9 s |
| Row comparison without parallel query, `work_mem` 1 GB | 5.2 s |

What the numbers say:

- The comparison costs about as much as reading both tables once: roughly 1.5 GB in 5.7 s, or about 60 ns per compared cell. On the narrow table of experiment 1 it is about 30 ns per cell.
- Postgres turns the row comparison into 900 single comparisons joined by `OR`. This is visible in the plan.
- The hash table of the join holds the complete rows of the mirror, 590 MB here. With 4 MB of `work_mem` Postgres spills it to disk. That works, and it is why wide tables cost more per row than narrow ones.
- A hash over the row is slower than the direct comparison, because every row has to be turned into text first. `EXCEPT` is out of the question.

Not measured: a million rows of this width. Linear growth would mean about a minute for the comparison alone. A whole run costs more; see section 15.

## 3. Computing the diff before the transaction

Experiment `03_diff_upfront.sql`, 10⁷ rows, `work_mem` 256 MB, unlogged staging table. The diff goes into a table of its own with `CREATE TABLE ... AS`, which allows Postgres to run the query in parallel.

| Step | Duration |
|---|---|
| Compute the diff, one core | 40 s |
| Compute the diff, two cores | 26 s |
| Publishing transaction (change log, delete, insert) | 15 s |

The publishing transaction shrinks from 59 s to 15 s and depends only on the number of changes. The final row-equality check of this script did not run (shared memory of the container). The found counts were right: 10,000 deleted, 10,000 inserted, 100,000 updated.

## 4. Killing a client

Experiment `04_hard_kill.sh`. A client holds an advisory lock and is ended with `kill -9`.

| Situation | Lock released after |
|---|---|
| Postgres is waiting for the next command | under 0.3 s |
| Postgres is computing a 15 s statement | still held after 2 s, released after the statement ended |
| The same with `client_connection_check_interval = 2s` | under 4 s |

Not measured: a machine or network failure, where nobody closes the connection. Postgres then notices only through TCP keepalive.

## 5. Claiming with several workers

Experiment `05_claim.sql` and `05_claim.sh`. Two sources with `parallel` 4 and 2, 40 and 10 waiting runs, 12 workers that each claim, work for 0.15 to 0.35 s, record `ok` and release the lock. One additional worker claims a run and is ended with `kill -9`. A probe counts the held table locks per source every 20 ms.

| Observation | Result |
|---|---|
| Highest concurrency per source | 4 and 2 |
| Samples above the limit, of 600 | 0 |
| Runs by status at the end | 50 `ok`, 1 dead |
| Tables with exactly one successful run | 50 of 50 |
| The killed worker's table | recorded as dead, loaded by another worker as attempt 2 |

This is the claim of the first round: it hands out waiting runs and uses one counting lock per source. The second round claims due tables with one counting lock for the whole target and adds a total limit (decisions 20 and 29). That form was tested by the prototype (section 9). What this experiment still shows is the mechanism: limits counted from held locks hold under concurrency, and a run whose lock is gone is recognised.

## 6. Staging as a TEMP table

Experiment `06_temp_staging.sql`, 10⁷ rows, `work_mem` 256 MB, `temp_buffers` 512 MB. Staging table and diff are TEMP tables, as the design now prescribes.

| Step | Duration |
|---|---|
| Fill the staging table | 16.4 s |
| Compute the diff, two parallel workers allowed | 38.5 s |
| Publishing transaction | 16.8 s |

- After publishing, mirror and staging table were identical row by row. This verifies the variant "diff first, then apply".
- The diff takes as long as on one core in experiment 3. Postgres does not scan TEMP tables in parallel workers, so the gain from 40 s to 26 s is lost.
- Filling is slower than with an unlogged table (16.4 s against 10.6 s). The difference here was not investigated.

The same script shows how `ROW(...)` compares:

- With columns named in the same order, a mirror `(id, x, y)` and a staging table `(id, y, x)` holding the same values compare as equal.
- With `ROW(b.*) IS DISTINCT FROM ROW(a.*)` the query fails with `operator does not exist: integer = text`. With compatible types it would not fail but silently compare the wrong columns.

## 7. Encrypting secrets

Experiment `07_secrets.py`, PyNaCl 1.6.2. Not a timing but a check of the properties the encrypted connections rely on. The experiment encrypts a single named value. The design now encrypts a whole connection block under the name of its source (decision 26).

| Property | Result |
|---|---|
| A value encrypted with the public key decrypts with the private key | yes |
| The same value encrypted twice gives different ciphertexts | yes |
| The public key cannot decrypt | yes, the library refuses |
| One flipped bit in the ciphertext | decryption fails with `CryptoError` |
| A ciphertext presented under another name | rejected by the name check |
| Another private key | decryption fails with `CryptoError` |

A 54-byte plaintext becomes a 102-byte ciphertext.

## 8. The driver of the control connection

Experiment `08_drivers.py`, adbc-driver-postgresql 1.13.0, pyarrow 26.0.1, psycopg 3.3.8, Python client on macOS against `postgres:16-alpine` in Docker without limits. The question: can ADBC alone do everything a run needs on one connection, or is a second Postgres driver necessary?

Each variant plays two complete runs on a single connection: take a session-level advisory lock, fill a TEMP staging table with 10⁶ rows of 8 columns (integer, text, decimal, timestamp with time zone, date, boolean, float, a column of nulls), compute the diff, publish in a transaction. The second run changes 1 % of the rows. A second connection watches.

| Check | ADBC alone | psycopg 3, row by row | psycopg 3 with pgpq |
|---|---|---|---|
| Session lock taken, visible in `pg_locks` | yes | yes | yes |
| Staging table is a TEMP table, invisible to the second connection | yes | yes | yes |
| Before COMMIT the second connection sees the old state, after it the new one | yes | yes | yes |
| Lock still held after COMMIT and after ROLLBACK | yes | yes | yes |
| ROLLBACK leaves the mirror unchanged | yes | yes | yes |
| A unique violation arrives with SQLSTATE 23505, connection usable afterwards | yes | yes | yes |
| Lock gone 0.3 s after closing the connection | yes | yes | yes |
| Filling the staging table, 10⁶ rows | 0.5 s | 4.1 s | 0.5 s |
| Publishing the initial load, 10⁶ rows | 1.8 s | 1.5 s | 1.6 s |
| Computing the diff at 1 % changes | 2.3 s | 1.0 s | 1.0 s |

What the numbers say:

- **ADBC can carry the control connection alone.** Lock, TEMP tables and transaction have to be on one connection, so a second driver could not share the work anyway.
- **ADBC streams.** A query on `pg_stat_progress_copy` from the second connection, issued when the reader had handed over half of the batches, found 485,000 rows already processed by the server.
- **ADBC wraps every query that returns rows into `COPY (...) TO STDOUT`.** `SHOW lock_timeout` fails with a syntax error for that reason. `SELECT current_setting('lock_timeout')` works.
- **ADBC decides the column types of the staging table.** `decimal128(12, 2)` becomes `numeric` without precision. The comparison is not affected.
- **psycopg row by row** passes every value through a Python object and takes eight times as long to fill the staging table.
- **psycopg with pgpq** is as fast as ADBC and needs two more dependencies and a type table from Arrow to Postgres of our own.

Limitations: one measurement each. The diff at 1 % changes took 2.3 s through ADBC against 1.0 s through psycopg, which was not investigated. Not tested: a Linux client, a real network between client and server, the row counts the driver itself reports, and a target address with several nodes.

## 9. The prototype

Source: `.scratch/prototype/findings.md`, with the code and its tests on branch `prototype-impl` (62 passed). A laptop with Apple Silicon against `postgres:16` in Docker, Python 3.13, adbc-driver-postgresql 1.13.0, pyarrow 26.0.1, PyNaCl 1.6.2. The prototype plays the whole model: `init`, `key new`, `apply`, `run`, `work`, the status view, the claim, both limits and the pause.

A process per run, 10 repetitions each, median. A 100-row table with a key, nothing changed:

| What | Median |
|---|---|
| Bare `python -c pass` | 0.013 s |
| Python plus importing pyarrow, ADBC and PyNaCl | 0.105 s |
| A run process that claims nothing: start, import, connect, claim query | 0.183 s |
| The run inside the target, claim to publish | 0.068 s |
| `rowvioli run erp public.customers`, wall time | 0.453 s |

The status view and the claim's pick, with 10 table locks held:

| Tables | `select * from status` | the claim's pick |
|---|---|---|
| 2 | 0.3 ms | 0.4 ms |
| 200 | 1.1 ms | 1.3 ms |
| 1000 | 3.7 ms | 4.2 ms |

Lock released after `kill -9` of a run process:

| The run's backend was | Lock released after |
|---|---|
| waiting for the client, while filling | about 10 ms |
| waiting for a lock, at the diff or while publishing, with `client_connection_check_interval = 2s` | about 2 s |

Both limits under concurrency: 6 workers with 4 slots each, erp with `parallel = 2`, crm with `parallel = 3`, 10 slow tables each, `max_running = 4`, a probe on `pg_locks` every 20 ms.

| Variant | Result |
|---|---|
| With the counting lock | never more than 2 erp, 3 crm or 4 in total; 2 erp and 4 in total were reached |
| Counting lock replaced by `SELECT 1` | the total limit broke in 1 of 4 runs (5 locks against 4), and in 2 of 3 runs in an earlier series |
| Smaller load (3 workers, 2 × 5 tables), without the counting lock | never broke the limit |

What the numbers say:

- **A process per run costs about 0.18 s** before it does any work, more than twice the work for a small table. That is irrelevant for tables loaded every few minutes. Decision 25 had assumed half a second.
- **The view and the claim stay cheap.** 4 ms per claim, serialised by the counting lock, allows about 250 claims a second. The one part that grows with tables times locks is the look into `pg_locks` per table.
- **The counting lock is what holds the limits.** Without load the race is rare, because claims have to overlap within a few milliseconds and starting a Python process spreads them out. A probe at low load proves nothing.
- **`client_connection_check_interval` also works during a lock wait.** Both release times stay within the "Failures" table in `docs/target.md`.
- **The driver hands over batches of about 16 MB**, or the rest at the end of the stream. A small table arrives as one batch.

Every number is a single series on a laptop. Not measured: a Linux client, a real network, and a machine failure (section 11 cuts a container's network).

## 10. A composite key

2026-11-12, `bench/bench.py` at 10⁶ rows through the program, twice with the key `id` and twice with the key `(linenr, id)`, whose first column has only 7 values. Same laptop and container as section 9 (2 CPUs, 4 GB). Server time of the step, the whole run in brackets, the two series as a range:

| Case | key `id` | key `(linenr, id)` |
|---|---|---|
| Comparison when nothing changed | 1.8 to 2.1 s (7.0 to 7.5 s) | 2.6 s (7.7 s) |
| Computing the diff at 1 % changes | 1.3 s (6.5 to 6.6 s) | 2.2 to 2.3 s (7.6 to 8.0 s) |
| Publishing at 1 % changes | 0.3 s | 0.2 to 0.3 s |

The second key column costs about a second on the diff of 10⁶ rows, a sixth of the whole run. Publishing does not change. The bench script was changed for this in its definition only (`key = ["linenr", "id"]`); a key `(linenr, part)` is not unique after the bench's inserts.

## 11. A worker whose network is cut

2026-11-12, two `postgres:16-alpine` containers on one Docker network on the same laptop: a target, and a client whose `psql` takes `pg_advisory_lock(1, 1)` and then stays idle. `docker network disconnect` cuts the client's network, and the target is asked every 5 seconds whether the lock is still held. One run each:

| The client's session first sets | Lock released |
|---|---|
| nothing | still held after 240 s; the server's default is two hours on Linux |
| `tcp_keepalives_idle = 30`, `tcp_keepalives_interval = 10`, `tcp_keepalives_count = 3`, `tcp_user_timeout = 60000` | after 62 s |

The keepalive in a libpq URL acts on the client's socket only, so the program sets the second row on every control connection (`target.SESSION`). The client was idle; a session in the middle of a `COPY` was not tried, nor a real machine or network.

## 12. A target address with several nodes

2026-11-12, two local `postgres:16-alpine` servers, the first with `default_transaction_read_only = on`. With `postgresql://…@127.0.0.1:<first>,127.0.0.1:<second>/postgres?target_session_attrs=read-write`, `rowvioli init` created `_rowvioli` on the second server and `rowvioli status` read it there. Without `target_session_attrs`, `status` reached the first server and found no schema. A failover was not tried.

## 13. The history view on a long change log

2026-11-13, `bench/history.py 100000 400`. The same laptop and container as section 9 (Apple Silicon, `postgres:16-alpine` with 2 CPUs and 4 GB, PostgreSQL 16.15). The log was built by 400 real runs of the program (`rowvioli run`, one process each) against a source table `lineitem (id bigint primary key, qty int, comment text)` of 100 000 rows. Before each run after the first, 1 % of the rows (`id % 100 = run % 100`) were updated, so every key has 5 versions. Result: a change log of 499 000 rows (48 MB), 400 moments, and a history view of 499 000 rows; at the moment of the 201st run the view shows 100 000 rows. The whole build took 4 min 46 s. Each time is the median of three `EXPLAIN (ANALYZE)` runs of `SELECT *`, so it excludes sending the rows. The index is the one a person might create, `CREATE INDEX ON raw_bench.lineitem__log (id, _loaded_at)`, followed by `ANALYZE`; the run builds none.

The direct query for one moment, per key the last log row up to the moment, leaving out the keys whose last row is a delete:

```sql
SELECT * FROM (SELECT DISTINCT ON (id) * FROM raw_bench.lineitem__log WHERE _loaded_at <= :moment
               ORDER BY id, _loaded_at DESC) l WHERE _op <> 'D'
```

The script checks before timing that it returns the same rows as the view with `WHERE _valid_from <= :moment AND (_valid_to > :moment OR _valid_to IS NULL)` (`EXCEPT ALL` both ways on the table's columns: no difference).

| Query | No index | Index on (id, _loaded_at) |
|---|---|---|
| The whole view | 314.5 ms | 304.6 ms |
| The view at one moment | 304.5 ms | 286.9 ms |
| The view for one key (`WHERE id = 5000`) | 8.9 ms | 0.1 ms |
| The direct query for the same moment | 116.9 ms | 122.0 ms |

What the numbers say:

- **A condition on the key is pushed below the window**: the view for one key reads one key's rows only, and an index on (key, `_loaded_at`) turns a scan of the log (8.9 ms) into an index scan (0.1 ms).
- **A condition on a moment is not**: the view at one moment costs as much as the whole view, because the window runs over the whole log first. The index changes nothing there (305 against 287 ms is noise).
- **The direct query is 2.6 times faster than the view at the same moment without an index** and unchanged by the index: it still reads the whole log, but sorts it once and has no window. Its cost grows with the log, not with the size of the answer.

Limitations: one series, one key shape (a single `bigint` column), versions spread evenly over all keys, a log that fits in memory (48 MB, cached), no concurrent writes. A log some hundred times larger, or one whose rows do not fit in memory, was not measured.

Recommendation: the documentation (now `docs/target.md`, "History") names an index, and says it is for one key and a person's choice (a run never builds it): `CREATE INDEX ON <schema>.<table>__log (<key columns>, _loaded_at)`. It also names the direct query above for one moment, with `:moment` replaced and the key columns in `DISTINCT ON` and `ORDER BY`, as the faster way to ask for a moment; the view stays the answer for the versions of one key and for all of history. It names no index for a moment, because none helps.

## 14. The pooler check behind pgbouncer in transaction mode

2026-11-15, PgBouncer 1.26.1 (`edoburu/pgbouncer`, `POOL_MODE=transaction`, pool of 5) in front of `postgres:16-alpine`, by hand, once. The control connection asks `pg_backend_pid()` in two transactions (autocommit) and fails when the two differ.

- **An idle pooler is not detected.** One client alone gets the same server connection every time (ten transactions, one pid), so the check passes and `rowvioli init` works.
- **A pooler shared with other clients is detected.** With 8 other clients running `pg_sleep(0.05)` through the pooler, 84 of 100 checks saw two different pids; 16 saw the same one.
- **The pooler fails by itself under load.** With busy neighbours the driver's prepared statements also broke (`unnamed prepared statement does not exist`, `SQLSTATE 26000`) in 2 of 12 `init` runs, before and apart from the check.

Limitations: one pooler version, one pool size, a synthetic load. A pass is no proof that no pooler is in front; the check catches the case it is built for, a pooler whose server connections are shared between clients, with a chance that grows with their number. Session mode was found to work in the shakedown (`install-target.md`).

**The check since ticket 12 of schema changes** (2026-11-24, PgBouncer 1.26.1, `edoburu/pgbouncer:v1.26.1-p0`, `POOL_MODE=transaction`, pool of 5, in front of `postgres:16-alpine`, scripts not kept). The control connection reads `pg_backend_pid()`, a second connection of the same process reads it once, and the control connection reads it again; a pooler is found when the second connection has the first one's server process, when the control connection's two differ, or when the driver's statement fails with `SQLSTATE 26000` or `08P01`. 100 checks in a row, each with its own two connections, with neighbours running `pg_sleep(0.05)`:

| Neighbours | Second connection on the first's server process | Control connection moved | Driver's statement lost | Missed |
|---|---|---|---|---|
| 0 | 100 | 0 | 0 | 0 |
| 2 | 72 | 25 | 6 | 0 |
| 8 | 0 | 0 | 100 | 0 |
| 16 | 0 | 0 | 100 | 0 |

`rowvioli status` through the pooler said `a connection pooler in transaction mode is in front of the target` 20 times of 20 with 0, 2 and 8 neighbours. Postgres gives every connection a server process of its own for its life, and a pooler in session mode keeps one per client, so neither is ever taken for a pooler: in `tests/test_run_mistakes.py` an idle pooler in transaction mode is refused and one in session mode loads. In the review of ticket 12, idle, with `SERVER_ROUND_ROBIN=1` and `MIN_POOL_SIZE=5`, so that five server connections wait and each goes to the next client in turn: 20 of 20 refused. **Behind PgCat** (2026-11-24, review of ticket 14 of schema changes, `ghcr.io/postgresml/pgcat:v1.2.0`, 248 MB, pulled for the measurement and removed after; in front of `postgres:16-alpine` with `max_connections=200`; one pool of 5 server connections, `prepared_statements = true`, `query_parser_enabled = false`, `pool_mode` `transaction` or `session`). The check's three reads, as `target.connect()` makes them with the same driver, 100 times per row, each with its own two connections, beside neighbours running `pg_sleep(0.05)` through PgCat:

| Mode | Neighbours | Second connection on the first's server process | Control connection moved | Driver's statement lost (`26000`) | Missed |
|---|---|---|---|---|---|
| transaction | 0 | 100 | 0 | 0 | 0 |
| transaction | 2 | 53 | 15 | 32 | 0 |
| transaction | 8 | 0 | 1 | 99 | 0 |
| transaction | 16 | 0 | 0 | 100 | 0 |

`rowvioli status` through PgCat in transaction mode said `a connection pooler in transaction mode is in front of the target` 20 times of 20 with 0, 2 and 8 neighbours. Idle, PgCat gives its one open server connection to every client, so the second connection lands on the first's server process, as behind PgBouncer. In session mode the check passed 100 of 100 with 0 and 2 neighbours (the second connection had a server process of its own, the first kept its own) and `status` worked 20 of 20; with 8 and 16 neighbours each holding one of the five server connections for its life, no further client got one (`could not get connection from the pool`), which is the pool's size and not the check. Limitations: two poolers, one pool size, one PgCat version. Supavisor's image is over 360 MB compressed and Odyssey publishes none, so neither was tried.

## 15. A whole run on a wide table

2026-11-17, the program at commit 4705418 (`uv sync --locked`, then `uv run rowvioli run <source> <table> --slots 1` from the worktree), a real process per run, the seconds as the program reports them; the scripts are not in `experiments/`. Apple M2, 8 cores, 16 GB, macOS; Docker 29.3.1. Source and target are two containers of `postgres:16-alpine` (PostgreSQL 16.16), each `--cpus 2 --memory 4g --shm-size 1g -c work_mem=256MB`, so the numbers stand beside sections 1 to 3. Client and both servers on the same machine, no network between them. Beside the runs, one other agent's two idle-to-light containers ran (a PgBouncer experiment); the host's load average was 3 to 5 at the start. Docker's disk was at 36 to 63 % during the runs.

The wide table: 300 columns, 100 each of `bigint`/`int`, `numeric(12,2)` and 8-character text, the first column the key, 100,000 rows (198 MB in the source); the same at 300,000 rows. The narrow table: 8 columns (`bigint` key, `int`, three `numeric(12,2)`, three texts), 1,000,000 rows (102 MB). The change is 1 % of the rows in the last column. A second first load is a second source on the same table (a fresh mirror). Each case twice, in this order: first load, first load, unchanged, unchanged, changed, changed.

Seconds as the program reports them, the two runs side by side; in brackets million cells a second of the better one:

| Case | wide, 100,000 rows (30 M cells) | wide, 300,000 rows (90 M cells) | narrow, 10⁶ rows (8 M cells) |
|---|---|---|---|
| First load | 14.0 / 16.0 (2.1) | 44.3 / 43.2 (2.1) | 6.4 / 8.3 (1.25) |
| Unchanged | 11.8 / 10.9 (2.8) | 38.0 / 38.4 (2.4) | 4.4 / 4.2 (1.9) |
| 1 % changed in the last column | 11.8 / 10.9 (2.8) | 40.8 / 45.5 (2.2) | 4.8 / 4.1 (1.95) |

Where the time goes. `pg_stat_activity` of the target once a second during each run, counting the statement that is active (out of about 11 samples for a wide unchanged run, 38 at 300,000 rows, 4 for a narrow one; the rest is start-up, claim and the client's own work between statements):

| Run | `COPY ... _stage FROM STDIN` | diff | publishing (inserts into mirror and log) |
|---|---|---|---|
| wide 100,000, unchanged | 8 to 9 | 1 to 2 | 0 |
| wide 100,000, first load | 9 | 1 | 3 to 4 |
| wide 300,000, unchanged | 26 to 27 | 8 | 0 |
| wide 300,000, first load | 25 to 26 | 4 to 5 | 9 to 12 |
| narrow 10⁶, unchanged | 3 | 1 | 0 |

The read alone, with every batch thrown away, three runs each:

| Read | wide, 100,000 rows | narrow, 10⁶ rows |
|---|---|---|
| ADBC `fetch_record_batch`, what the connector does | 6.6 to 6.8 s (4.5 M cells/s) | 1.1 s (7.3 M cells/s) |
| `psql` `COPY ... TO STDOUT` (text), inside the source container | 1.5 to 2.0 s | 0.5 to 0.65 s |
| `psql` `COPY ... TO STDOUT (FORMAT binary)`, the same | 5.6 s | 0.6 to 0.9 s |

What the numbers say:

- **A whole run on a wide table does not cost more per cell than on a narrow one; it costs less.** 2.4 to 2.8 million cells a second when unchanged against 1.9 on the narrow table, because the narrow table pays per row (4 µs a row against 110 µs). The shakedown's 83 to 139 s for 100,000 rows of 300 columns could not be reproduced: 11 s here, a tenth. That run was on a loaded machine with a full disk, and the staging step has changed since (typed numerics); which of the two made the difference was not tried.
- **The time is the read from the source.** The `COPY` into the staging table is the active statement for three quarters of a wide run, but it mostly waits for the client, and the client waits for the driver's read: 6.7 of the 11 s. The diff is 1 to 2 s at 100,000 rows. Publishing is about 3 s of a first load and nothing when nothing changed. The server's text `COPY` of the same table takes 1.5 s; the binary one, which the driver speaks, 5.6 s. The program's part of that is the ticket `.scratch/out-of-the-box/issues/16-wide-tables.md`.
- **Unchanged costs 80 to 90 % of a first load, and a change of 1 % in the last column costs about the same as no change.** A run reads and compares everything every time; the diff of 100,000 wide rows is a small part.
- **Growth is about linear in rows.** Three times the rows took 3.5 times as long when unchanged (38 against 11 s), 3.1 times for a first load. The diff grows a little faster than the rest (8 samples against 1 to 2), but it stays below a quarter of the run.
- **Compared with section 2**, the comparison of 900 columns takes 5.7 s for 100,000 rows; a whole run of a third of that width takes 11 s, so the comparison is not what a whole run costs.

Limitations: two runs per case, spread of the two up to 15 % (up to 30 % for the first load of the narrow table and the changed runs at 300,000 rows). The samples are one-second ones: a statement shorter than a second is counted by chance. Everything on one machine, no network, the source and the target competing for the same 8 cores. Not measured: 900 columns in a whole run, a million rows of this width (extrapolated about 2 minutes, not measured), the other connectors, a table that does not fit in the container's memory, a source on a real network, and the earlier staging step for comparison with the shakedown. The read alone at 300,000 rows was not timed.

## 16. The first run after the upgrade on a large change log

2026-11-24, the program at commit 037ff75 of `sc-14` (ticket 14 of schema changes, item 6), by hand, once per size; the script is not kept. Apple M2, 8 cores, 16 GB, macOS, Docker 29.3.1, one `postgres:16-alpine` (PostgreSQL 16.16, `shared_buffers = 512MB`) holding source and target, beside another agent's test containers.

The case: a target as 0.4.1 leaves it (no columns table, no comment on `_op`), brought to version 4 by `init`; a mirror whose primary key a person changed by hand to `(id, v)`, and a definition changed since the table's last successful run, so that the run reads the change log once under each key to tell which wrote it (decision 54, ticket 11 item 1). The change log: a first fill of a quarter of its rows and three rounds of a `U` for every row, `(_run, _op, _loaded_at, id int, v text, w int)`, vacuumed and analysed. Both keys fit it, so the run reads it whole twice and stops to ask, the worst case of the step.

| Log rows | Log size | The read under `(id)` | under `(id, v)` | The whole run (reported) |
|---|---|---|---|---|
| 500,000 | 33 MB | 0.56 s | 0.57 s | 2.8 s |
| 2,000,000 | 130 MB | 1.25 s | 1.37 s | 3.7 s |

The read is a window over the log sorted by key and `_loaded_at`, about 0.6 s per million rows, linear. Against the default `max_seconds = 3600` it would need billions of log rows; a table given a small `max_seconds` can outlast it, and then the reason says so and names the step (`while reading the change log raw_erp.t__log under the definition's key and the primary key, to tell which of them wrote it; raise max_seconds once, until a run has told it`), tested in `tests/test_init.py`. It happens once: the run that tells records the key.

Limitations: one series, one key shape, a log that fits in memory, the read alone timed by `EXPLAIN ANALYZE`; a log larger than memory sorts on disk and was not measured.

## 17. How long a change of columns locks out readers

Two series from the shakedown of schema changes, by its agents, with the program as a real process; the machine is not recorded and the scripts are not kept.

The time a mirror of 500,000 rows with a change log is locked (2026-11-24, persona H4 of the shakedown, the wheel of the branch `schema-changes`; `.scratch/shakedown/eighth-run.md`), the whole publishing and the longest wait of a reader of the mirror beside it:

| Change of the run | Publishing | Readers locked out |
|---|---|---|
| a column the source dropped (a `U` per row in the change log) | 3.2 s | 1.4 s |
| a `numeric` widened in mirror and change log | 4.7 s | 2.4 s |
| both in one run | 6.8 s | 3.4 s |

Under load (2026-11-24, the review of ticket 15 of schema changes at commit 894610b): 3 workers, `apply` in a loop, readers of the mirrors and consumers with foreign keys onto them, for 3 minutes. 0 of 281 runs that took the publishing lock failed, and no reader waited longer than 0.32 s; before the run tried its publishing again after meeting a lock, 2 of 265 had failed.

Limitations: one series each, one table shape, one size; how the lock grows with the rows was not measured.

## 18. A table without a key: replaced as a whole against changed by the difference of two bags

`experiments/12_keyless.sh` with `12_keyless*.sql`, 2026-12-09, for `.scratch/keyless-bloat/research.md`; the log is `.scratch/keyless-bloat/12_keyless.log`. `postgres:16-alpine`, 2 CPUs, 4 GB, `work_mem` 256 MB, `autovacuum_naptime` 15 s. The mirror is the 16-column table without a key or index, 10⁶ rows, 164 MB; the staging table is a TEMP table. A change set of p % is p % of the rows with another value, 0.1 % gone and 0.1 % new. A `CHECKPOINT` stands before every step that writes, so every page changed is written to WAL whole once. The "bag diff" groups staging and mirror by every column and keeps the groups whose counts differ; its publishing deletes by `ctid` with a check of the row's values and inserts the rest. Every case with a publishing compared mirror and staging afterwards with `EXCEPT ALL` both ways: equal in all of them.

Today's way, `DELETE` all and `INSERT` all in one transaction: 1.10 s (0.39 s and 0.70 s), 404 MB of WAL, and the table is 328 MB afterwards. The vacuum after it takes 0.19 s and 9 MB of WAL and leaves it at 328 MB.

The bag diff, with the first row of a group's `ctid`s taken by `min` and the others fetched in a second pass:

| Rows changed | Bag diff, before the transaction | Publishing transaction | WAL | Table afterwards | The keyed diff on the same rows |
|---|---|---|---|---|---|
| 0 % | 1.93 s | 0.001 s | 4 kB | 164 MB | 0.98 s |
| 1 % | 1.81 s | 0.10 s | 84 MB | 165 MB | 1.00 s |
| 10 % | 1.87 s | 0.43 s | 120 MB | 177 MB | 1.01 s |
| 100 % | 2.74 s | 3.76 s | 380 MB | 297 MB | 1.28 s |

- **A run takes longer, not shorter.** At 1 % changed 1.9 s against today's 1.1 s; at 100 % 6.5 s against 1.1 s, since the delete by `ctid` (1.99 s) and the insert from the diff (1.75 s) are both slower than today's two statements. The bag diff costs 1.8 to 2.1 times the keyed diff.
- **The transaction is short.** 0.10 s at 1 % against 1.10 s.
- **WAL does not follow the rows.** 1 % of the rows changed write 21 % of today's WAL: the changed rows lie on about every second page, and each page is logged whole after the checkpoint. This is the worst spread; rows changed side by side would write less. Not measured.
- **`work_mem` 4 MB:** bag diff 2.44 s, publishing 0.13 s at 1 %.
- **The `ctid`s as an array** (`array_agg` in one pass, 1 %): bag diff 2.39 s, publishing 0.50 s, the delete with a nested loop over the array.
- **Duplicates** (10 % of the rows twice, 1 % changed): with the array 3.32 s and 0.47 s. With `min` and a second pass the second pass was cancelled after 120 s: it joins 10,000 groups to the mirror by `IS NOT DISTINCT FROM` on every column, which no hash join can carry. The second pass as written is no option.
- **900 columns**, 30,000 rows (234 MB, shortened for the disk): bag diff 2.8 s, 9.2 s per 100,000 rows against the row comparison's 5.7 s (experiment 2).
- **Versions**, 1 % changed: 15 takes 2.50 s and 0.12 s, 19 takes 1.30 s and 0.10 s; WAL 84 MB on both.
- **A swap by rename:** a view keeps reading the renamed table, and `DROP TABLE` of it is refused.

The size of the mirror over 13 runs, 30 s apart, the last five with a `REPEATABLE READ` transaction open in another session that had not read the mirror; the bag series changes 1 % of the rows in every run:

| | Replaced as a whole | Bag diff |
|---|---|---|
| Runs 1 to 8 | 328 MB and 164 MB in turn | 165 MB rising to 174 MB |
| Runs 9 to 13, snapshot held | 328, 492, 655, 819, 983 MB | 176 MB rising to 181 MB |
| 60 s after the snapshot is let go | 983 MB, no dead row left | 181 MB |
| A run | 1.1 to 1.6 s | 2.0 s, of which 0.05 s in the transaction |

Replaced as a whole and with autovacuum in between, the file swings between once and twice the data: every second vacuum finds the free half at the end and cuts it off. With a snapshot held it grows by the whole table per run, and stays that large when the snapshot is gone, since the rows then lie at the end of the file. In the bag series autovacuum never ran: 130,000 dead rows are below its threshold of 200,050, so the series ended before its steady size showed.

**At 10⁷ rows, with the load on the server** (`bash 12_keyless.sh big`, the same day; logs `12_keyless_big.log` and `12_keyless_big_tid.log`). The mirror is 1.64 GB, the `ctid`s are an array. Beside the time: the CPU time of the whole container (backend, checkpointer, autovacuum; from its cgroup), the bytes it wrote to disk including the checkpoint after the step, temp files and WAL. The staging table is written either way and is not counted.

| | Time | In the transaction | CPU | Written to disk | of which temp files | WAL | Table afterwards |
|---|---|---|---|---|---|---|---|
| Today: replace, and the vacuum after it | 16.3 s + 10.4 s | 16.3 s | 13.3 s | 10.3 GB | 0 | 3.9 GB | 3.29 GB |
| Bag diff, nothing changed | 30.8 s | 0.01 s | 24.9 s | 3.4 GB | 2.9 GB | 0 | 1.64 GB |
| Bag diff, 1 % changed | 30.4 s | 2.6 s | 26.2 s | 4.2 GB | 2.9 GB | 0.8 GB | 1.65 GB |
| Bag diff, 100 % changed | 112.6 s | 69.9 s | 98.1 s | 30.4 GB | 6.0 GB | 8.3 GB | 2.97 GB |
| The keyed diff alone, for comparison | 25.6 s | | 18.7 s | 2.8 GB | 3.0 GB | 0 | |

- **The load moves from writing to computing.** At 1 % changed the server spends twice the CPU time and writes 41 % of the bytes and 21 % of the WAL; the vacuum of the whole table falls away. The comparison spills 2.9 GB of temp files in every run, as the keyed diff does (3.0 GB).
- **At this size the bag diff costs what the keyed diff costs:** 27.8 s against 25.6 s (30.8 s with nothing changed), 24.0 s of CPU against 18.7 s. With `work_mem` 4 MB it takes 45.0 s against 30.1 s and writes 8.9 GB.
- **The delete needs a TID scan.** Left alone, the planner joins the `ctid`s by hashing the whole mirror: 11.8 s for 110,000 rows, 1.1 GB of temp files, a transaction of 12.2 s. With `enable_hashjoin` and `enable_mergejoin` off inside the transaction it is a nested loop with a TID scan per row: 2.5 s, no temp file, a transaction of 2.6 s. The row of the table above is that one.
- **Every row changed is the bad case:** 7 times the time and CPU of today, 3 times the bytes written, twice the WAL (a deleted page and an inserted page each logged whole). Published as today after the comparison it would be the comparison (42.7 s, 39.5 s of CPU, 10.6 GB written) plus today's replace: 59 s, 53 s of CPU, 21 GB. Computed, not measured.
- **Memory** says nothing here: the container stood at its limit of 4 GB throughout, page cache included.

Limitations: every number is a single measurement. Not measured: a reader beside the runs, rows changed side by side, a bag series long enough for autovacuum, duplicates at 10⁷ rows, the forced TID scan at 100 % changed, and a whole run of the program, in which the read from the source comes on top on both sides.

## 19. JIT and the comparison of a table without a key on Postgres 18

2026-12-16, by hand, no script in `experiments/`. `postgres:18` (18.7) in Docker on arm64. The statement is the `CREATE TEMP TABLE _diff AS SELECT ... GROUP BY` over all columns of a table without a key. 46 columns, 32 of them `numeric` without precision in the statement run by hand and `numeric(7,5)` in the runs of the program, `work_mem` 1 GB, which makes the planner choose HashAggregate.

| About 600,000 rows | Duration |
|---|---|
| Postgres 14, HashAggregate | 3.0 s |
| Postgres 18, `jit = on` | cancelled after 180 s |
| Postgres 18, `jit = off` | 3.1 s |
| Postgres 18, `jit_expressions = off` | 3.0 s |
| Postgres 18, `jit_tuple_deforming = off` | cancelled after 120 s |
| Postgres 18, `enable_hashagg = off` (sort) | 6.9 s |

With `jit_above_cost = 0` and `work_mem` 1 GB on Postgres 18 the time grows with the square of the rows: 3,000 rows 0.9 s (14 ms with `jit = off`), 30,000 rows 84 s, 60,000 rows cancelled after 100 s.

Through the program, on Postgres 18 with `jit_above_cost = 0` and `work_mem` 1 GB: 0.8.0 loaded 30,000 rows in 1.6 s and its second run did not end within 60 s, in that statement, active, with no wait event. With `jit = off` set by the session the second run takes 1.4 s at 30,000 rows and 14.6 s at about 600,000 rows.

Not tried: any other Postgres version than 14 and 18.7 (15 to 17 and other 18 minors); which part of the JIT is at fault beyond `jit_expressions`; a table with other column types; another machine than this one. Single measurements.

## 20. A grid of runs: where the time goes and what was made faster

2026-12-16, `bench/grid.py`, the program as a real process per run, the seconds as the program reports them. Apple M2, 8 cores, 16 GB, macOS, Docker; one container per Postgres version (`postgres:16`, 16.16, and `postgres:18`, 18.7) with 2 CPUs and 4 GB, holding source and target, `autovacuum = off` so that whether a mirror has statistics is the grid's to say. Three shapes: `narrow`, the 16-column table of the experiments with 10⁶ rows and the key `id`; `keyless`, the same table without a key; `wide`, 300 columns (a `bigint` key, 99 `int`, 100 `numeric(12,2)`, 100 texts of 8 characters) with 100,000 rows. Three phases each: the first load, a run in which nothing changed, and a run after 1 % of the rows were updated, 0.1 % deleted and 0.1 % added. A fourth shape of 100 rows stands for the fixed cost of a run. Every cell is one run.

**The settings of a server.** 34 profiles, each a fresh target database with the settings as `ALTER DATABASE ... SET`: memory (`work_mem` 64 kB to 1 GB, `temp_buffers`, `hash_mem_multiplier`, `maintenance_work_mem`), the planner's costs (`random_page_cost` 1 and 100, `seq_page_cost` 100, the CPU costs at 1, `effective_cache_size` 8 MB), parallel query off, free and forced, statistics (`default_statistics_target` 1 and 10000, a mirror analyzed after every run), logging (`log_statement = all`, `auto_explain` with `log_analyze`, `log_min_messages = debug2`, the tracking switches), `synchronous_commit`, `wal_compression`, `commit_delay`, the join and plan-cache switches, and the `enable_*` switches a session does not pin. Both versions ran side by side, so a cell is good for a factor, not for a second: a profile is a finding from 1.3 times the default.

- **No setting but two made a run of 10⁶ rows markedly slower.** Every other profile stayed within the spread of the default (about ±20 % with the two grids side by side).
- **`work_mem = 64kB` with `hash_mem_multiplier = 1` on Postgres 18:** the check for a key that occurs twice (`SELECT 1 FROM _stage GROUP BY <key> HAVING count(*) > 1 LIMIT 1`) took 5.4 to 7.6 s instead of 0.4 s, and a run of the narrow table 1.6 to 1.9 times the default. `_stage` has no statistics, the planner expects 67 groups and takes a HashAggregate, which spills into 999,540 batches. By hand: 64 kB with the multiplier 2, or 256 kB with 1, take 0.5 s; after `ANALYZE _stage (id)` (60 ms) the planner sorts and the check takes 0.3 s, and under the default settings 0.27 s instead of 0.39 s. On Postgres 16 the same profile took 1.3 s for the check.
- **`commit_delay = 100000` with `commit_siblings = 0`:** a run of 100 rows takes 1.4 to 2.2 s instead of 0.4 s, since every statement that writes waits for the delay. A run of 10⁶ rows does not notice. Only a superuser sets it, a session cannot take it back, and nothing was changed.
- Under `work_mem = 64kB` the comparison itself takes 2 to 2.5 times as long on Postgres 16 (2.8 s against 1.1 s narrow, 5.2 s against 2.0 s wide): the hash join spills. That is what the setting asks for.

**Where the time goes** (the unchanged program, alone on the machine, Postgres 16, default profile; the steps are the server's time for the statement, from `pg_stat_statements`):

| Run | Whole run | Staging (read and write) | Comparison | Publishing | Other statements |
|---|---|---|---|---|---|
| narrow, first load | 9.1 s | 4.3 s | 0.5 s | 3.1 s | 0.8 s |
| narrow, nothing changed | 6.8 s | 4.1 s | 1.4 s | 0 | 0.5 s |
| narrow, 1 % changed | 6.4 s | 4.2 s | 1.1 s | under 0.1 s | 0.7 s |
| keyless, nothing changed | 7.1 s | 4.1 s | 2.6 s | 0 | under 0.1 s |
| wide, first load | 13.1 s | 8.3 s | 0.9 s | 3.3 s | 0.2 s |
| wide, nothing changed | 11.5 s | 8.4 s | 2.0 s | 0 | 0.2 s |

Staging is 60 to 75 % of every run. A profile of the run process (cProfile, narrow, nothing changed, 6.3 s): 2.0 s inside the connector reading the source and 2.1 s inside the driver writing the `COPY`, one after the other in one thread. The other statements of a keyed run are the check for a key that occurs twice (0.4 to 0.5 s) and the one for a null key (0.1 s). Of a first load's publishing, the insert into the mirror takes 2.1 to 3.4 s for 10⁶ rows, with the primary key filled row by row and the rows copied into `_diff` before.

**What was tried, by hand in one session on the narrow table**, each twice:

| Variant | Before | After | Taken |
|---|---|---|---|
| The source read in one thread, the `COPY` written in another, a queue of two batches between them: staging alone | 4.4 s | 3.3 s | yes |
| The same, wide table | 9.1 s | 6.6 to 7.3 s | yes |
| First load: the mirror without its key, `INSERT ... FROM _stage`, the primary key after it, against `_diff`, its count and the insert into a mirror with the key | 5.4 s | 3.1 s | yes |
| `numeric` selected as text: 100 columns `numeric(12,2)`, 100,000 rows, the read alone through the driver (the server's own `COPY` of them: 1.66 s binary, 0.46 s text) | 2.9 s | 2.0 s | yes |
| `ANALYZE` of the key columns of `_stage` before the key checks | see above | | yes |
| The comparison as one `FULL JOIN` instead of an anti join and a left join | 1.35 s | 1.18 s | no: 3 % of a run, at the core of the comparison |
| `ANALYZE _stage` (all columns) before the comparison | 1.40 s | 1.40 s | no |
| `work_mem = 256MB` for the comparison | 1.35 s | 1.10 s | no: a server's memory is not the program's to take |

The read of the wide table by column type, through the driver, 100,000 rows: 99 `int` 1.85 s, 100 `numeric(12,2)` 2.92 s, 100 texts 2.08 s, all 300 together 6.2 s (6.7 s through the connector, of which 0.5 s is the cast of the numerics to decimals).

**Before and after**, the program at 0.9.1 and at 0.9.2, each alone on the machine, seconds of the whole run as the program reports them, default profile:

| Run | 0.9.1, Postgres 16 | 0.9.2, Postgres 16 | 0.9.1, Postgres 18 | 0.9.2, Postgres 18 |
|---|---|---|---|---|
| narrow, first load | 9.1 | 6.0 | 8.8 | 5.7 |
| narrow, nothing changed | 6.8 | 5.7 | 6.8 | 5.8 |
| narrow, 1 % changed | 6.4 | 5.2 | 6.3 | 5.1 |
| keyless, first load | 5.3 | 3.9 | 5.4 | 4.0 |
| keyless, nothing changed | 7.1 | 5.8 | 8.2 | 5.8 |
| keyless, 1 % changed | 7.1 | 6.0 | 8.6 | 5.6 |
| wide, first load | 13.1 | 8.2 | 15.3 | 8.0 |
| wide, nothing changed | 11.5 | 6.9 | 13.1 | 7.7 |
| wide, 1 % changed | 10.3 | 6.6 | 11.6 | 7.1 |
| 100 rows, nothing changed | 0.4 | 0.4 | 0.4 | 0.4 |
| narrow, nothing changed, `work_mem = 64kB`, `hash_mem_multiplier = 1` and the smallest `temp_buffers` | 8.7 | 6.3 | 11.4 | 5.2 |

Staging fell from 4.1 to 4.3 s to 2.8 to 2.9 s on the narrow table and from 8.3 to 10.2 s to 5.0 to 5.3 s on the wide one. The counts of every run are the same in both versions. Under 0.9.2 the profiles `default_statistics_target = 10000` and `vacuum_cost_delay = 100ms` with `vacuum_cost_limit = 1`, which would shape the new `ANALYZE`, stay at the default's times: a session pins both.

**A run of 100 rows** takes 0.17 s inside the process, 0.09 s of it the two connections the driver opens and 0.06 s the run's 58 statements; importing the program costs another 0.1 s, most of it pyarrow and the driver. Nothing was changed there.

Limitations: every cell is one run, the spread between two runs of a cell is about 10 % alone on the machine and 20 % with two grids side by side. Source and target share one container with 2 CPUs, so reading and writing compete for them; on two machines the overlap should gain more, which was not measured. Not measured: 10⁷ rows, the other connectors (the thread serves all of them, the text of `numeric` only `postgres`), a source on a real network, Postgres 14, 15, 17 and 19 in the grid (the tests ran on 16 and 18), and several runs at once.

## 21. A grid of types and of the share of changed rows

2026-12-16, by hand, the scripts not kept. Apple M2, Docker on macOS, `postgres:16-alpine` with 2 CPUs and 4 GB, adbc-driver-postgresql 1.13.0, pyarrow 26.0.1. Single measurements unless said.

**Types.** 50,000 values of one column each: the driver's write of an Arrow array into a TEMP table (`adbc_ingest`), and for about 35 Postgres types the read through the `postgres` connector and the write of what was read. Microseconds a value:

| Type | Write | Read |
|---|---|---|
| integers, floats, `bool`, dates, times, timestamps, intervals, `uuid` | 0.3 to 0.6 | 0.8 to 1.5 |
| text of 32 characters, `bytea`, `json`, `jsonb`, ranges, `inet`, enums and the other types read as text | 0.3 to 1.0 | 0.9 to 1.8 |
| arrays of three integers, texts or numerics | 1.1 to 1.4 | 1.5 to 1.8 |
| `decimal128`, as `numeric(12,2)` arrives | 0.9 to 1.1 | 1.5 |
| text of 2,000 characters | 15 | 12 |
| **`decimal256`**, as `numeric` without precision, `numeric(40,5)` and `money` arrive | **96 to 103** | 1.2 to 1.5 |

- **The driver writes a `decimal256` a hundred times slower than a `decimal128`**, whatever its precision, scale or digits: `decimal256(39,2)` 91 µs, `(40,5)` 101 µs, `(76,0)` 91 µs, `(76,38)` 103 µs, linear in the rows (5,000 and 20,000 rows: 105 and 103 µs a value). The backend waits for the client meanwhile (`ClientRead` in every sample), so the time is the driver's.
- **As text it is not slow:** Arrow casts 20,000 such values to strings in 9 ms, the driver writes the strings at 1.4 µs a value, and `ALTER TABLE ... ALTER x TYPE numeric USING x::numeric` takes 9 ms for them.
- **The form in the target.** The driver's write of `1.5` as `decimal256(76,38)` arrives as `1.5` with scale 1, the text as `1.50000000000000000000000000000000000000` with scale 38; `trim_scale(x::numeric)` gives the driver's form. Compared as text and scale on Postgres 14, 16 and 18 for `decimal256(76,38)`, `(40,5)`, `(76,0)`, a negative scale and a scale above the precision (0, values with trailing zeros, `1200`, `1e20`, `1e-20`, 38 digits on either side, the largest and smallest, null; Arrow writes some of them with an exponent): no difference.
- A date of Arrow's `date64` is refused by the driver (`nanoarrow call failed`); no shipped connector delivers one. Not changed.

Through the program, a source table of 200,000 rows with a `numeric`, a `numeric(40,5)` and a `money` among 11 columns, and one of 220,000 rows without a key with one `numeric`; the published 0.9.2 against 0.9.3:

| Run | 0.9.2 | 0.9.3 |
|---|---|---|
| keyed, first load | 60 s | 2.2 s |
| keyed, 2 % changed | 59.8 s | 2.1 s |
| without a key, first load | 21.5 s | 1.2 s |
| without a key, 330 copies gone | 21.6 s | 1.4 s |

After every run the mirror was hashed row by row as text: the same hash under 0.9.1, 0.9.2 and 0.9.3, and the sums of the columns are the source's.

**Who waits while the driver writes.** 10⁶ rows of the 16-column table from Arrow into a TEMP table: 3.1 to 3.2 s from the macOS client through Docker's forwarded port, the backend waiting for the client in 60 % of the samples; 1.8 to 1.9 s from a Linux client in a container on the same Docker network; 0.96 s for the server's own `COPY ... FROM` of the same rows from a file. The size of the batches (65,536 rows to all in one) changes nothing. So the seconds of every section taken on this laptop overstate what goes over the connection by about 1.7 times, and section 20's staging with them.

**The `file` connector.** A Parquet and a CSV file of the same 10⁶ rows: the read alone 0.16 s and 0.36 s; a first load 6.5 s and 7.9 s, a run in which nothing changed 7.8 s and 5.7 s, of which the driver's `COPY` is 2.4 to 3.3 s and the comparison 2.1 to 2.9 s. Nothing in the connector is what a run waits for.

**The share of changed rows**, the 16-column table with 10⁶ rows and the key `id`, the published 0.9.2, the server's seconds for the statements above 0.3 s:

| Rows changed | Whole run | `COPY` | Comparison | `UPDATE` of the mirror | `INSERT` into the mirror | Change log |
|---|---|---|---|---|---|---|
| 10 % | 7.1 s | 3.0 s | 1.5 s | 1.0 s | under 0.3 s | under 0.3 s |
| 50 % | 11.2 s | 3.1 s | 2.1 s | 3.4 s | 1.25 s | 0.4 s |
| 100 % | 15.4 s | 2.9 s | 1.8 s | 5.9 s | 3.0 s | 0.9 s |
| half of the rows deleted | 6.7 s | 1.6 s | 2.1 s | (the `DELETE`: 1.9 s) | | 0.4 s |

Without a key the same changes take 6.4 s, 8.8 s and 9.1 s; from more than half the table is replaced as a whole.

- **The `INSERT` inserted nothing and took up to 3 s:** `... WHERE _op = 'I' OR _op = 'U' AND NOT EXISTS (SELECT FROM ONLY <mirror> m WHERE <key>)` looks up every updated row in the mirror, for the row a person deleted while the run compared. The `UPDATE` before it says whether there is one: it updates exactly the updated rows that are there and holds them until the commit. 0.9.3 sends the `INSERT` with `WHERE _op = 'I'` when the `UPDATE` found them all, no column went and the key is the mirror's.
- Back to back, 0.9.2 and 0.9.3 twice each, three runs with every row changed and one with every second: the `INSERT` took 1.05 to 2.9 s and 0.72 to 0.77 s under 0.9.2 and 0.04 to 0.12 s under 0.9.3. **The whole run is not measurably faster:** 12.8 to 20.1 s under 0.9.2 (mean 15.7 s) against 11.7 to 16.0 s under 0.9.3 (mean 14.3 s); the `UPDATE` alone ranges from 4.6 to 8.8 s between runs.

Limitations: one laptop, the forwarded port in every number but the Linux client's, no repetition of the type grid, the temporary space of the staging table's rewrite not measured, 10⁷ rows and several runs at once still not measured.

## 22. Reading what changed

2026-12-25, a laptop (8 cores, 16 GB), source and target in one Postgres 16 container, 10⁶ rows of 16 columns, key `id`, an index on `updated_at` in the source, 200 rows changed before each run. Claim to publish, one to two runs each:

| Read | Rows read | Time |
|---|---|---|
| first load | 1,000,000 | 10.6 s |
| whole | 1,000,000 | 12.0 s, 9.9 s |
| what changed | 380, 576 | 0.24 s, 0.14 s |
| what changed, with an index on the mirror's column | 1,173 | 0.11 s |

Limitations: few runs, one table shape, no network between source, worker and target; 10⁷ rows and a source without an index on the column not measured.

## 23. The distance to the target

2026-12-25, the same laptop. A proxy between the program and Postgres held every direction back by half the round trip. A table of 100 rows that did not change; `rowvioli run`, whole command, three runs each, which differed by 0.1 s at most:

| Round trip | 0.10.1 | 0.11.0 |
|---|---|---|
| 1 ms | 0.8 s | 0.6 s |
| 10 ms | 3.3 s | 2.0 s |
| 30 ms | 7.5 s | 4.4 s |

The program waited for the target 192 times in 0.10.1 and 111 times now, for the source 38 and 23 times (worker and run process together, counted by the proxy of `tests/test_round_trips.py`). Of the rest some 40 are the driver's own, 14 at the opening of each of three connections.

Limitations: a proxy, not a network; no loss, no limit of bandwidth.

## 24. Why a row is what it is

`rowvioli why` and `rowvioli touches` (decision 66), 2026-12-27, PostgreSQL 16 in a container on a laptop, the default settings, while other work ran on the machine.

**Time.** Three mirrors made by rowvioli: 1,000,000 orders, 20,000 customers, 1,460 exchange rates, then 20 rounds of small changes (41 publishes). Above them a dbt project of seven models: two views, `orders_eur` (a row per order), `revenue` (by month and country, 96 rows of about 10,000 orders each), `growth` (`lag` over `revenue`), and three more. Median of three.

| Question | Time |
|---|---|
| The SQL of `revenue` itself, over the built `orders_eur` | 0.13 s |
| `why` for a row of `orders_eur`: 3 makers | 0.09 s |
| `why` for a row of `revenue`: 14,907 makers, proven | 0.8 s |
| `why` for a row of `growth`: 24,989 makers, proven | 3.2 s |
| `why --since` for a row of `orders_eur`, 41 publishes | 0.7 s |
| `why --since` for a row of `revenue`, 41 publishes, three of them moved it | 6.7 s |
| `touches` for an order, through seven models and three tests | 1.6 s |
| `why` through three views with 25 windows, each with a partition of its own, over 3,000 rows (the view itself: 0.01 s) | 2.6 s |
| `why` for a share of a total over 100,000 rows, all of them makers: `sum(a) / (SELECT sum(a) ...)`, a window, a cross join | 1.1 to 1.3 s, up to 48 MB of temporary files |

**Whether it is right.**

- TPC-H (scale 0.01) and TPC-DS (57 MB with indexes) as views, 120 queries that Postgres can run within 20 seconds: of the first five rows of each, every row was proven in 118; two ran into the time limit of 20 seconds, which `why` said. 27 queries have no rows at this size and show only that nothing breaks.
- Random queries, some 40 building blocks nested up to three deep (joins, groups, windows, set operations, subqueries, LIMIT, shares of a total, a `WITH` inside a `WITH` of the same name), over small tables with nulls and duplicates, half of them as views, as Postgres writes them back. For each: the makers alone must give the row, a row that changes when a base row is deleted must have it as a maker, `touches` must be the inverse of `why`, and what is known of the row must not change its makers. Over the night they found faults that the written shapes had not (`IS NOT NULL`, `OFFSET`, one alias inside and out), all mended. The last 25,000, on the code as it is: 2,712 had no rows; in eight a row was not proven, and `why` says so (`LIMIT` or `lead` over equal rows, a sum over what `EXCEPT`, `NOT IN`, `NOT EXISTS` or `>= ALL` left); in 39, deleting a base row changed a row that it did not make, by moving another row into its group or under its `LIMIT`. No wrong answer was called proven.
- Seven public dbt projects (jaffle-shop and its classic form, the MRR playbook, the integration tests of dbt_utils, and Fivetran's Stripe, HubSpot and Shopify packages), some 560 models and 660 tests, asked by a reviewing agent. No answer was wrong: 3,264 deletions of rows that were no maker never changed the row asked for, and 188 pairs of `why` and `touches` agreed. But the rewriting took seconds to minutes on deep projects, and with long schema names 69 models ended in an error. Both were mended then. **These projects were not run again after that**; what stands for them are tests of the same shapes, such as a chain of 31 views with three `WITH` each.

Limitations: one machine, one shape of data, a target in memory, at most 10⁶ rows.

## Summary

| Claim | Evidence |
|---|---|
| Publishing leaves mirror equal to the source | experiments 1 and 6 |
| Consumers never see an empty table | prototype, with a reader running alongside |
| The row comparison scales with the amount of data, not abruptly with the column count | experiment 2 |
| The limits per source and per target hold under concurrency | experiment 5 for the earlier form, prototype for the current one |
| A dead run is detected and retried after the pause | experiment 5, prototype |
| One driver can do everything a run needs on one connection | experiment 8 |
| Nothing is visible to another connection before the COMMIT | experiment 8, without a reader running alongside |
| A killed process releases its lock | experiment 4 |
| Connections cannot be read without the private key, and tampering is detected | experiment 7. The prototype sealed whole blocks and rejected a copied ciphertext and a wrong private key. |
| A killed process cannot publish | prototype: killed while filling, at the diff and while publishing, the mirror stayed unchanged |
| A process per run costs 0.1 to 0.2 s | prototype |
| A transaction-mode pooler is caught, idle or busy, by `pg_backend_pid()` read on the control connection twice and on a second connection once, and by the driver's statement it loses | experiment 14 |
| A whole run on 300 columns costs no more per cell than on 8; 100,000 rows take about 11 s, three times the rows 3.5 times as long, and the read from the source is most of it | experiment 15 |
| The first run after the upgrade reads a change log under two keys at about 0.6 s per million rows | experiment 16 |
| A change of columns of a mirror of 500,000 rows locks out its readers for 1.4 to 3.4 s; under load no run failed on a lock and no reader waited longer than 0.32 s | experiment 17 |
| A table without a key changed by the difference of two bags writes 4 kB of WAL when nothing changed and 21 % of a full replace when 1 % did, keeps its size where a replace doubles it or, under a held snapshot, adds the whole table per run; a run takes 1.7 times as long at 1 % changed and 6 times at 100 % | experiment 18 |
| On Postgres 18 with `jit` on, the hash comparison of a table without a key takes quadratic time (30,000 rows 84 s); with `jit = off`, which a session of the program sets, about 600,000 rows take 3 s | experiment 19, by hand |
| A run of 10⁶ rows of 16 columns takes 6.0 s for a first load and 5.7 s when nothing changed, 100,000 rows of 300 columns 8.2 s and 6.9 s, a sixth to 40 % less than before 0.9.2; of 34 setting profiles only a minimal `work_mem` with `hash_mem_multiplier = 1` on Postgres 18 made a run markedly slower, which an `ANALYZE` of the staging table's key columns ends | experiment 20 |
| A decimal of more than 38 digits, as a `numeric` without precision arrives, costs the driver about 100 µs a value to write and 1.4 µs as text: 200,000 rows with three such columns take 2.2 s instead of 60 s since 0.9.3, with the same mirror; no other of some sixty types stands out | experiment 21 |
| A run that reads what changed takes 0.1 to 0.24 s where 200 of 10⁶ rows changed, against 10 to 12 s for the whole table | experiment 22 |
| At 10 ms to the target a run of a small table takes 2.0 s instead of 3.3 s, at 30 ms 4.4 s instead of 7.5 s | experiment 23 |
| A row of a view or dbt model names the rows it was made from and proves them: 0.8 s for a sum over 10,437 of 10⁶ orders, 0.09 s for a single order, 6.7 s with what changed it in 41 publishes | experiment 24 |
