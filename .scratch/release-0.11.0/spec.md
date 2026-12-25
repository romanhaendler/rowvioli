# 0.11.0: read what changed, and a target that is far away

Status: ready-for-agent

Four reviews and three waves of shakedowns before 0.10.1 left few defects to find by reading. So this round measured
where nobody had measured, and took up the one step the owner had chosen and nobody had built.

## Problem Statement

1. **Every run reads the whole table.** A table of 10⁷ rows of which 200 change costs over a minute, every five
   minutes. Reading only what changed was the most frequent gap in the shakedown of 2026-11-17 and the owner's first
   choice for a step of the schema (`.scratch/migration/spec.md`, item 5). It stands under "Not built" since 0.1.0.
2. **A run's time is the distance to the target.** Every benchmark had worker and target on one machine. With 10 ms
   between them `run` on a table of 100 rows takes 2.7 s instead of 0.5 s, with 30 ms 6.5 s: a run process makes 131
   round trips, because the driver needs three for a statement without a parameter and two for one with.
3. **`load.py` holds 2,100 lines**: reading, planning, publishing and the process around them.

Looked at and left alone, since the measurement gave no reason: the worker's question (5 to 21 ms with up to 2,000
tables and 876,000 runs), the claim (4 to 7 ms), the views `status` (10 to 59 ms) and `freshness` (66 to 218 ms).

## Solution

**Reading what changed.** One setting of a table, a fact and no mode: `changed_at = "updated_at"`, the column of the
source that says when a row last changed. One sentence carries it: *a table that got old reads what changed; a table
somebody asked for is read whole.* Asking is what it is today: `rowvioli run erp public.orders`, `requested_at`, or
the clock at a load time. So

```toml
"public.orders" = { key = ["order_no"], changed_at = "updated_at", max_age = "5m", at = ["02:00"], timezone = "Europe/Berlin" }
```

reads the changes every five minutes and the whole table at night, which is when deletions arrive.

**The distance.** `target.sql` sends each statement in one round trip.

**The file.** `load.py` is cut where its steps are.

## Decisions

- **From when.** The mirror says it: its newest `changed_at` less one hour. Nothing new is stored for it, so it cannot
  disagree with the mirror. The hour is for a transaction of the source that stamped its rows before it committed, and
  for the hour a local time repeats in autumn. A row read again and not changed is no difference and writes nothing.
- **A moment in the future** (more than a day after the last read) does not count as the newest: one row dated 2099
  would end the reading of changes without a word. Such rows are read on every run.
- **A row whose `changed_at` is null** is read on every run, since nothing tells whether it changed.
- **When the whole table is read**: at a request or load time since the last whole read that was published began, at
  the first run, after `apply` changed the table's key, `changed_at`, an option or the source's type or options, and
  when the columns the source delivers are not the mirror's (a new column would be empty in every row not read). A
  whole read that fails is tried again as a whole read, since the fact it compares with is of a published one.
- **One new fact**, `_rowvioli.tables.whole_at`: when the last published whole read began. And in `runs` the column
  `read_from`, the moment a run read from, null for the whole table. Schema version 9.
- **The usual run time** of such a table is that of its reads of changes, or a nightly read of ten minutes would make
  a five-minute table due without a break afterwards.
- **What it needs**: a key (`apply` refuses it without one), a column of type `date`, `timestamp` or `timestamptz`, and
  a connector that can read changes. The contract gets one optional function beside `read`:
  `read_changes(connection, table, options, column, since)`. `postgres` and `odbc` have it. A table with `changed_at`
  on another connector fails its run and says so: a setting without effect looks like one that works (decision 47).
- **Checks.** A read of changes deletes nothing, so `max_delete_share` and the protection against zero rows have
  nothing to judge in it.

Rejected: a mode (`incremental = true`), since decision 3 has none and the flow stays one; a second setting for how
often the whole is read, since `at` says it; storing the newest value, since the mirror has it; overlap as a setting.

## Out of Scope

`file` and `rest` (`rest` is kept small on purpose, decision 38 and `.scratch/connectors/spec.md`); a change number
instead of a time (`rowversion`, a sequence); detecting deletions in a read of changes; pruning `_rowvioli.runs` by the
program (docs/operation.md gets the statement); as-of and signatures (parked).

## Who implements

Opus throughout: the session that wrote this runs on it, and the parts meet in the run. A fresh Opus agent reviews the
whole at the end.

## Testing Decisions

The existing seam: the program as a process, observed through the target, the source and its output. Round trips are
counted by a proxy in the test between program and target, since a time would be flaky.
