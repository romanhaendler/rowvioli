# 19: Groups: prototype of the connector contract and the claim

**Blocked by:** 04

**Status:** resolved

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

A prototype, nothing merged into `src/`. Spec section "Groups", the points "Claim" and "One moment of the source". Find the shape of (a) the optional addition to the connector contract that gives one moment for several reads, tried with the `postgres` connector (one transaction, one snapshot), and (b) the claim of a group under the counting lock, tried with concurrent workers (prior art: `experiments/05_claim.*`). Say how tickets 20 to 23 should be cut if this cut does not fit; if a ticket seems to need more than Opus, cut it smaller.

## Acceptance criteria

- [x] The answer stands under `## Answer` here: the contract's addition as a signature with its semantics, the claim as SQL, both with what was run and observed.
- [x] The price in run time and in held locks is stated in numbers from the prototype.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Answer

`experiments/11_groups.py` (entry in `experiments/README.md`) runs against Postgres 16 in a container, from macOS, in
about 80 s. Nothing under `src/` or `tests/` changed, so the suite was not run and the CHANGELOG has no entry: a user
notices nothing. The numbers below are from one run; the source timings swing with the writer that runs alongside.

### A. One moment of the source: the contract's addition

```python
def moment(connection):  # optional, next to read()
    """A context manager that yields a connection to give read() in place of `connection`: every read with it, inside
    the `with`, sees the source as it stood when the `with` was entered."""
```

- **The run's side** is one line in `stage()`'s caller: `with getattr(connector, "moment", contextlib.nullcontext)(connection) as c:`.
  The run enters it once for a group of more than one table (a group of one stays a table on its own, story 68),
  reads the group's tables one after the other with `c`, each reader to its end before the next read starts, and leaves
  it once the last table is staged, before the diffs and the publish. Without `moment` (`file`, `rest`, `odbc`, a
  connector of one's own) `nullcontext` yields the connection as it is and the tables are read one after the other as
  today (story 77).
- **What `c` holds is the connector's own**; the run only hands it to `read()`. The values a reason scrubs are taken
  from the decrypted connection before the moment, as today; nothing a moment adds is a secret.
- **Leaving** closes what the moment opened on every way out: a failed read, a cancel by SIGINT (`work.interrupt()`),
  the end of the reads. A run process that is killed takes its source connections with it, as today.

**Tried** with the `postgres` connector's own `read()` (the prototype swaps the driver's `connect` for the length of a
call, which is what the connector's few added lines would do). Source: `orders` (10,000 rows) and `order_lines` (30,000,
three per order); a writer inserts an order with its three lines and deletes the oldest with its lines, in one
transaction each, as fast as it can (about 3,800 transactions during the test). A group's read: `orders`, 0.2 s pause
(the time a run stages a table), `order_lines`; it fits when both name the same orders, three lines each. Ten rounds
each:

| | reads that fit | the two reads, median | held in the source between the reads |
|---|---|---|---|
| without `moment` (today) | 0 of 10 | 168 ms (2 connections) | nothing |
| one transaction, repeatable read | 10 of 10 | 108 ms (1 connection) | `AccessShareLock` on `orders`; 1 session idle in transaction |
| one exported snapshot, imported by each read | 10 of 10 | 235 ms (3 connections) | no lock on either table; 1 session idle in transaction |

**For `postgres`, one transaction** (ticket 23), as the spec says: the fastest (one connection instead of one per read)
and the fewest lines. `moment` opens a connection, sets `REPEATABLE READ, READ ONLY` and takes the snapshot with a first
statement, yields `connection | {"transaction": conn}`, and closes it at the end; `read()` takes that connection when
it is there and closes in its `finally` only one it opened. Measured too: the driver opens a transaction by itself
(autocommit off), and `SET client_encoding` before `SET TRANSACTION` is allowed, so `read()` keeps its first statement.

**Its price:** the session idle in transaction holds back the source's vacuum horizon for the group's whole read phase
instead of one table's read, and the `AccessShareLock` of every table read stays until the last one is staged: an
`ALTER TABLE`, `TRUNCATE` or `VACUUM FULL` of `orders` in the source waits for the read of `order_lines` too, and every
query queued behind it. The exported snapshot fits the same signature and holds no table lock between reads, at one more
connection per read; it fails when the source ends the idle exporting session (`idle_in_transaction_session_timeout`)
before the last read has imported the snapshot. Not tried: either variant on a standby or behind a pooler.

### B. The claim of a group

`claimable.sql` gives one row per group, a table without a group being a group of one, and today's `row_number()` and
`LIMIT` become running sums of the groups' sizes. The column `"group"` on `_rowvioli.tables` is ticket 10's.

```sql
WITH held AS (
    SELECT l.classid::int AS source_id FROM pg_locks l
     WHERE l.locktype = 'advisory' AND l.objsubid = 2 AND l.granted AND l.classid <> 0
       AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())),
unit AS (
    SELECT st.source_id, array_agg(st.id ORDER BY st.id) AS ids, count(*) AS size,
           min(src.parallel) - (SELECT count(*) FROM held h WHERE h.source_id = st.source_id) AS free,
           CASE WHEN bool_and(st.attempted_at IS NOT NULL)
                THEN max(extract(epoch FROM now() - st.due_at) / extract(epoch FROM st.max_age))
                     FILTER (WHERE st.due_at <= now()) END AS overdue
      FROM _rowvioli.status st JOIN _rowvioli.tables t ON t.id = st.id JOIN _rowvioli.sources src ON src.id = st.source_id
     GROUP BY st.source_id, t."group", CASE WHEN t."group" IS NULL THEN st.id END
    HAVING bool_or(st.due_at <= now()) AND bool_and(st.status <> 'loading')
       -- max_running is set by hand, not by apply: a group that can never fit must not hold back the others
       AND count(*) <= (SELECT max_running FROM _rowvioli.meta)
       AND ($1::text = '' OR min(st.source) = $1::text) AND ($2::text = '' OR bool_or(st.source_table = $2::text))),
fits AS (
    SELECT * FROM (SELECT *, sum(size) OVER (PARTITION BY source_id ORDER BY overdue DESC NULLS FIRST, ids[1]
                                             ROWS UNBOUNDED PRECEDING) AS upto FROM unit) u
     WHERE upto <= free)
SELECT ids, source_id, overdue FROM (
    SELECT *, sum(size) OVER (ORDER BY overdue DESC NULLS FIRST, ids[1] ROWS UNBOUNDED PRECEDING) AS upto_all FROM fits) f
 WHERE upto_all <= (SELECT max_running FROM _rowvioli.meta) - (SELECT count(*) FROM held)
 ORDER BY overdue DESC NULLS FIRST, ids[1]
```

The claim transaction of `load.claim()` stays as it is, with `ids` in place of `id`: under `pg_advisory_xact_lock(0, 0)`
it takes the first row, `SELECT pg_advisory_lock($1, id) FROM unnest($2::int[]) id`, counts the attempt on every table
(`WHERE id = ANY(ids)`), closes the newest `running` run of each table as `worker lost`
(`run IN (SELECT max(run) ... WHERE "table" = ANY(ids) GROUP BY "table")`) and inserts one run per table. The worker's
`count(*)` of the claimable rows stays the number of run processes to start: one per group.

- **A group claimable when one table is due and none is loading** (`bool_or` / `bool_and`). Ranked never tried first
  when one of its due tables was never tried, else by its most overdue table.
- **A request for one table is a request for the group** without a change in `work.request()`: `requested_at` makes that
  table due, which makes the group claimable, and `$2` matches any table of the group.
- **A group that does not fit yet holds back what ranks after it** ("reserve"): with sizes of 1 the running sums are
  today's `row_number()` and `LIMIT`. The alternative, "skip" (any group that fits now), starves a group whenever single
  tables keep its source busy. A scoped `run erp` ranks within its scope, as today.

**Tried:** sources `erp` (`parallel` 3; group `sales` of 3 tables and 6 single tables) and `crm` (`parallel` 2; group
`people` of 2 and 3 single), `max_running` 4, every `max_age` 0.1 s so that the limits always bind; 8 concurrent
claimers, each holding a claim for 0.05 to 0.15 s per table (its tables one after the other), then one publishing
transaction and the release; a probe every 20 ms under the counting lock, 20 s per rule:

| rule | most held: erp / crm / all | held on average | a group partly held | claims of `sales` / `people` / single | claim, median / max |
|---|---|---|---|---|---|
| reserve | 3 / 2 / 4 | 2.77 of 4 | 0 times | 23 / 23 / 204 | 3.8 ms / 99 ms |
| skip | 3 / 2 / 4 | 3.91 of 4 | 0 times | 2 / 24 / 603 | 2.9 ms / 86 ms |
| today (no groups) | 3 / 2 / 4 | 3.94 of 4 | (no groups) | – / – / 708 | 3.6 ms / 51 ms |

Also observed, each `ok`: `run erp public.orders` claims the three tables of `sales`; a claim of `sales` whose
connection dies is followed by a claim that closes all three of its runs as `worker lost`; with `max_running` 2 the group
of 3 is left out and `run erp` claims a single table. The claimable query at 1,014 tables (500 of them in groups of 3):
median 9.2 ms, today's 5.4 ms.

### The price, in numbers from the prototype

- **Run time:** a group is as slow as the sum of its tables, and every table lock of it is held for that sum: 316 ms
  per run for `sales` (3 tables), 205 ms for `people` (2), 119 ms for a single table. In table-lock time a group of k
  tables costs about k² times a table's run instead of k times.
- **Held slots:** while a group waits for its slots, "reserve" keeps them free: with the limits always binding, 2.77 of
  4 table locks held on average against 3.94 today, about 30 % of the target's slots idle. Only when the limits bind.
- **The claim:** median 3.8 ms against 3.6 ms today under 8 claimers; the claimable query at 1,014 tables 9.2 ms
  against 5.4 ms.
- **The source:** with one transaction, one connection for the group instead of one per read, no extra time (108 ms
  against 168 ms for the two reads); the vacuum horizon and each read table's `AccessShareLock` held for the group's
  whole read phase.
- **The target's publishing transaction** was not measured here: it lasts the sum of the group's publishes (1.9 s at
  10⁶ rows for one table, `experiments/01_publish.sql`). Its `now()` is the one `_loaded_at` of every table (story 62),
  since `write_log` and `loaded_at` already take the transaction's `now()`.

### How a group's run fits `ask()`, `interrupt()` and `record()`

- `ask()` does not change: the worker asks the same questions, and a group is one row of the claimable count.
- **The run's lines:** the process says one `claimed` line with the list of its target tables and runs (a list of one
  for a table on its own) and one answer line per table. The worker keeps one claim per process with these lists,
  says `started` and the answer per table, and is done with the process once every table has its answer.
- `interrupt()` stays one SIGINT per process; `max_seconds` is equal in a group (ticket 20), so it bounds the group's
  run (story 73). `end_lost()` maps every run of a group to its process and asks it once.
- `record()` takes `run = ANY($1)` in its two statements and gives one answer and line per table. The one publishing
  transaction writes every `ok` of the group or none, so the row stays the truth for the group as for a table.

### How tickets 20 to 23 should be cut

- **20** stays. `apply` checks `parallel`; `max_running` is set by hand in `_rowvioli.meta`, so the claim leaves out a
  group larger than it (the SQL above) and nothing at `apply` needs to.
- **21** cannot be tested as cut: a claim of a group holds every table's lock, so its process must load every table.
  It should include that the process loads the group's tables one after the other, each published as today in its own
  transaction, with the run's lines and `record()` as above. That is a whole state of its own: claimed and counted as
  one, published one by one.
- **22** is the largest and should be cut in two. The TEMP tables `_stage` and `_diff` have fixed names, 27 times in
  `load.py`, and `publish()` opens and commits its own transaction inside `load()`'s ten-second retry loop around
  `lock()`. **22a** (Sonnet): a table's staging table and diff carry names of their own, so several stand in one run;
  nothing changes for a user. **22b** (Opus): one publishing transaction: one `LOCK` over the objects of every table of
  the group, each table's plan, mirror, change log and record in it, the retry loop around the whole, and the reasons
  on the other tables.
- **23** stays (Opus), with the shape above: `moment` for `postgres` as one transaction, the one line in the run, the
  page and the decision.

## Comments

The tickets this prototype prepared (20 to 23) are left out of 0.6.0. Left out of 0.6.0 by the owner on 2026-12-02: as long as only a `postgres` source can give one moment and every other group promises no more than one `_loaded_at`, the risk that a user reads more into `group` than it gives is too high. What was found stays in ticket 19 (`experiments/11_groups.py`).

Resolved on branch `after-0.5.2`, from t-19 (259adb1); in 0.6.0.
