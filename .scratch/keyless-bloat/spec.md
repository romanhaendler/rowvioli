# Tables without a key: changed by their difference, not replaced

Status: resolved (in 0.7.0 on branch `keyless-bloat`, tickets 01 and 02 of this directory)

Written 2026-12-09. The owner accepted the recommendations of the proposal on that day; they are the decisions below. The evidence is `research.md` in this folder and experiment 18 in `docs/measurements.md`.

## Problem Statement

A table without a key is deleted and inserted as a whole on every run. The operator of a target pays for that in three ways.

The mirror is twice its data until vacuum has run, and it grows by its whole size per run while anything holds vacuum back: a long query, an open transaction, a standby. Five runs under a held snapshot took a mirror of 164 MB to 983 MB, and it stayed that large afterwards.

Every run writes the whole table to WAL, 3.9 GB for a mirror of 1.64 GB, whether anything changed or not. The WAL archive and every replica carry it.

The publishing transaction lasts as long as the delete and the insert, 16 s at 10⁷ rows, and a consumer's trigger or foreign key on the mirror sees every row go and come.

Users load large tables without a key often. That must not fill the target.

## Solution

One sentence carries it: **without a key, the whole row is the key, and a row may occur more than once.**

A table without a key then takes the path every table with a key takes: staged, compared before the transaction, changed by its difference. The comparison counts the copies of every row in the staging table and in the mirror; publishing takes away the surplus copies and adds the missing ones. Duplicates and NULLs need no rule of their own: copies are counted, and NULLs count as equal.

What the operator gets, measured at 10⁷ rows with 1 % changed: a fifth of the WAL, less than half the bytes written, a transaction of 2.6 s instead of 16.3 s, and a mirror that keeps its size. A run in which nothing changed writes nothing to the mirror. The price is CPU: the target spends about twice the CPU time on such a run, as much as it spends on a table of that size with a key.

A run that finds more than half of the mirror's rows gone publishes as today, since deleting most rows one by one costs more than deleting all. A table whose rows all change on every run therefore stays at up to twice its size and pays the comparison on top. No way of loading it keeps every reader's view and leaves no dead rows; the docs say so.

There is no new setting and no new object in the target.

## User Stories

1. As an operator who loads a large table without a key every few minutes, I want a run that finds nothing changed to write nothing to the mirror, so that the target does not grow.
2. As an operator, I want the WAL of a run to follow what changed, so that the archive and the replicas do not carry the whole table every few minutes.
3. As an operator, I want a long query or an open transaction on the target to cost me the changed rows and not the whole table per run, so that one forgotten session does not fill the disk.
4. As an operator, I want the publishing transaction of a table without a key to be as short as that of a table with a key, so that it holds vacuum and other sessions back no longer.
5. As an operator, I want no new setting to learn and none to forget, so that a table without a key behaves well as it is defined today.
6. As an operator of a table that changes entirely on every run, I want it to keep loading and to be told in the docs what it costs and what I may set on the mirror, so that I can decide whether to name a key or to tune vacuum.
7. As an operator, I want a table that shrinks by more than `max_delete_share` to stop as it stops today, and a table that merely changes much to keep loading, so that the upgrade stops no table that loads now.
8. As a reader of the mirror, I want every query to see the state before or after a run and never one between, with any snapshot, so that nothing changes for me.
9. As a reader of the mirror, I want never to wait for a run of a table without a key, so that nothing changes for me.
10. As a consumer with a row trigger on a mirror without a key, I want it to fire for the rows that changed and no others, so that my trigger's work follows the changes.
11. As a consumer with a foreign key onto a mirror without a key, I want a run to succeed while the rows I reference do not change, so that my constraint no longer stops or empties anything on every run.
12. As a consumer with an index, a view, a grant or a comment on a mirror without a key, I want them untouched, so that nothing changes for me.
13. As a person who loads a table with identical rows, I want the mirror to hold each row as often as the source does, so that counts and sums agree.
14. As a person who loads a table with NULLs in any or every column, I want those rows compared like any other, so that a NULL is neither lost nor doubled.
15. As a reader of the worker's lines, I want a run of a table without a key to say how many rows came and went, so that "0 inserted, 0 deleted" tells me nothing changed.
16. As a reader of `_rowvioli.runs` and a listener on `rowvioli_published`, I want the same counts there, so that I can tell a quiet table from a busy one.
17. As a person who runs `VACUUM FULL` or deletes rows on a mirror by hand while a run compares, I want that run to fail and publish nothing and the next run to succeed, so that no wrong row is ever deleted.
18. As an operator whose source gets a new column, I want the run that adds it to succeed as today, so that a change of columns needs no care for tables without a key.
19. As a person who gives a table a key later, or takes it away, I want that to work as today, so that the path of a changed key is unchanged.
20. As an operator on any supported Postgres, I want the same behaviour, so that an upgrade of the target changes nothing here.
21. As a person who reads the docs to choose between a key and none, I want to read that a table without a key costs a comparison of every column, so that I name a key where one exists.
22. As a person who reads the decisions, I want the old price ("deleted and re-inserted on every run") replaced by the new one with its evidence, so that the record matches the program.

## Implementation Decisions

- **The comparison.** For a table without a key, the diff step compares the staging table and the mirror as two bags of rows: grouped by every column, with the number of copies on each side. The diff keeps the groups whose numbers differ, each with how many copies to add or to take away and, for those to take away, where the mirror's copies lie. It runs before the publishing transaction, like the diff of a table with a key. A first run, with no mirror yet, is unchanged.
- **Where the copies lie** is collected in the same pass as the comparison. Collecting it in a second pass was measured and does not finish when identical rows change.
- **Publishing.** The transaction deletes exactly the copies the diff named, each found by its place in the mirror and checked against its values, and inserts the missing copies as often as the diff says. When it deletes fewer rows than the diff counted, the mirror was changed or rewritten in between: the run fails with a reason that says so, publishes nothing, and the next run compares again.
- **The delete reaches each row directly.** Left to the planner it reads the whole mirror (11.8 s against 2.5 s for 110,000 of 10⁷ rows). The implementation makes the direct access certain, by the shape of the statement or by settings local to the transaction, and a test holds it.
- **More than half goes: publish as today.** When the diff takes away more than half of the mirror's rows, the transaction deletes all rows and inserts the staging table, the two statements of today. The result is the same mirror. One constant in one place, like the numbers of the rename proof; no setting.
- **`max_delete_share` is unchanged for a table without a key:** it counts the shrinkage, the rows of the mirror minus the rows read. Its reason text stays.
- **The counts of a run are the difference:** copies added as inserted, copies taken away as deleted, none updated. A run that published as today reports as today. The worker's line, `_rowvioli.runs` and `rowvioli_published` carry them as they carry today's.
- **A change of columns** needs nothing new: a column that comes makes every row differ once, so that run publishes as today.
- **Unchanged:** no change log and no history view without a key; the path of a key that the definition changes, which replaces the mirror as a whole (decision 54); the lock a run takes for a change of columns; the mirror itself and everything a consumer put on it. The program sets no storage parameter on a mirror and runs no `VACUUM`.
- **Documents.** A new decision in `docs/decisions.md` that replaces the price of decision 4 and carries the one sentence, the half rule and the table that changes entirely. The pages on the target, on loading, on the definition (`key`, `max_delete_share`) and the open points say what a table without a key now costs: a comparison of every column, the size of a keyed table when little changes, up to twice its size when everything changes, with `autovacuum_vacuum_cost_delay = 0` on the mirror as the operator's choice there. The glossary's entry for the diff says what it holds without a key. The CHANGELOG names the change of the counts.

### Who implements

| Work | Model |
|---|---|
| The comparison, publishing, the half rule and the counts, with their tests | Sonnet. The statements are measured in experiment 12; the care goes into the direct access of the delete and into the failure when the mirror moved. |
| The documents | Sonnet. |
| Review at the end | Opus. |

## Testing Decisions

A good test here states what an operator, a reader or a consumer can see: the rows of the mirror, the counts a run reports, whether a run succeeded and with which reason, what a trigger saw. It does not look at the diff or at a statement the program sent.

One seam, the existing one: the program as a real process against a real source and a real target in Postgres, as every test of a run is written today. No new seam is needed. That a run wrote nothing shows in the mirror itself: its rows keep their place.

- Nothing changed: the run reports no row inserted or deleted, and every row of the mirror is where it was.
- Some rows changed: the mirror equals the source, the counts are the difference, and the rows that did not change are where they were.
- Copies: three become one, one becomes three, two stay two; a row of NULLs only, twice.
- More than half the rows changed: the mirror equals the source and the counts are today's.
- A reader that counts in a loop and one in `REPEATABLE READ` across runs see the old or the new state only. Prior art: the test of the reader in the tests of crashes, which already runs a table without a key.
- The mirror rewritten (`VACUUM FULL`) and a row deleted by hand between comparison and publishing: the run fails with its reason and the mirror is unchanged; the next run succeeds. Prior art: the tests that stop a run between its steps.
- A consumer's row trigger counts its calls: as many as rows changed. A foreign key onto the mirror: a run that leaves the referenced row alone succeeds.
- `max_delete_share`: a table that changes entirely loads; one that shrinks by more than the share stops with today's reason. Prior art: the existing test of a table without a key that shrinks.
- A column that comes; a key given and a key taken away: as today. Prior art: the tests of keys and of columns.
- The delete of a few rows from a large mirror does not read the whole mirror: one test at a size that shows it, held small enough for the suite (the benchmark stays in the experiment).

Nothing of this belongs in `bench/`. Experiment 12 stays the place for the sizes.

## Out of Scope

- A change log or a history for tables without a key.
- `TRUNCATE`, a swap by rename or by partitions: each shows an older snapshot an empty table.
- A way to skip the comparison for a table that changes entirely, by a rule or by a word in the definition. The owner accepts its cost until a user has such a table at a size that hurts.
- The program setting autovacuum parameters or running `VACUUM`.
- Showing a mirror's size or dead rows in `rowvioli status`.
- What the research found on the way: a publication that replicates deletes needs `REPLICA IDENTITY FULL` on a mirror without a key; a widening that rewrites the mirror shows an older snapshot an empty table; the repo names no supported Postgres versions. Each is a ticket of its own if wanted.

## Further Notes

- **Evidence.** At 10⁷ rows the comparison takes 27.8 s against 25.6 s for the diff of a table with a key on the same rows, and 45.0 s with `work_mem` 4 MB, the server's default, which the program does not change. It spills 2.9 GB of temp files per run, as the keyed diff does.
- **Not measured, and worth a look during the work:** identical rows at 10⁷ rows; the direct delete when it takes away close to half the rows; a whole run of the program, where the read from the source comes on top on both sides; whether "more than half" is the best place for the constant (the measured points are 10 % and 100 %).
- **What changes for a user who upgrades:** the counts of runs of tables without a key, and the time and CPU such a run takes in the target. Nothing in the definition.
- A table with a key is not touched by any of this.
