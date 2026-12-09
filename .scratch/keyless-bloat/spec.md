# Tables without a key: changed by their difference, not replaced

Status: needs-triage

A proposal for the owner, written 2026-12-09 after `research.md` (this folder) and experiment 18 (`docs/measurements.md`). Nothing is decided and nothing is built.

## Problem Statement

A table without a key is deleted and inserted as a whole on every run. The mirror is then twice its data until vacuum has run, and it grows by its whole size per run while anything holds vacuum back: a long query, an open transaction, a standby. Five runs under a held snapshot took a mirror of 164 MB to 983 MB, and it stayed there (experiment 18). Every run also writes the whole table to WAL, 404 MB for those 164 MB, whether anything changed or not. Users load large keyless tables often. That must not fill the target.

## Solution

One sentence carries it: **without a key, the whole row is the key, and a row may occur more than once.**

A keyless table then takes the path every keyed table takes: staged, compared before the transaction, changed by its difference. The comparison groups staging and mirror by every column and counts the copies; the transaction takes away the surplus copies and adds the missing ones. Duplicates and NULLs need no rule of their own: copies are counted, and NULLs group together.

What a user gets, at 10⁶ rows (experiment 18):

| | Today | After |
|---|---|---|
| Nothing changed | 404 MB of WAL, table doubled | 4 kB of WAL, table untouched |
| 1 % changed | the same | 84 MB of WAL, table 1 % larger |
| Snapshot held for five runs | 983 MB | 181 MB |
| Publishing transaction, 1 % changed | 1.1 s | 0.1 s |
| The target's part of a run, 1 % changed | 1.1 s | 1.9 s |

**The price.** The target's part of a run takes 1.7 times as long, since every column is compared (1.9 times at 10⁷ rows: 30 s against 16 s, and twice the CPU time). A keyless table then costs what a keyed table of its size costs already. Beside the read from the source that is small: a whole run of 10⁶ narrow rows takes 4 to 5 s (measurement 15), so about a fifth more. An estimate from two measurements, not a measurement.

**What it cannot do.** A table whose rows all change on every run has nothing in common with its last state. No way of loading it keeps every reader's view and leaves no dead rows (`research.md`, "One fact under all candidates"). Such a table stays at up to twice its size, as today, and the docs say so.

## User Stories

1. As an operator who loads a large keyless table every few minutes, I want a run that finds nothing changed to write nothing, so that the target does not grow and the WAL archive does not fill.
2. As an operator, I want a long query on the mirror to cost me the changed rows and not the whole table per run.
3. As a consumer with a trigger or a foreign key on a keyless mirror, I want only the changed rows to be touched, as on a keyed mirror.
4. As a reader of the worker's lines and of `_rowvioli.runs`, I want the counts of a keyless run to say what changed, not "everything inserted, everything deleted".
5. As an operator of a keyless table that changes entirely every run, I want the docs to say what it costs and what I may set.

## Implementation Decisions

Each is a recommendation; the owner decides.

1. **The comparison.** For a table without a key, `diff()` groups staging and mirror together by every column and keeps the groups whose counts differ, with the mirror's `ctid`s as an array (`array_agg`). The variant with `min(ctid)` and a second pass is out: it did not finish when duplicates changed.
2. **The publishing.** Deletes by `ctid` with a check of the row's values, inserts the missing copies. When fewer rows are deleted than the comparison counted, a person changed or rewrote the mirror in between: the run fails, publishes nothing, and the next run compares again. No wrong row is ever deleted. The delete must reach each row by a TID scan: left to the planner it hashes the whole mirror (11.8 s against 2.5 s for 110,000 of 10⁷ rows), so the transaction turns `enable_hashjoin` and `enable_mergejoin` off for itself, or the statement takes a shape that leaves the planner no other way; ticket 2 picks one and shows the plan in a test.
3. **When most rows go, publish as today.** When the comparison finds more than half of the mirror's rows to take away, the transaction deletes all and inserts the staging table, the statements it has today. Deleting 10⁶ rows one by one took 2.0 s against 0.4 s for all at once, and the result is the same mirror. This is no setting and no second flow: one constant in one place, like the numbers of the rename proof. At 10⁷ rows a table that changes entirely takes 113 s without it against today's 16 s, with 7 times the CPU and twice the WAL; with it 59 s, 4 times the CPU, twice the bytes written and today's WAL (computed from the measured parts). So it is needed, and even with it such a table loads worse than today: it pays a comparison that finds nothing to keep. Whether that is acceptable is the open question below.
4. **`max_delete_share` stays as it is for a keyless table:** the shrinkage counts. Counting deleted rows would stop every keyless table that changes much, which loads today.
5. **The counts are the difference.** A run that changed 1 % reports 1 % inserted and deleted. A run that published as today (decision 3) reports as today. This shows in the worker's line, in `_rowvioli.runs` and in `rowvioli_published`; it goes into the CHANGELOG.
6. **Unchanged:** no change log and no history view without a key; the path of a key changed by the definition (decision 54); the mirror, its OID and everything a consumer put on it.
7. **Docs.** A new decision that replaces the price of decision 4 ("deleted and re-inserted on every run"); `docs/target.md` "Without a key"; `docs/loading.md`; `docs/open-points.md`; `docs/definition.md` (`key`: a keyless table costs a comparison of every column, so name a key where one exists). For the table that changes entirely: it stays at up to twice its size, and `autovacuum_vacuum_cost_delay = 0` on the mirror is the operator's choice. The program sets nothing on a mirror.

## Tickets

| # | Work | Model | Needs |
|---|---|---|---|
| 1 | Experiment 18 at 10⁷ rows: 1 % changed with today's replace beside it, 0 % and 100 %; `work_mem` 4 MB (the server's default, which the program does not change) and 256 MB; the array shape. | Sonnet: the script exists (`experiments/12_keyless.sh`, `BIG=1`), the driver's default shape changes to `array`. | Docker's disk with 15 GB free; it had 4.7 GB on 2026-12-09. The owner enlarges it or frees space. |
| 2 | Decisions 1 to 6 in `diff()` and `publish()` with tests. | Sonnet: the SQL is measured. Opus reviews. | Ticket 1 without a stop. |
| 3 | The docs of decision 7 and the CHANGELOG. | Sonnet. | Ticket 2. |

**Ticket 1 is done and the gate is passed** (2026-12-09, `docs/measurements.md` section 18, "At 10⁷ rows"). The comparison takes 27.8 s at 10⁷ rows against 25.6 s for the keyed diff on the same rows, and 45.0 s with `work_mem` 4 MB. How the load on the server changes at 1 % changed: twice the CPU time (26 s against 13 s), 41 % of the bytes written, 21 % of the WAL, 2.9 GB of temp files per run as for a keyed table, a transaction of 2.6 s instead of 16.3 s, and no vacuum of the whole table.

**Open question for the owner: the table that changes entirely.** With decision 3 it costs 59 s instead of 16 s at 10⁷ rows and 4 times the CPU. Three ways: accept it and say so in the docs (one flow, no rule); let a run skip the comparison when the table's last run replaced it as a whole, and compare again every so often (a rule, and state to keep); or a word in the definition that says "replace this table" (an option). The proposal is the first until a user has such a table at that size.

What the gate was: The owner's case is 10⁷ rows, and only 10⁶ were measured. It stops the plan when the comparison at 10⁷ rows takes more than 3 times the keyed diff of measurement 3 (26 to 40 s), or does not finish with `work_mem` 4 MB. Then the comparison needs another shape first (a stored hash per row, decision 2's reserve).

## Testing Decisions

In `tests/`, small tables, no benchmark:

- Nothing changed: the mirror's rows keep their `ctid`s and the run reports 0 and 0.
- Copies: three become one, one becomes three, a row of NULLs only, twice.
- A reader in `REPEATABLE READ` and one counting in a loop across runs never see an in-between state (the existing test of `tests/test_crashes.py`, "with and without a key").
- `VACUUM FULL` of the mirror between comparison and publishing: the run fails and publishes nothing; the next run succeeds.
- A consumer's row trigger fires for the changed rows only; a foreign key onto a keyless mirror holds while its row does not change.
- More than half the rows changed: the mirror equals the staging table, and the counts are today's.
- `max_delete_share`: a keyless table that changes entirely still loads; one that shrinks by more than the share still stops.

## Out of Scope

- A change log or history for tables without a key.
- `TRUNCATE`, a swap by rename or by partitions: each shows an older snapshot an empty table (`research.md`).
- The program setting autovacuum parameters or running `VACUUM`.
- Showing a mirror's dead rows or size in `rowvioli status`.
- The side findings of `research.md`: a foreign key onto a keyless mirror and a publication without `REPLICA IDENTITY FULL` fail every run today; a widening that rewrites the mirror is not MVCC-safe; the repo names no supported Postgres versions. Each is a ticket of its own if wanted.
