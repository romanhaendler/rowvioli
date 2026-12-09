# Shakedown 2026-12-09, before 0.7.0: tables without a key

Status: resolved (every finding is in 0.7.0, declined below with its reason, or left to the owner at the end)

One wave of five Sonnet agents against the wheel `0.7.0` built from `keyless-bloat`, each with its weight on what 0.7.0
changes, a table without a key changed by its difference (`.scratch/keyless-bloat/spec.md`): H2 hostile source data,
H4 operation, U1 upgrade from the released 0.6.0, P20 consumer, P24 test-quality auditor. Not run: H1, P1, P3, P4, P16,
P18, P22, P23, P27, which the change does not touch. Not covered by those that ran: `odbc`, Excel and Parquet, the network
to the source cut, a clock changed, a full disk, a kill aimed at the publishing transaction (the kills were at random
moments), Postgres other than 16 by a host (the suite runs 14, 16 and 17), a table above 300,000 rows. ✓ = confirmed in
the source or reproduced by the coordinating session.

| From | Finding | Where it went |
|---|---|---|
| H2 ✓ | A change Postgres counts as equal is not carried without a key: `1 month` to `30 days`, `0` to `-0`, `1.500` to `1.5`, `{"a":1.0}` to `{"a":1}`; the run reports no change. 0.6.0 wrote the new value, since it replaced the table; a table with a key has always behaved so | `docs/target.md`, `docs/open-points.md`, decision 59, `CHANGELOG.md`; comparing by the text form instead is the owner's (below) |
| H2 | A run that falls back to deleting all rows reports the whole table, also for a table of three rows | declined: the spec decides it ("a run that published as today reports as today") and the CHANGELOG says it |
| H2 | A column of a composite type fails with a reason that names neither table nor column (`Can't map Arrow type 'struct'`), with and without a key, in 0.6.0 too | not of this change; a lead for triage |
| H2 | `tstzrange` and `timetz` arrive as text in the source session's time zone, so a change of that setting makes every row differ once | not of this change; a lead for triage |
| P20 ✓ | `docs/target.md` and its decision said a row the source changes "is updated in place" under a consumer's foreign key, also with `ON DELETE CASCADE`. Without a key a changed row is deleted and inserted: the run is refused with a reason that names the wrong cause, or the referring rows go | docs reworded; the reason for a table without a key says what happened and names a key as the way out |
| P20 ✓ | A run that changed nothing still sent an empty `DELETE` and `INSERT`, so a consumer's statement trigger fired | fixed: neither is sent when the diff holds nothing for it |
| P20 | The way out of the unique-index reason does not help when the source really holds a row twice, which without a key is no mistake | `docs/target.md` |
| U1 | No document said the schema stays version 5, that the upgrade needs no `init`, or what a worker of 0.6.0 beside one of 0.7.0 does (it keeps replacing the table and writes the old counts) | `CHANGELOG.md` |
| H4 | A table whose rows all change on every run went from 41 MB to 96 MB over six runs in quick succession, beyond "up to twice its size": autovacuum had not run in between | docs reworded: twice with a vacuum between two runs, its whole size more per run without |
| P24 ✓ | Of 34 hand-made mutants of the new lines 11 survived `tests/test_keyless.py`: three equivalent (`HAVING` dropped, the insert's `WHERE` dropped, `!=` to `<`), the others weak tests: the value check of the delete, `ONLY` in the diff, the loop of `spare()`, both `RESET`, and two of the keyed path that only its own files could kill | tests added; see the commit of the fixes for which mutant now dies |

## What held up

- U1: the upgrade needs no `init` and no grant; the first 0.7.0 run on an unchanged table reports 0 and 0 and leaves ctid and
  xmin of every row as they were; change logs and history views of the keyed tables are byte for byte what they were; a
  0.6.0 and a 0.7.0 worker alternating and at once leave every mirror equal to its source; a downgrade works; a worker's
  role of least rights needs no right it did not need.
- H4: after SIGKILL, SIGTERM and a restart of the target at random moments (8 to 10 rounds per table) the mirror was the
  old or the new state, never between, and the next run repaired it; a run with nothing changed moves neither a ctid nor
  `n_tup_ins`/`n_tup_del`, also under a held snapshot; twenty runs with 300 rows changed took a mirror from 15.25 MB to
  15.54 MB; a hand `DELETE` or `UPDATE` on the mirror failed 2 to 4 of 12 runs with the new reason and the next quiet run
  repaired the mirror; exactly half (100,000 of 200,000) is changed by its difference and one row more deletes all.
- H2: about 48 tables, nearly all without a key, three runs each: rows of NULLs, 100 identical rows becoming 90, every
  hostile identifier and the helper names as columns, 300 columns, arrays, `json`, `xml`, `bytea`, enums, CSV and REST
  without a key; the counts of the worker's line and of `_rowvioli.runs` agree.
- P20: 4,898 reads in `READ COMMITTED` and 1,215 transactions in `REPEATABLE READ` against a table of constant sum under
  fifteen runs saw no half state; a row trigger fires for the changed rows only, delete before insert; index, policy,
  grant, comment and `REPLICA IDENTITY FULL` survive; every number the docs give is in `docs/measurements.md`.
- P24: the half rule and its boundary, the condition that decides the path, the counting of copies, both `SET LOCAL`
  and the failure when the mirror moved each die with their mutant.

## For the owner

- **Values Postgres counts as equal.** Whether a table without a key should compare by the text form of such types, so
  that `-0` and `30 days` are carried as 0.6.0 carried them. It costs a second form of every such column in the
  comparison and is not measured; a table with a key would then be the odd one.
- **The two leads of H2** (composite types, text in the session's time zone) are older than this change.

## Cleanup

No container with the label `rowvioli-shakedown`, no image and no volume beyond those there before; 82 GB free before and
after.
