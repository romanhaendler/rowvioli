# Tables without a key: dead tuples, and what to do instead of replacing

Status: needs-triage

Written 2026-12-09. Research only: no code was changed, nothing was measured. Sources are the PostgreSQL documentation of version 19 (released 2026-11-19, the current one) unless a page of an older version is named, the release notes of 14 to 19, the source tree at `REL_19_STABLE`, and committers' commit messages. The repo was read at commit 72db06d.

## 1. The question and the answer

**The question.** A table without a key is replaced as a whole on every run: `DELETE FROM ONLY <mirror>` and `INSERT ... SELECT ... FROM _stage` in the publishing transaction (`src/rowvioli/load.py`, `publish()`, the branch "replaced as a whole"). Every run leaves the whole table behind as dead tuples and writes it to WAL again. With 10⁷ rows every 5 minutes this must not blow up the database.

**The answer.** Do not replace the table. Compare it like a table with a key, with the whole row as the key, and count the copies. Staging and mirror are compared as bags of rows: group both by all columns and subtract the counts. The publishing transaction deletes the surplus copies from the mirror (by `ctid`, checked against the row's values) and inserts the missing ones. A run that changes nothing writes nothing to the mirror, as with a key. Dead tuples and WAL per run follow the number of changed rows, not the size of the table.

One sentence carries it: **without a key, the whole row is the key, and a row may occur more than once.** Decision 3 ("one flow") then holds for real: every table, with or without a key, is staged, compared and changed by its difference. The other candidates (TRUNCATE, a swap by rename, a swap of partitions) all break a promise the program already makes. Helping vacuum is a complement at best: it changes neither the WAL nor what an old snapshot or a replication slot holds back.

**What it costs.**
- A comparison per run that today's keyless path does not make: one grouping over staging and mirror together. At 10⁷ rows it is likely of the order of the keyed diff (40 s on one core, measurement 3), against the 40 s of deleting and inserting that it replaces (measurement 1). Not measured: experiment 12 below.
- About 30 lines in `diff()` and `publish()`, with tests and docs. No new setting, no new object in the target, the mirror keeps its OID.
- A table whose rows really all change on every run gains nothing and pays the comparison on top. It stays at about twice its size, as today.
- `max_delete_share` and the counts of a keyless run must be decided again (section 6, questions 2 and 3).

## 2. The facts the rest relies on

**F1. A delete leaves the row in the table until vacuum removes it.** "In normal PostgreSQL operation, tuples that are deleted or obsoleted by an update are not physically removed from their table; they remain present until a `VACUUM` is done." ([VACUUM](https://www.postgresql.org/docs/19/sql-vacuum.html))

**F2. Vacuum makes the space reusable; it gives it back to the operating system only at the end of the table.** "The standard form of `VACUUM` removes dead row versions in tables and indexes and marks the space available for future reuse. However, it will not return the space to the operating system, except in the special case where one or more pages at the end of a table become entirely free and an exclusive table lock can be easily obtained." ([Routine Vacuuming 24.1](https://www.postgresql.org/docs/19/routine-vacuuming.html)) Only `VACUUM FULL`, `CLUSTER` and `REPACK` shrink a table otherwise, under `ACCESS EXCLUSIVE`.

**F3. Inserts find reusable space through the free space map, which vacuum fills.** On-access pruning of a page (by any reader, when the page has less than 10 % free) also removes dead tuples of plain DELETEs, but it records the freed space in the free space map only when it makes the page all-visible; otherwise "We do not want to update the freespace map otherwise, to reserve freespace on this page for HOT updates." (`src/backend/access/heap/pruneheap.c`, `heap_page_prune_opt`; [README.HOT](https://github.com/postgres/postgres/blob/REL_19_STABLE/src/backend/access/heap/README.HOT)). A page emptied by a DELETE and pruned keeps dead line pointers until vacuum, so it is not all-visible. So before vacuum, an insert does not find the space a delete freed.

**F4. Why delete-all plus insert-all settles near twice the data.** Derived from F1 to F3, not stated by a source. A table of N pages. Run 2 deletes every row; its insert finds no free space and extends the table to 2N pages. Vacuum frees the first N. Run 3 deletes the rows in the second half and inserts into the free first half. Vacuum frees the second half. The table holds N pages of rows and N pages of free space. When no vacuum runs between two runs, each run adds N pages. Whether the trailing half is truncated away every second vacuum (F9), so that the file swings between N and 2N, needs a measurement (M1).

**F5. What stops vacuum from removing a dead row.** A row deleted by a transaction newer than the "xmin horizon" cannot be removed. For an ordinary table the horizon is the oldest of: every transaction and snapshot of a backend in the same database (backends of other databases count only for shared catalogs), the `xmin` of every replication slot, and the feedback of a standby with `hot_standby_feedback`, which "can't be tied to a specific database" and so counts in every database (`ComputeXidHorizons` and `ComputeXidHorizonsResult` in [`src/backend/storage/ipc/procarray.c`](https://github.com/postgres/postgres/blob/REL_19_STABLE/src/backend/storage/ipc/procarray.c)). In the docs:
- A long transaction or snapshot: `REPEATABLE READ` and `SERIALIZABLE` keep one snapshot for the whole transaction; a long query keeps its own.
- A physical slot holds rows back for its standby when it uses `hot_standby_feedback`, also while the standby is disconnected: "the primary does not remove rows which could cause a recovery conflict on physical replicas even when the standby is disconnected" ([Replication Slots 26.2.6](https://www.postgresql.org/docs/19/warm-standby.html)). `hot_standby_feedback` "can cause database bloat on the primary" ([Replication](https://www.postgresql.org/docs/19/runtime-config-replication.html)).
- A logical slot holds back rows "from the system catalogs" and WAL, not rows of user tables ([Logical Decoding 47.2.2](https://www.postgresql.org/docs/19/logicaldecoding-explanation.html)).
- A prepared transaction: "This will interfere with the ability of `VACUUM` to reclaim storage" ([PREPARE TRANSACTION](https://www.postgresql.org/docs/19/sql-prepare-transaction.html)).
- Since 16 `vacuum_defer_cleanup_age` is gone and since 17 `old_snapshot_threshold` is gone ([16](https://www.postgresql.org/docs/16/release-16.html), [17](https://www.postgresql.org/docs/17/release-17.html)): no server setting lets vacuum remove rows an old snapshot can still see.

**F6. When autovacuum starts.** "vacuum threshold = Minimum(vacuum max threshold, vacuum base threshold + vacuum scale factor * number of tuples)", defaults 50 tuples, 0.2, and since 18 a maximum of 100,000,000 ([Routine Vacuuming](https://www.postgresql.org/docs/19/routine-vacuuming.html), [Autovacuum settings](https://www.postgresql.org/docs/19/runtime-config-vacuum.html), [18 release notes](https://www.postgresql.org/docs/18/release-18.html)). Before 18 the formula had no maximum. A run that deletes all N rows passes N > 50 + 0.2 N on every version, so the threshold never keeps autovacuum away from a keyless mirror. The launcher looks at each database every `autovacuum_naptime` (1 min), with `autovacuum_max_workers` = 3. 19 orders tables by a score ([19 release notes](https://www.postgresql.org/docs/19/release-19.html)); that changes the order, not the work.

**F7. How fast autovacuum may go.** `autovacuum_vacuum_cost_delay` 2 ms, cost limit 200 (from `vacuum_cost_limit`), a page found in shared buffers costs 1, read 2 (10 before 14), dirtied 20 ([Autovacuum settings](https://www.postgresql.org/docs/19/runtime-config-vacuum.html), [14 release notes](https://www.postgresql.org/docs/14/release-14.html)). The limit is "balanced" among all running workers unless a table has its own cost settings ([Routine Vacuuming](https://www.postgresql.org/docs/19/routine-vacuuming.html)). Arithmetic, not a measurement: at most about 100,000 cost units per second for all workers together, so a pass that dirties every page of 1 GB (131,072 pages × 20) takes at least about 26 s. A keyless mirror after a full replace has every page to clean, a manual `VACUUM` runs without delay (`vacuum_cost_delay` 0).

**F8. WAL.** With `full_page_writes` on (default), the first change of a page after a checkpoint writes the whole page to WAL; `checkpoint_timeout` is 5 min by default ([WAL settings](https://www.postgresql.org/docs/19/runtime-config-wal.html)). A run every 5 minutes therefore meets a checkpoint between most runs. A full replace logs every inserted row, a record per deleted row, a full image of each page it deletes from, and later vacuum's records and images again. With `REPLICA IDENTITY FULL` every delete also logs the whole old row ([ALTER TABLE](https://www.postgresql.org/docs/19/sql-altertable.html)). Roughly 1.5 to 3 times the table per run; the exact figure needs M1. TEMP tables write no WAL (`RelationNeedsWAL` is false for a temporary relation), so the staging table and the diff cost none.

**F9. Vacuum's truncation of the end of a table takes `ACCESS EXCLUSIVE`.** It tries the lock without waiting every 50 ms for up to 5 s, gives up then, and stops truncating once another backend waits for the lock, checked every 20 ms (`VACUUM_TRUNCATE_LOCK_*`, `lazy_truncate_heap`, `count_nondeletable_pages` in [`vacuumlazy.c`](https://github.com/postgres/postgres/blob/REL_19_STABLE/src/backend/access/heap/vacuumlazy.c)). It truncates only when at least 1,000 pages or 1/16 of the table are free at the end. `vacuum_truncate` turns it off per table (a storage parameter on every supported version) or for the server (since 18) ([VACUUM](https://www.postgresql.org/docs/19/sql-vacuum.html), [18 release notes](https://www.postgresql.org/docs/18/release-18.html)). On a standby the lock is replayed: "Access Exclusive locks taken on the primary server ... conflict with table accesses in standby queries", which are cancelled after `max_standby_streaming_delay`, 30 s by default ([Hot Standby](https://www.postgresql.org/docs/19/hot-standby.html), [Replication](https://www.postgresql.org/docs/19/runtime-config-replication.html)).

**F10. Vacuum on the primary cancels queries on a standby.** "Application of a vacuum cleanup record from WAL conflicts with standby transactions whose snapshots can still 'see' any of the rows to be removed." The way out, `hot_standby_feedback`, holds back vacuum on the primary (F5) ([Hot Standby](https://www.postgresql.org/docs/19/hot-standby.html)). A full replace every 5 minutes makes every vacuum of the mirror remove rows a standby query of more than a few minutes may still see.

**F11. Commands that are not MVCC-safe.** "Some commands, currently only `TRUNCATE`, the table-rewriting forms of `ALTER TABLE` and `REPACK` with the `CONCURRENTLY` option, are not MVCC-safe. This means that after the truncation or rewrite commits, the table will appear empty to concurrent transactions, if they are using a snapshot taken before the command committed. This will only be an issue for a transaction that did not access the table in question before the command started." And: "Internal access to the system catalogs is not done using the isolation level of the current transaction. This means that newly created database objects such as tables are visible to concurrent Repeatable Read and Serializable transactions, even though the rows they contain are not." ([Caveats 13.6](https://www.postgresql.org/docs/19/mvcc-caveats.html)) The second sentence is what makes a swap of tables unsafe too (candidates 2 and 3).

**F12. A foreign key onto a table refuses or cascades a delete of a referenced row.** With the default `NO ACTION` "this operation will usually result in an error" unless the constraint is deferred; `CASCADE` deletes the referencing rows ([Constraints 5.5.5](https://www.postgresql.org/docs/19/ddl-constraints.html)). A foreign key needs a unique index on the referenced columns, which a consumer may put on a keyless mirror.

**F13. A table in a publication that publishes deletes needs a replica identity.** "Tables with a replica identity defined as `NOTHING`, `DEFAULT` without a primary key, or `USING INDEX` with a dropped index, cannot support `UPDATE` or `DELETE` operations when included in a publication replicating these actions. Attempting such operations will result in an error on the publisher." With `FULL`, "the search on the subscriber side can be very inefficient" without a suitable index ([Publication 29.1](https://www.postgresql.org/docs/19/logical-replication-publication.html)). `TRUNCATE` is replicated by default.

**F14. Versions.** The repo names no supported range. Tests default to `postgres:16-alpine` (`tests/conftest.py`, which names 14 and 17 as other images), CI runs 16, decision 54 speaks of "Postgres 14 to 17". 14 reached its end of life on 2026-11-12; 15 to 19 are supported ([versioning](https://www.postgresql.org/support/versioning/)). Nothing below needs a feature newer than 14, except where said.

**What changed from 14 to 19 for this question.** 14: `vacuum_cost_page_miss` 10 to 2, index vacuuming skipped when few dead index entries, `DETACH PARTITION CONCURRENTLY`. 15: `hash_mem_multiplier` 2.0 (hash aggregation gets twice `work_mem`), LZ4 and Zstandard for full-page images in WAL. 16: `vacuum_defer_cleanup_age` removed, `vacuum_buffer_usage_limit`, cost settings honoured per block. 17: vacuum's dead-tuple store no longer capped at 1 GB, more compact WAL of pruning, faster vacuum of tables without indexes, `old_snapshot_threshold` removed, the `MAINTAIN` privilege. 18: `autovacuum_vacuum_max_threshold`, `vacuum_truncate` as a server setting, `autovacuum_worker_slots`, eager freezing, `VACUUM` processes inheritance children unless `ONLY`, `initdb` enables data checksums by default. 19: `REPACK` and `REPACK (CONCURRENTLY)`, autovacuum scoring, parallel index vacuuming by autovacuum, scans that set pages all-visible. (Release notes of [14](https://www.postgresql.org/docs/14/release-14.html), [15](https://www.postgresql.org/docs/15/release-15.html), [16](https://www.postgresql.org/docs/16/release-16.html), [17](https://www.postgresql.org/docs/17/release-17.html), [18](https://www.postgresql.org/docs/18/release-18.html), [19](https://www.postgresql.org/docs/19/release-19.html).) None of them removes dead tuples that a snapshot can still see, and none makes a full replace cheaper.

**One fact under all candidates.** A reader with an old snapshot, a `REPEATABLE READ` transaction or a long query, must keep seeing the old rows. Either they stay in the table (dead tuples, held as long as the reader lives: F5), or they leave with the old file and the reader sees an empty table (F11), or the run waits for the reader (`ACCESS EXCLUSIVE`). No mechanism avoids all three. The only lever left is to touch fewer rows.

## 3. The candidates

### Today: delete all, insert all

- **Dead tuples:** N per run. About 2N on disk when vacuum gets through between runs, N more per run when it does not (F4). After a hold-back of an hour at 5-minute runs, 13 copies; vacuum then frees them, but the file shrinks only at its end (F2).
- **WAL:** the whole table, 1.5 to 3 times over with vacuum (F8). Indexes a consumer put on the mirror get N new entries and N dead ones per run.
- **Readers:** never wait (`ROW EXCLUSIVE`), every snapshot sees the old or the new state ([Explicit Locking 13.3](https://www.postgresql.org/docs/19/explicit-locking.html)). The publishing transaction itself lasts the whole delete and insert, 40 s at 10⁷ (measurement 1), and holds the horizon back meanwhile (decision 5's reason).
- **Consumer objects:** kept, the OID stays. But a consumer's row triggers fire N deletes and N inserts per run, and a consumer's foreign key onto the mirror (over a unique index of their own) refuses every run, or with `ON DELETE CASCADE` empties the consumer's table every run (F12). Nothing in the docs says so.
- **Replication:** physical: the WAL above, and vacuum cleanup on the whole table every few minutes cancels long standby queries (F10). Logical: in a publication that publishes deletes (also `FOR ALL TABLES` and `FOR TABLES IN SCHEMA`), every run fails unless the mirror has `REPLICA IDENTITY FULL` (F13); with it, every run sends N deletes that the subscriber searches row by row.

### Candidate 1: `TRUNCATE` and `INSERT` in one transaction

**What it does.** `TRUNCATE` gives the table a new, empty file under the same OID; the old one goes at commit. No dead tuples, no vacuum, the space returns at once ([TRUNCATE](https://www.postgresql.org/docs/19/sql-truncate.html), [Routine Vacuuming](https://www.postgresql.org/docs/19/routine-vacuuming.html), which recommends it for a table "whose entire contents are deleted on a periodic basis" and adds "The disadvantage is that strict MVCC semantics are violated").

**What it breaks.**
- **Readers wait for the whole insert.** `TRUNCATE` takes `ACCESS EXCLUSIVE`, held until commit, and the insert of 10⁷ rows comes after it in the same transaction: every reader of the mirror waits the length of the insert, 10 to 40 s at 10⁷ rows by measurement 1. Nothing can stage into the new file before the truncation. The lock must also be had first: a reader with a long query makes the run wait or, with today's `NOWAIT` and ten seconds of tries (`lock()`), fail. Today no reader can make a keyless run fail.
- **An old snapshot sees an empty table** (F11). A `REPEATABLE READ` transaction that has not yet read the mirror when the run commits reads it empty. This is the reason decision 3 rejected it, and it holds on every version.
- **A foreign key onto the mirror stops it.** "`TRUNCATE` cannot be used on a table that has foreign-key references from other tables, unless all such tables are also truncated in the same command"; `CASCADE` would truncate the consumer's table.
- **Triggers change.** A consumer's `ON DELETE` triggers no longer fire; `ON TRUNCATE` triggers do.
- **Standbys.** The `ACCESS EXCLUSIVE` lock is replayed and cancels standby queries on the mirror after 30 s (F9).
- **Logical replication** sends a `TRUNCATE` and N inserts, which is cheaper than today's N deletes and needs no replica identity (F13).
- **WAL.** Only under `wal_level = minimal` does the insert into the new file skip WAL ("It logs no row information for permanent relations in transactions that create or rewrite them", `TRUNCATE` named among the commands, [WAL settings](https://www.postgresql.org/docs/19/runtime-config-wal.html)). Minimal level forbids standbys and archiving ("the server will not even start in this mode if `max_wal_senders` is non-zero"), so a target worth protecting has `replica` or higher, and the insert is fully logged.
- **OID** stays; the file (relfilenode) is new every run, and so are the files of the consumer's indexes.

**Code.** Small: one statement changes, plus `lock()` for the keyless path.

**Verdict.** No. It breaks two promises at once: readers never wait long, and no reader sees an empty mirror.

### Candidate 2: build a new table beside the mirror and swap

**What it does.** Fill `mirror_new` outside the publishing transaction, then in a short transaction `ALTER TABLE mirror RENAME TO mirror_old; ALTER TABLE mirror_new RENAME TO mirror; DROP TABLE mirror_old`.

**What it breaks.**
- **An old snapshot sees an empty table.** A `REPEATABLE READ` transaction whose snapshot is older than the commit of the fill finds the new table by its name (the catalog is read with a fresh snapshot) but none of its rows (F11, second paragraph). Filling in the publishing transaction makes this hold for every older snapshot.
- **Locks.** Both renames and the drop take `ACCESS EXCLUSIVE` ([ALTER TABLE](https://www.postgresql.org/docs/19/sql-altertable.html): "An `ACCESS EXCLUSIVE` lock is acquired unless explicitly noted"). Short once had, but a long reader blocks the swap: with `NOWAIT` the run fails, without it every reader queues behind the run.
- **Everything a consumer put on the mirror is tied to its OID, not its name.** Views (their query tree is stored in `pg_rewrite` with the table's OID) keep reading `mirror_old`, and `DROP TABLE mirror_old` then fails, or drops the consumer's views with `CASCADE` ([Dependency Tracking 5.15](https://www.postgresql.org/docs/19/ddl-depend.html)). The same for foreign keys onto the mirror, a consumer's child tables (decision 55), materialized views, functions with SQL-standard bodies. Grants, owner, comments, storage options, replica identity, row-level security and policies, triggers, rules, statistics targets, extended statistics, explicit membership in a publication and the counters in `pg_stat_user_tables` all stay with the old OID. Indexes and constraints must be built again on 10⁷ rows every run. That a view follows the OID is read from the catalog's design (`ev_action` is a stored query tree, [pg_rewrite](https://www.postgresql.org/docs/19/catalog-pg-rewrite.html)), not stated in prose; M7 confirms it in one minute.
- **What the program knows how to carry.** For the history view it reads and gives back grants, owner, comments, column comments and defaults, options, triggers and rules (`GRANTS`, `KEPT`, `ON_COLUMNS`, `OPTIONS` in `load.py`). That is the program's own view, which nothing depends on but consumers' views, and a view on the history view already stops a change of its columns (`docs/target.md`). For the mirror it would have to recreate consumers' views, owned by others and stacked on each other, and drop and re-create consumers' foreign keys. Decision 54 says "nothing a person owns is dropped in silence".
- **The OID changes on every run.** Statements prepared on the mirror are planned again (harmless); monitoring by `relid` loses its history every run; the program's columns table is by name and does not care.
- **Replication.** Physical: the full fill is logged as today, the dropped file is gone at once, no vacuum. Logical: the new table is in a publication only through `FOR ALL TABLES` or `FOR TABLES IN SCHEMA`; the subscriber gets N inserts into a table it never had and no deletes of the old one.

**Code.** Large: the whole carry-over of decision 54's history view, extended to indexes, constraints, policies, publications and consumers' views.

**Verdict.** No. Decision 3 rejected it for the lock and the views; the MVCC hole is a third reason.

### Candidate 3: keep the OID and swap the file underneath

**Same OID, new heap.** Postgres has no command that gives an existing table a heap filled elsewhere. Every command that gives a table a new file under its OID fills that file from the table itself or leaves it empty: `TRUNCATE`, `VACUUM FULL`, `CLUSTER`, `REPACK`, the rewriting forms of `ALTER TABLE`, `SET TABLESPACE`, `SET ACCESS METHOD`. Swapping files between two tables (as the extension pg_repack does) is a write into `pg_class`: catalog hacking, out.

**The mirror as a partitioned table of one partition.** Each run fills a new table, then `DETACH PARTITION` the old one and `ATTACH PARTITION` the new one in one transaction.
- The mirror's OID changes once, at the conversion: "It is not possible to turn a regular table into a partitioned table or vice versa" ([Partitioning 5.13](https://www.postgresql.org/docs/19/ddl-partitioning.html)). Every consumer object is lost once, as in candidate 2.
- A partitioned table holds no rows: "The partitioned table itself is a 'virtual' table having no storage of its own", `TRUNCATE ONLY` on it is an error, and `SELECT ... FROM ONLY` reads nothing. Every statement of the program reads the mirror with `ONLY` (decision 55), and so may a consumer.
- A consumer's child table is impossible: "a partition cannot have any parents other than the partitioned table it is a partition of, nor can a table inherit from both a partitioned table and a regular table". Decision 55 promises that such a child keeps its rows.
- Storage parameters cannot be set on the partitioned table ([CREATE TABLE](https://www.postgresql.org/docs/19/sql-createtable.html)); a unique constraint must include the partition key; the partition key must name a column of the mirror (a `DEFAULT` partition would take every row).
- Locks: `ATTACH` takes `SHARE UPDATE EXCLUSIVE` on the parent and `ACCESS EXCLUSIVE` on the new table, and scans it unless a `CHECK` constraint proves it; `DETACH` without `CONCURRENTLY` takes `ACCESS EXCLUSIVE` on the parent; `CONCURRENTLY` "cannot be run in a transaction block and is not allowed if the partitioned table contains a default partition" ([ALTER TABLE](https://www.postgresql.org/docs/19/sql-altertable.html)), so detach and attach cannot be one atomic step with it.
- An old snapshot sees no rows of the new partition and no longer reaches the old one: empty (F11).
- Every consumer index on the parent must be built on each new partition: a full index build per run.

**Inheritance instead of partitions.** `ALTER TABLE child INHERIT` and `NO INHERIT` take `ACCESS EXCLUSIVE` (no other level is noted). The rows sit in the child, so `ONLY mirror` reads nothing again, and the old snapshot sees an empty table.

**Verdict.** No. There is no supported way to keep the OID and swap the data, and the partition route breaks `ONLY`, decision 55 and the MVCC promise.

### Candidate 4: no replace at all; the difference of two bags

**What it does.** The diff step (step 5, before the transaction) groups staging and mirror together by every column and subtracts the counts. Only the groups whose counts differ go into `_diff`. NULLs fall into one group: "Null values are considered equal in this comparison" ([DISTINCT 7.3.3](https://www.postgresql.org/docs/19/queries-select-lists.html)), and `GROUP BY` groups them the same way (the docs state it for `DISTINCT`; M2 checks it for `GROUP BY`). A sketch, with the names the code uses:

```sql
-- step 5, before the transaction: what differs, as copies to add (_n > 0) or to take away (_n < 0)
CREATE TEMP TABLE _diff AS
SELECT c1, ..., cn, sum(side) AS _n, array_agg(_ctid) FILTER (WHERE side < 0) AS _ctids
  FROM (SELECT c1, ..., cn, 1 AS side, NULL::tid AS _ctid FROM _stage
        UNION ALL
        SELECT c1, ..., cn, -1, ctid FROM ONLY mirror) b
 GROUP BY c1, ..., cn
HAVING sum(side) <> 0;

-- step 6, the publishing transaction
DELETE FROM ONLY mirror m
 USING (SELECT c1, ..., cn, unnest(_ctids[1:-_n]) AS _ctid FROM _diff WHERE _n < 0) d
 WHERE m.ctid = d._ctid AND ROW(m.c1, ..., m.cn) IS NOT DISTINCT FROM ROW(d.c1, ..., d.cn);
-- fewer rows deleted than sum(-_n): the mirror moved or changed since step 5; nothing is published
INSERT INTO mirror (c1, ..., cn) SELECT c1, ..., cn FROM _diff, generate_series(1, _n) WHERE _n > 0;
```

**Deleting n of m identical rows.** Which copy goes does not matter: in a bag the copies are the same row. The `ctid` names one copy. It is "the physical location of the row version within its table" and changes "if it is updated, or moved by a table-rewriting operation such as `VACUUM FULL`, `CLUSTER`, or `REPACK`" ([System Columns 5.6](https://www.postgresql.org/docs/19/ddl-system-columns.html)). Plain vacuum never moves a live row, and the program never updates a row of a keyless mirror. Between step 5 and step 6 the run holds no table lock (decision 5), so a person's `VACUUM FULL` or `REPACK` in between moves the rows. The delete checks each copy's values beside its `ctid`, and counts: a moved row is not deleted, the count falls short, and the run fails without publishing; the next run compares again. A row a person deleted meanwhile is caught the same way. Wrong rows are never deleted.

**Dead tuples and WAL.** One dead tuple per copy taken away. A run that changes nothing writes nothing to the mirror; the TEMP tables write no WAL (F8). A table where 1 % of the rows change per run produces 1 % of today's dead tuples and WAL, and the table stays near its data size; autovacuum's threshold (F6) is then reached about every 20 runs, as for a keyed table.

**Readers.** As with a key today: no table lock, `ROW EXCLUSIVE` only (the keyless path does not call `lock()` unless columns change), a short publishing transaction, and a reader with any snapshot sees the old or the new state. The rows a long reader holds back are only the changed ones.

**Consumer objects.** Untouched, the OID stays. A consumer's row triggers fire for the changed rows only. A foreign key onto the mirror holds where the referenced row did not change, as with a key; where it did change, the run stops with the message decision 55 already gives. A consumer's unique index sees the deletes before the inserts.

**Replication.** Physical: WAL and vacuum cleanup in proportion to the changes. Logical: unchanged requirement, a publication that publishes deletes still needs `REPLICA IDENTITY FULL` (F13), but it sends k deletes instead of N.

**The comparison's cost.** The keyed diff is a hash join of staging and mirror over the key, with a row comparison of the matches (40 s on one core at 10⁷ rows, measurement 3; it holds the mirror's rows in its hash table, measurement 2). The bag diff is one hash aggregation of 2N rows into about N groups, keyed by every column, so it holds about the same rows in memory and compares every column, as the keyed diff does for matched rows. It replaces a publishing transaction of 40 s (measurement 1) with one proportional to the changes. Both run in a TEMP table, so neither runs in parallel (decision 6). An expectation, not a measurement: M2.

Two shapes of the query need a measurement before one is chosen (M3, M4): `array_agg(ctid)` keeps a small array for every group while the aggregation runs, which may spill; the alternative takes `min(ctid)` for the usual case of one copy and fetches the rare others in a second pass. Joining `_diff` back to the mirror by values instead of `ctid` is not an option: `IS NOT DISTINCT FROM` cannot drive a hash join, and plain `=` never matches a NULL. (A whole-row comparison of composite values does treat NULLs as equal, [9.26.6](https://www.postgresql.org/docs/19/functions-comparisons.html), and named row types are hashable since 14, commit `01e658fa74`, narrowed for anonymous records by `a3d2b1bbe9`; the `ctid` route needs none of this.)

**Limits.**
- **Types without equality.** `GROUP BY` needs a default B-tree or hash operator class for every column. `json`, `xml` and `point` have none. A mirror never holds them: its columns are what the driver makes of Arrow types, and `json` is already staged as `jsonb` for the keyed diff, which needs equality too (`JSONB` in `load.py`). Equality is the type's own: `1.0` and `1.00`, `'1 day'` and `'24 hours'` are equal, as in today's keyed comparison.
- **Wide rows.** Every column is part of the grouping key. On the 900-column table of measurement 2 the row comparison took 5.7 s per 100,000 rows; the grouping should be of the same order and spill to disk sooner. M5.
- **A table that changes entirely every run** writes as much as today, plus the comparison. It stays near twice its size when vacuum keeps up, as today. Nothing MVCC-safe does better for such a table (the fact at the end of section 2).
- **A new column** is NULL in the mirror and filled in staging, so every row differs once, in the run that adds it; the same holds today for a keyed table (every row a `U`).
- **The first run** has no mirror and takes the same path as with a key (`_diff` is all inserts).

**What follows for free.** `_diff` holds `I` and `D` rows, so a change log of a keyless table could be written from it. A history view needs a key to tie versions together; nothing more follows. Out of scope.

**Code.** `diff()` gets a second statement for a table without a key, `publish()` replaces the two statements of its "replaced as a whole" branch with the delete by `ctid`, its count check and the insert. The path of a key changed by the definition (decision 54) stays a replace, since it is rare. About 30 lines, and tests: the reader test in `tests/test_crashes.py` ("with and without a key"), duplicates (three copies become one, one becomes three, NULLs in every column), a row moved by `VACUUM FULL` between diff and publish, a foreign key and a row trigger on a keyless mirror. Docs: decision 3's price, `docs/target.md` "Without a key", `docs/loading.md`, `docs/open-points.md`, `docs/definition.md` (`key`, `max_delete_share`).

**Verdict.** Yes. One mechanism, no setting, keeps every promise, and a keyless table behaves like a keyed one.

### Candidate 5: help vacuum

**Storage parameters set by the run.** `ALTER TABLE mirror SET (autovacuum_vacuum_cost_delay = 0)` lets autovacuum clean the mirror without throttling and outside the balancing (F7); `vacuum_truncate = false` stops the truncation's `ACCESS EXCLUSIVE` and its replay on standbys (F9) and fixes the file at about 2N. Both take `SHARE UPDATE EXCLUSIVE`, which readers do not mind, and need the owner ([ALTER TABLE](https://www.postgresql.org/docs/19/sql-altertable.html)). They overwrite what a person may have set on the mirror, which the program today leaves alone. The scale factor is irrelevant: a full replace always passes the threshold (F6).

**A `VACUUM` issued by the run after its commit.** It cannot run in a transaction block, needs `MAINTAIN` (17 and later) or the owner (16 and before), and processes a consumer's child tables too since 18 unless `ONLY` ([VACUUM](https://www.postgresql.org/docs/19/sql-vacuum.html), [18 release notes](https://www.postgresql.org/docs/18/release-18.html)). Right after the commit is its worst moment: every query that began before the commit still holds a snapshot that sees the deleted rows, so vacuum finds them recently dead and leaves them (F5). It would cost the run a full pass over 2N pages each time, and lengthen it against `max_seconds`.

**What neither changes.** The WAL of the full replace (F8). The rows an old snapshot, a slot with `hot_standby_feedback` or a prepared transaction holds back (F5): against those, a vacuum of any speed removes nothing, and a keyless mirror grows by its size every run until they let go. The standby cancellations of F10.

**REPACK in 19.** `REPACK` without `CONCURRENTLY` is `VACUUM FULL` under a new name and holds `ACCESS EXCLUSIVE` throughout. `REPACK (CONCURRENTLY)` cannot be used when "The table lacks a primary key and index-based replica identity", which a keyless mirror lacks, needs a free slot of `max_repack_replication_slots`, and "is not MVCC-safe" ([REPACK](https://www.postgresql.org/docs/19/sql-repack.html), [Caveats](https://www.postgresql.org/docs/19/mvcc-caveats.html)). It changes nothing here.

**Code.** Small (a statement after the commit, or two options at creation), but it is a second rule beside the flow, and it touches a person's settings.

**Verdict.** Not as the mechanism. As a note in the docs for the one case candidate 4 leaves, a table that changes entirely on every run: the operator may set the two storage parameters himself.

### Candidate 6: what else the sources suggest

- **Postgres's own answer is a diff.** `REFRESH MATERIALIZED VIEW CONCURRENTLY` replaces a materialized view's contents "without locking out concurrent selects" by computing the difference and applying it, and "may be faster in cases where a small number of rows are affected"; it needs a unique index ([REFRESH MATERIALIZED VIEW](https://www.postgresql.org/docs/19/sql-refreshmaterializedview.html)). The non-concurrent form is the swap of candidate 1. Core made the same choice as candidate 4, for the same reasons.
- **A key the person knows.** Many keyless source tables have a natural key that nobody declared. `key` exists in the definition; the docs could say that a keyless mirror pays per changed row only after candidate 4, and was paying per row before. Nothing to build.
- **A stored hash per row** (decision 2, kept in reserve) would make the grouping of a wide table cheaper. Only if M5 shows a wide keyless table too slow.
- **`EXCEPT ALL`** is the bag difference in one keyword ("max(m-n,0) times", [SELECT](https://www.postgresql.org/docs/19/sql-select.html)) but gives values, not `ctid`s, and needs two passes for both directions; decision 2 measured `EXCEPT` 40 times slower on a wide table. Not better than the grouping.
- **`wal_level = minimal`, an unlogged mirror, `TRUNCATE` with `CASCADE`**: each gives up crash safety, replication or a consumer's data. No.

## 4. Comparison

Per run on a mirror of N rows of which k change. "Old snapshot" is a `REPEATABLE READ` transaction or long query that began before the run's commit.

| | Dead tuples | WAL | Readers wait | Old snapshot sees | Consumer objects | OID | Physical replication | Logical replication | Code |
|---|---|---|---|---|---|---|---|---|---|
| Today | N; table ~2N, +N per run without vacuum | ~1.5 to 3 × table | never | old state | kept; FK onto mirror fails or cascades every run, triggers fire N times | same | full WAL; vacuum cancels long standby queries | needs `REPLICA IDENTITY FULL`; N deletes | |
| 1 `TRUNCATE` + insert | 0 | table (unless `minimal`) | whole insert, 10 to 40 s at 10⁷; a long reader fails the run | **empty** | kept but FK onto mirror refuses, `ON DELETE` triggers silent | same, new file | lock replay cancels standby queries | `TRUNCATE` + N inserts | small |
| 2 swap by rename | 0 (old file dropped) | table | short `ACCESS EXCLUSIVE`; a long reader fails the run | **empty** | **all lost or broken**: views, FKs, grants, indexes, children | **new every run** | lock replay | new table, no deletes | large |
| 3 partition swap | 0 | table | short `ACCESS EXCLUSIVE` on parent | **empty** | lost once; `ONLY` reads nothing; children impossible | new once | lock replay | depends on `publish_via_partition_root` (not examined) | large |
| 4 bag diff | k | ~ k rows | never | old state | kept; FK and triggers see k changes | same | WAL ~ k | needs `REPLICA IDENTITY FULL`; k deletes | ~30 lines |
| 5 help vacuum (on today) | N, removed sooner when nothing holds the horizon | today's plus vacuum's | never (truncation briefly) | old state | storage options overwritten | same | as today | as today | small, second rule |

## 5. What must be measured before a decision

All in one new script, `experiments/12_keyless.sql` (and `12_keyless.sh` for the parts that need a second session), in the set-up of `docs/measurements.md` (`postgres:16-alpine`, 2 CPUs, 4 GB, `work_mem` 256 MB), the 16-column table of experiment 1, and results into a new section of `docs/measurements.md`. 10⁷ rows is the owner's case; 10⁶ is enough for M5 to M8. Not the repo's `bench/`.

- **M1, today's price, so the gain has a baseline.** 20 runs of delete all and insert all at 10⁶ and 10⁷ rows, one run per minute and one per 5 minutes, autovacuum on with defaults. After each run: `pg_relation_size`, `n_dead_tup` and `last_autovacuum` from `pg_stat_user_tables`, WAL bytes (`pg_current_wal_lsn()` before and after the run, and before the next run so vacuum's share shows), with and without a `CHECKPOINT` between runs. Answers F4 (2N, or a swing between N and 2N by truncation), F8's factor, and whether autovacuum keeps up at 10⁷ every 5 minutes. Then once more with a second session holding a `REPEATABLE READ` transaction open for 30 minutes: size per run while held, and after release.
- **M2, the bag diff's cost.** The `CREATE TEMP TABLE _diff AS ... GROUP BY` of section 3 at 10⁶ and 10⁷ rows, with 0 %, 1 % and 100 % of rows changed, 0 % and 10 % duplicate rows, NULLs in some columns; `work_mem` 4 MB and 256 MB; time, plan (`HashAggregate` or `GroupAggregate`, batches), temp bytes (`log_temp_files = 0`). Beside it, the keyed diff of experiment 3 on the same data and today's 40 s. Check that NULLs group together and that the result equals `_stage EXCEPT ALL mirror` and `mirror EXCEPT ALL _stage` row for row.
- **M3, the `ctid`s.** `array_agg(ctid) FILTER (...)` against `min(ctid)` plus a second pass for groups with more than one copy to take away: memory, spill and time at 10⁷ rows, 1 % changed.
- **M4, the delete.** `EXPLAIN ANALYZE` of the delete by `ctid` with its value check at 1 % and 100 % changed: does Postgres use a TID scan per row, a hash join, or a sort? Time inside the publishing transaction.
- **M5, wide rows.** The 900-column table of experiment 2, 100,000 rows: the grouping against the row comparison's 5.7 s.
- **M6, readers.** A reader that counts the mirror in a loop and one in `REPEATABLE READ` across several runs, as in `tests/test_crashes.py`: never an in-between count, never a wait over 50 ms.
- **M7, the swap's dependencies (one minute, to close candidate 2 on evidence).** Create a view on a table, rename the table, create another under the old name: the view still reads the renamed table, and `DROP` of it refuses.
- **M8, the versions.** M2 and M4 once on 15 and 19, so the plan holds over the supported range.

**Who implements.** The experiment: Sonnet; the SQL is given here, the care goes into fair conditions and into reporting what the plans did. The change after the owner's decision: Sonnet, once M2 to M4 have fixed the shape of the query; Opus reviews.

## 6. Open questions for the owner

1. **The idea.** "Without a key, the whole row is the key, and a row may occur more than once": is that the one idea, with decision 3's price ("tables without a key are deleted and re-inserted on every run") struck?
2. **`max_delete_share` without a key.** Today a keyless table counts its shrinkage (`check_delete_share`, "Without a key: if the table would shrink by more"). With a bag diff the real share of deleted rows is known. Counting it, as with a key, would stop a keyless table that changes most of its rows every run, which loads today. Keeping the shrinkage keeps today's behaviour. The research leans to keeping it, but it is the owner's rule.
3. **The counts.** A keyless run reports `+N -M` today (every row inserted, every old one deleted). After the change it reports the difference, in the worker's line, `_rowvioli.runs` and the `rowvioli_published` notification. That is a change a consumer of the notification may notice.
4. **A change log for keyless tables.** `_diff` would allow `I` and `D` rows, not a history view. Out of scope here; worth a line in `docs/open-points.md`?
5. **Tables that change entirely every run.** Accept that they stay near twice their size and say so in the docs with the two storage parameters of candidate 5 as the operator's choice, or have the run set them? The research leans to the docs: no second rule.
6. **Found on the way, not about keyless tables.** A widening that rewrites the mirror (`integer` to `bigint`, decision 54) is a rewriting `ALTER TABLE`, which is not MVCC-safe (F11): a `REPEATABLE READ` reader that had not yet read the mirror sees it empty after that run. `docs/target.md` speaks of readers locked out during a widening but not of this. Worth a sentence in the docs?
7. **The supported versions.** The repo states none. 14 is out of support since 2026-11-12. Name 15 to 19 in the README? Nothing in this design needs more than 14.

## Measured on 2026-12-09

`docs/measurements.md`, section 18, has the numbers (`experiments/12_keyless.sh`, 10⁶ rows, Postgres 16; 10⁷ rows were not run, Docker's disk was too small). Against what this file expected:

- **The gain is in what is written, not in time.** Expected: a comparison "of the order of the keyed diff" that replaces a long transaction. Measured: the bag diff takes 1.8 to 2.1 times the keyed diff, and a run takes 1.9 s instead of 1.1 s at 1 % changed. The transaction shrinks from 1.1 s to 0.1 s.
- **A table that changes entirely is worse off than expected.** "Gains nothing and pays the comparison on top" understated it: 6.5 s against 1.1 s, since deleting by `ctid` and inserting from the diff are each slower than today's statements. A run that finds most rows changed could publish as today (delete all, insert the staging table) at 2.7 s + 1.1 s; whether that second path is worth its rule is question 8 below.
- **WAL is not proportional to the changed rows.** 1 % changed wrote 21 % of a full replace, because the changed rows were spread over half the pages and a checkpoint stood before the run. Nothing changed wrote 4 kB.
- **F4 is settled:** with autovacuum between the runs the file swings between N and 2N. Under a held snapshot it grows by N per run (6 N after five runs) and keeps that size after the snapshot is gone.
- **M3 is settled against the second pass:** `min(ctid)` plus a second pass does not finish when duplicates change (cancelled after 120 s at 10,000 groups). `array_agg` works in every case and costs 0.6 s more in the diff and 0.4 s more in the delete at 10⁶ rows. A cheaper way to number the copies (a window over the mirror's side) was not tried.
- **M4:** the delete by `ctid` took 0.08 s for 11,000 rows and 1.99 s for 10⁶; with the array shape Postgres chose a nested loop and took 0.49 s for 11,000.
- **M5:** 900 columns cost 9.2 s per 100,000 rows, against 5.7 s for the row comparison.
- **M7 and M8:** the view follows the renamed table; 15 and 19 behave as 16, 19 is faster.
- **10⁷ rows, measured later the same day** (section 18, "At 10⁷ rows"): the bag diff takes 27.8 s against the keyed diff's 25.6 s; at 1 % changed the server spends twice the CPU, writes 41 % of the bytes and 21 % of the WAL; the delete must be a TID scan (2.5 s) since the planner otherwise hashes the whole mirror (11.8 s); a table that changes entirely takes 113 s against 16 s.
- **Not measured:** whether autovacuum keeps up with a full replace of 10⁷ rows every 5 minutes, a reader beside the runs (M6), the steady size of the bag series, rows changed side by side.

Question 8 for the owner: one path, or a second one for a run in which most rows changed?

## Could not be settled by reading

- Whether a delete-all table settles at 2N or swings between N and 2N through vacuum's truncation (F4, M1).
- How much WAL a full replace writes per run with and without a checkpoint between runs (F8, M1).
- Whether autovacuum keeps up with 10⁷ rows every 5 minutes on default settings (F7 gives a lower bound only, M1).
- The cost of the grouping against the keyed diff, and the best shape for collecting `ctid`s (M2 to M5).
- How a partitioned mirror behaves with `publish_via_partition_root` and with a foreign key onto it during `DETACH`: not examined further, since candidate 3 fails before that.
- That a view follows the OID of a renamed table is deduced from the catalog, not quoted from prose (M7).
- `GROUP BY` grouping NULLs together is stated in the docs for `DISTINCT` only (M2).
