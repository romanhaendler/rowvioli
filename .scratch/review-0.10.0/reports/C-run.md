# Review C: the core of one run (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Reproduced by the reviewer on Postgres 16 unless said; leads until the
coordinating session verifies them.

## Findings

1. **A table without a change log fails every run that changes its columns when its schema has a relation
   `<table>__history`** (defect). `check()` leaves a person's `<table>__history` alone beside a table with
   `log = false` or without a key, but `lock()` and `carry_out()` touch the history name whatever the table is:
   `lock()` takes it into its `LOCK TABLE`, and its ownership query calls `has_table_privilege(relowner, <change
   log>, ...)` on a change log that does not exist: 42P01, withheld, on every run; an added source column is
   enough. Past that, `carry_out()` would drop the person's view. Way out: the history view only where
   `t["key"] and t["log"]`, in `lock()` and in `carry_out()`.
2. **Putting back a primary key a person changed or dropped probes the mirror once per U row without an index**
   (performance; a table can get stuck). `publish()` 892: with `plan["key"]` set the definition's key is added
   only after the rows, and `INSERT ... WHERE _op = 'I' OR _op = 'U' AND NOT EXISTS (...)` cannot become an anti
   join because of the OR: a seq scan of the mirror per U row. 100,000 rows with 5,000 changed: 13 s for the
   one statement; a million with 50,000 would pass `max_seconds`, roll back, and repeat. Way out: the probe as a
   second branch, `... WHERE _op = 'I' UNION ALL SELECT ... WHERE _op = 'U' AND NOT EXISTS (...)`, one statement
   still (measured 56 ms to 2 ms unindexed).
3. **A key that names a column twice passes `apply` and fails every run** with a withheld 42701
   (`ADD PRIMARY KEY ("id", "id")`). Way out: refuse it in `definition.read`; the `dict.fromkeys` of the ANALYZE
   goes then.
4. **A change log created over an existing mirror copies a person's NOT NULL** (`LIKE` in `write_log` 1297): a
   table that ran with `log = false`, a column a person set NOT NULL, then `log` on; when that column goes from
   the source, the U rows with null in it fail every run. Way out: create the change log without constraints.
5. **Under a primary key a person changed, the delete limit counts shrinkage, not the diff's deletes** (low).
   `load()` 124: `None if plan["key"] ...` where only `by == "definition"` replaces the mirror. From the source.
6. **A table with a key fires a consumer's statement triggers on every run, one without a key only when rows
   change.** Two comments state opposite rules (884 to 894 against 901). A decision, not a fix.
7. `publish()` 904: `SET LOCAL enable_tidscan = on` and `enable_nestloop = on` are dead, the session pins them.
8. **The count(*) of the mirror in `check_delete_share` is known from the diff**: `before = rows_read - inserted
   + deleted`, exact with a key and without; nothing to check when `deleted` is 0. A count only where no diff
   ran. One full scan of the mirror less per run.

Further: the null-key scan of `_stage` could ride on the duplicate check (0.1 s per million rows); about 30
catalogue statements of 2 ms each per run, some repeated.

Lead: a CSV with a column named like a system column (`xmin`) fails with the driver's words and no way out.

## Held up

The diff without a key (copies, nulls, json, columns named like the helper names) over five runs; the diff with a
key, the replay of the change log and the history view through updates, deletes, a column gone, a change of key
and a retired column; the cuts of the stretches; odd and alias-like column names; the `closed` pass; `prune` at
its edges; a person's DELETE between compare and publish; the shortcut of the `lost` probe; the retry loop of
publish (counts rebound, the view's snapshot read afresh, TEMP tables outside the transaction); SET LOCAL and
savepoints; every error path reaching `fail()`.

## Not covered

SIGINT and `max_seconds` during `aside()` (read only), Postgres other than 16, a consumer's triggers beyond
reading, `log_keep` across several stretches, more than 300,000 rows.
