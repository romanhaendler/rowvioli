# Inside the target

What rowvioli keeps in the target: the bookkeeping, the mirrors, their change logs and history; how a run compares and publishes there, how Postgres counts what is running, and what happens when something fails.

## Target schema

Per target table:

```
raw_erp.customers          mirror: columns of the source, primary key = key
raw_erp.customers__log     change log, unless log = false
  _run, _op, _loaded_at    run, I, U or D, and the moment the run published
  ... all columns
raw_erp.customers__history view over the change log: every version of a row
  _valid_from, _valid_to   from and until (not included); empty while current
  ... all columns
```

A change log has a comment on its column `_op`: the keys it was written under, as JSON, for example `[{"key": ["id"]}]`. The history view is built from it ([History](#history)).

Staging table and diff are TEMP tables on the control connection. They have no fixed name in the target and disappear with the connection.

The schema may be one that other things read already. Beside every mirror with a key stand `<name>__log` and `<name>__history` in the same schema, and `log = false` leaves them out. A table that is there under the name of a mirror is taken over when it is an ordinary table that no other table inherits from, and its columns, their types and its primary key are those of the source: its rows change only where a change log keeps them: the change log begins with the table as the run found it, before the run's own rows, and without one the first run stops before it deletes or overwrites a row, until `max_delete_share = 1.0` on the table lets one run through ([Moving onto existing tables](operation.md#the-target)). Otherwise the run fails and names the difference.

**A consumer that may read only the mirrors cannot tell a mirror that stopped from a quiet source.** After a failed run the mirror keeps its last good state and looks exactly like one whose source has not changed; only `_rowvioli.status` shows the difference. The consumer needs two grants for that, and nothing else in the schema opens with them:

```sql
GRANT USAGE ON SCHEMA _rowvioli TO consumer;
GRANT SELECT ON _rowvioli.status TO consumer;
```

`SELECT target_table, status, age, reason FROM _rowvioli.status` then shows `failed` with the reason (for example `customers.csv: no such file in data`), or `ok` with the age of the last load.

**A view of the consumer's own over a mirror keeps its columns.** `CREATE VIEW mine AS SELECT * FROM raw_erp.customers` is expanded when it is created, since Postgres fixes the columns of a view then. When the source gains a column, the mirror gets it with the next run and `mine` does not: replace the view (`CREATE OR REPLACE VIEW`, which may add columns at the end) or drop it and create it again. A statement prepared on a mirror, such as `SELECT *`, fails after its columns change, by a new one, one that goes or a widened type (`cached plan must not change result type`), and it fails on every call until it is prepared again; a pool that keeps its prepared statements has to drop them. A reader that lists a mirror's columns (from `information_schema.columns`, say) and then selects them by name gets `column ... does not exist` when a run took one away in between, and reads the list again.

**A consumer's view or foreign key stops a change and is named.** A run changes the columns of a mirror by itself ([Columns](loading.md#columns)): a column the source drops leaves it, a type is widened, a key changes. Where an object of a consumer depends on what would change, Postgres refuses, the run fails with a reason that says which column would have changed and names the object, and nothing is published. The consumer changes or drops the object, and the next run goes on. So whoever wants to be asked before a column changes builds a view on it. Two things follow:

- A view on a mirror stops what happens to a column it reads: a widening and the column's going. It does not stop a type that is kept while every value fits, nor a change of key, unless it depends on the primary key (one that groups by the key and reads other columns); a foreign key to the mirror stops a change of key.
- A view on a **history view** stops changes to any column of that history view, because a run drops the history view and creates it again whenever it carries out more than the adding of columns: a column that goes, a type widened, a column renamed or retired, a change of key. A new column replaces it in place and does not stop. The grants on the history view stay: the run reads them before it drops the view and gives them again after it has created it, in the same transaction, each with its grant option, and a grant on a renamed column under the column's new name. A grant that a grantee passed on with its grant option comes back from that grantee, so that `REVOKE ... CASCADE` from it still takes it: the run gives it as that role (`SET ROLE`), since Postgres 14 to 17 refuse `GRANTED BY` any other role than the current one. That needs a worker's role that is a superuser or a member of the grantee that may `SET ROLE` to it, and a grantee that still has `USAGE` on the view's schema and the grant option (a column's grant it passed on outlives the table's grant option it was given under, which Postgres revokes alone); otherwise the worker's role gives the grant itself, and the cascade from the grantee no longer takes it. What else a person put on the history view comes back too, in the same transaction: its comment, the comments and defaults of its columns (a renamed or retired column's under its new name), its options (`security_barrier`, `security_invoker`; a view replaced for a new column keeps them as well), its triggers (`INSTEAD OF`) and its rules with their comments, and its owner. A rule or trigger that names a column the run renames, retires or drops cannot come back right, since it is created again from its text and would name another column or none: the run stops and names it, `the history view raw_erp.customers__history is created again for a change of columns, but rule keep on it names column city of raw_erp.customers__history, which this run renames or drops, so it cannot be carried over: change or drop that, and the next run goes on`; drop it, and create it again for the new columns after the run. The owner is given back by the worker's role, which must be a member of it; the owner needs `CREATE` on the schema to own the view, and `UPDATE` (or `DELETE` or `TRUNCATE`) on the change log, since a lock of a view takes its owner's rights on what it reads. Otherwise every change of columns stops with `the history view "raw_erp"."customers__history" is owned by other, which the run cannot keep as its owner when it creates the view again for a change of columns: the worker's role must be a member of other, and other needs CREATE on schema raw_erp and UPDATE on the change log "raw_erp"."customers__log"; or give it back, ALTER VIEW "raw_erp"."customers__history" OWNER TO "worker"`.

A column that is renamed in the source and proven so by the data ([Columns](loading.md#columns)) is renamed in mirror and change log, and a view on it keeps working under its own column name.

**The mirror's rows are the program's.** Row level security on the mirror or its change log that is active for the worker's role (`FORCE ROW LEVEL SECURITY` for an owner; any policy for a role that is not the owner) stops every run before it reads the source, naming the table and the ways out: `ALTER TABLE … NO FORCE ROW LEVEL SECURITY` where the worker's role owns it, or `ALTER ROLE … BYPASSRLS` by a superuser, which alone is offered where another role owns it (never `DISABLE ROW LEVEL SECURITY`, which would switch the policies off for every role, nor a change of owner, which would take the owner's rights): a run that does not see every row writes again what it does not see. A policy that lets every row through stops it as well, since the program cannot tell it from one that hides rows. A mirror that is a partition of a consumer's table loads, but a run that would change its columns, or its key where the key is the parent's too, stops, naming the parent, whose columns a partition has: `ALTER TABLE <parent> DETACH PARTITION <mirror>`, and the next run goes on. A run writes the source's values into the mirror and compares the next source with what the mirror holds. A consumer's trigger on the mirror that changes a value the run writes, `BEFORE INSERT OR UPDATE` (`NEW.name := upper(NEW.name)`), makes the mirror differ from the source and from the change log: every run finds the row changed and writes it again (`~1` in every run's counts, the mirror never equal to the source in that column), with a row in the change log each time that holds the source's value while the mirror holds the trigger's, and after a change of key the history view shows two open versions of the row. One `BEFORE INSERT` alone changes a new row until the next run, which finds it changed and updates it to the source's value (an update fires no insert trigger), with a row in the change log that holds the value the log had already. Nothing stops it, since nothing cheap tells such a trigger from a source that changes; so too a `BEFORE UPDATE` trigger that returns `OLD`, which gives the row its old values back: every run updates it again. A `BEFORE` trigger that returns `NULL` does stop the run, since it leaves a row the run deleted still there, or one it inserted or updated not there as the run wrote it: Postgres skips the row without a word, but a run counts the rows each of its statements deletes, updates and inserts in the mirror against the rows it compared, and on a shortfall publishes nothing and says `the trigger keep on the mirror raw_erp.customers kept 1 of 1 rows from being deleted, so the mirror would differ from the source; nothing was published: drop it or disable it, and the next run goes on: ALTER TABLE "raw_erp"."customers" DISABLE TRIGGER "keep"`. Every run stops so until the trigger is gone or disabled (`ALTER TABLE ... DISABLE TRIGGER`). A rule that does something instead of an `INSERT`, `UPDATE` or `DELETE` on the mirror, or of an `INSERT` into its change log (`DO INSTEAD`, also on a condition), whose count Postgres reports in place of the table's, stops every run before it reads the source, naming the rule and the statement that drops it; a rule disabled or enabled for replicas only, which does not fire, and a rule `DO ALSO`, the consumer's own, stop nothing. The change log is counted the same way: a `BEFORE INSERT` trigger on it that returns `NULL` stops the run, `the trigger keep on the change log raw_erp.customers__log kept 3 of 3 rows from being inserted, so the change log would lose them`, and nothing is published; one on its `DELETE`, which `log_keep` runs, only keeps old rows and stops nothing. A value of one's own belongs in a view over the mirror or in a table of one's own, filled by a trigger on the mirror that writes there and leaves `NEW` as it is.

**A consumer's foreign key onto a mirror holds.** A row the source changes is updated in place, so a table with a foreign key to the mirror keeps its rows, also one with `ON DELETE CASCADE` or `SET NULL`; a trigger on the mirror sees an `UPDATE`. That holds with a key. Without one a row of which any column changed is deleted and inserted, so a foreign key onto such a mirror refuses the run or, with `ON DELETE CASCADE`, deletes the referring rows (a row trigger fires for the changed rows, the delete before the insert); rows that do not change are left alone (new in 0.7.0), and naming a key keeps the referring rows. A row the source deletes is deleted, and a foreign key that refers to it refuses that: the run stops with Postgres's message and the way out, `update or delete on table "customers" violates foreign key constraint "orders_customer_no_fkey" on table "orders": the source deleted a row that table "orders" refers to, or changed the value it refers to; delete the rows there that refer to it, or give the constraint ON DELETE CASCADE or ON DELETE SET NULL (ON UPDATE CASCADE for a changed value)`; a foreign key onto a column of the mirror that is not its key refuses a changed value the same way. A change of a key value is a delete and an insert, and a change of key replaces the mirror (a foreign key stops it, above).

**A consumer's statement trigger fires for a change alone.** A run sends a statement to the mirror or the change log only when it has rows for it, with a key and without: a `DELETE` for rows the source deleted, an `UPDATE` for rows it changed, an `INSERT` for rows it added, so a trigger `FOR EACH STATEMENT` on the mirror or the change log does not fire in a run that finds the table unchanged (new in 0.10.0 for a table with a key, which sent all three on every run). Three exceptions: in a run in which a column went from the source, the mirror gets an `UPDATE` and an `INSERT` that may change no row; with `log_keep`, the daily `DELETE` of the change log's old rows is sent whether it finds any or not; and a mirror replaced as a whole, after a widening or under another key, gets a `DELETE` and an `INSERT` of all its rows, changed or not. Such a run still publishes: `loaded_at`, its row in `runs` and the notification `rowvioli_published` with its counts of zero.

**A consumer's unique index on a mirror is checked row by row.** Postgres checks a unique index, and a unique constraint that is not `DEFERRABLE`, for each row an update writes, so values that two rows swap within one run (the source moves an e-mail address from one customer to another, or along a chain) collide in the run's update, although the mirror would hold each value once at its end. The run stops and names the index with the way out, `duplicate key value violates unique constraint "customers_email_key": Postgres checks a unique index on the mirror row by row, so it refuses a value that moves from one row to another within a run, as well as one the source holds twice; drop it, or put in its place a constraint that Postgres checks at the end of the statement: ALTER TABLE <the mirror> ADD UNIQUE (<its columns>) DEFERRABLE`; a constraint `UNIQUE ... DEFERRABLE` (initially immediate is enough) lets such a run through and still refuses a value the source holds twice. On a mirror without a key a row the source holds twice is no mistake, so a unique index there stops the run for as long as the source holds it. The reason never shows the value. The same holds for an exclusion constraint (`EXCLUDE ... WITH =`): the reason names it and the way out, `ALTER TABLE <the mirror> ADD EXCLUDE ... DEFERRABLE`.

Bookkeeping in the schema `_rowvioli`:

```
sources   id, name, type, parallel, options, connection (ciphertext), key_id, enabled
tables    id, source, source_table, target_schema, target_table, key, changed_at, max_age, at, timezone, log, max_delete_share,
          max_seconds, options, enabled, loaded_at, read_at, whole_at, usual_run, attempted_at, attempts, requested_at, reason
runs      run, table, worker, started_at, finished_at, status,
          read_from, rows_read, inserted, updated, deleted, reason, definition, program_version, driver_version
status    view over tables: age, late, due_at, status and warning, computed on every query
freshness view over tables and runs: the share of the last 30 days each table was within max_age, see "Freshness"
meta      schema_version, max_running, runs_keep, definition (hash of the definition last applied)
columns   the columns of every mirror and change log: see "The columns table"
columns__log, columns__history   its change log and history view
```

`schema_version` is 9. `rowvioli init` brings a target of version 3 to 8 to 9, and every command of this program but `init` and `status` refuses another version; what each step changes, and how to upgrade while workers run, is in [operation](operation.md#deploying-while-loads-are-running).

- `sources` and the first line of `tables` are the definition. Only `apply` writes them. A table row carries the settings a table may override, with the source's filled in.
- The second line of `tables` is what the workers experienced, plus `requested_at`.
- `runs` is a log: one row per run. Nothing reads it to decide anything. It takes about 250 bytes a run, so 100 tables every 15 minutes write some 70 MB a month, and a run is deleted once it is older than `runs_keep`, 90 days by default ([Old runs](operation.md#the-target)). `read_from` is the time from which a table with `changed_at` read what changed, empty where the run read the whole table.
- `status` is what people look at. It shows a table as `new`, `loading`, `ok` or `failed`, with the `reason` of a failure in a column of its own. A reason is one line: the driver's own message without its wrapper (`IO:`, `NOT_FOUND:`), traceback or the paths of a traceback, and an error the connector raised while its rows were read as the connector raised it, not as the driver wraps it. The values of the connection are removed after the line is cut, so that a password such as `query` cannot keep the wrapper in it; a value with a line break is removed before. When the driver gave none, it says so and names the step. A table whose run died shows as `failed` with the reason `worker lost`: the view finds that nobody holds the table lock any more and no reason was written. The run that next claims the table sets the dead run's row in `runs` to `failed`, reason `worker lost`, with a `finished_at`. The `age` counts from `read_at`, the moment the run that published began; `loaded_at` stays the moment of publishing. The column `late` is the age above `max_age`, empty when the promise is kept, and is filled whatever the status. The column `warning` apart from `reason` says why a table is or will be late: `runs usually take 2m 28s, so the mirror gets 5m 6s old before the next run can publish: more than max_age 5m` when twice the usual run time and ten seconds no longer fit into `max_age`, shown whether the table is late at this moment or not; when it is late, due, not loading and not failed, `due for 24m, waiting for a free slot of its source: parallel = 1` if as many tables of its source are loading as `parallel` allows, else `due for 24m and no worker took it: none is running (start rowvioli work), every slot is busy, or a worker's output says why`. A query that does not select `warning` does not compute it. A reader that may read only the status view sees both.
- Progress is computed there too, for example `loading, 485,000 of about 1,000,000 rows`: while a table is loading, `rows_written` shows its rows so far and `rows_last_run` the rows read by its last successful run of the same kind (of the whole table, or of what changed). The holder of the table lock is in `pg_locks`, its rows so far are in Postgres' own `pg_stat_progress_copy`. A worker writes nothing for it. `rows_written` is empty for a role that is neither the workers' role nor a member of `pg_read_all_stats`.

### Freshness

`_rowvioli.freshness` measures the promise. It has one row per enabled table, with the names of `status` and `max_age`, and:

- `since`: where the measure starts, 30 days ago, or the table's first publish if that is later, so that a new table does not start at zero;
- `kept`: the share of the time since then in which the mirror was within its `max_age`, in percent;
- `worst_age`: the oldest the mirror was in that time, counted from the read.

A publish is a run in `runs` that ended `ok`, at its `finished_at`. From one `max_age` after the read of a publish began (the run's `started_at`) until the next publish the mirror is late; that is the `late` of the status view. A table never published has none of the three. Nothing is stored: the view reads `runs` on every query, through its index by table and run, with the `max_age` of today ([what it leaves out](operation.md#the-target)).

A table that keeps its promise reads 100.0 %: it is late only from one `max_age` after the read of a publish began until the next publish, which a table loaded early by its usual run time never is while a worker is free and twice its usual run time and ten seconds fit into `max_age`. Anything below is a finding. Like `status`, it is a plain view with its owner's rights: `USAGE` on `_rowvioli` and `SELECT` on the view are all a reader needs.

## History

Today's state is read from the mirror. What changed when is in the change log, and every row of it says when: `_loaded_at` is the moment its run published, the same `now()` that goes into `loaded_at`. A run that finds nothing writes no log row, so the newest `_loaded_at` of a log is the last change, not the last load; the last load is the `age` in `rowvioli status`. Next to the log stands the view `<target table>__history`, which reads nothing but the log and gives every version of a row with the time it was valid.

**A change log that exists is complete.** Replaying it from its last change of key (its first row, where the key never changed) gives the mirror, always, also after columns went or came, or a person dropped one from the mirror. A log that is created begins with every row of the mirror as `I` (for a table on its first run that is the diff; for a mirror that was there before, for example after `log = false` was taken away, it replaces the diff, while the run still reports its diff counts; for a table rowvioli has not published, taken over, the log begins with the table as found, at the moment of the claim, and the run's diff follows at its publish). A run that would leave the log behind its mirror fails instead ([Checks before publishing](loading.md#checks-before-publishing)). So the history is either complete from its first moment, or from `log_keep` ago (below), or there is none. The replay takes, for each key value, its latest row and leaves it out where that is a `D`; within one run a key value has one row, except at a change of key, where a `D` of the old key and an `I` of the new one can meet on one key value at the same `_loaded_at` (`(id)` to `(n, id)`), and the `D` comes first. From the last change of key, whose moment is the `from` of the last entry in the comment on `_op` (none where the key never changed: then from the first row):

```sql
SELECT * FROM (
  SELECT DISTINCT ON (customer_no) * FROM ONLY raw_erp.customers__log
   WHERE _loaded_at > :from OR (_loaded_at = :from AND _op = 'I')
   ORDER BY customer_no, _loaded_at DESC, _op = 'D') r
 WHERE _op <> 'D';
```

**A change log may forget.** With `log_keep = "365d"` on a source or a table ([Defining a source](definition.md)) a run removes from the change log, at most once a day and in its publishing transaction, every row whose version ended more than `log_keep` ago and every `D` row older than that, within each stretch of one key (decision 57). A pruned change log still answers the table at every moment within `log_keep` exactly as before, every version that is current or ended within it however old its beginning ("since when is this value so"), and the mirror by the replay above. It no longer answers a moment before `log_keep`: versions that ended before it are gone, so the table at such a moment lacks rows. What was pruned does not come back, also when `log_keep` is made longer. The disk stops growing, but Postgres gives the space back only by `VACUUM FULL` of the change log, which locks it; otherwise the space is used again. A pruning reads the whole change log within the run's `max_seconds`; the first one of a long change log can outlast it, and then every run fails with `ended after max_seconds = ... while pruning the change log ...` until `max_seconds` is raised once. The worker's role needs `DELETE` on the change log, which it has where it created it. `_rowvioli.runs` and `_rowvioli.columns__log` are not pruned. Without `log_keep` nothing is removed.

Example: customer 7 moves and customer 9 is deleted between two runs. The time is the time of the run, which is the time consumers first saw the change. It is never a time of the source. Two changes of a row between two runs are one version, the last. A row that is deleted and inserted again between two runs is one `U`, or no change when it comes back as it was.

```
mirror  raw_erp.customers
 customer_no |  city
-------------+---------
           7 | Cologne

change log  raw_erp.customers__log
 _run | _op |          _loaded_at           | customer_no |  city
------+-----+-------------------------------+-------------+---------
    1 | I   | 2026-11-13 07:58:57.722619+00 |           7 | Bonn
    1 | I   | 2026-11-13 07:58:57.722619+00 |           9 | Essen
    3 | U   | 2026-11-13 07:59:06.861926+00 |           7 | Cologne
    3 | D   | 2026-11-13 07:59:06.861926+00 |           9 | Essen

history  raw_erp.customers__history
          _valid_from          |           _valid_to           | customer_no |  city
-------------------------------+-------------------------------+-------------+---------
 2026-11-13 07:58:57.722619+00 | 2026-11-13 07:59:06.861926+00 |           7 | Bonn
 2026-11-13 07:59:06.861926+00 |                               |           7 | Cologne
 2026-11-13 07:58:57.722619+00 | 2026-11-13 07:59:06.861926+00 |           9 | Essen
```

A version is valid from `_valid_from` up to but not including `_valid_to`. The current version has an empty `_valid_to`, and a deleted row ends its last version and appears no further. The table as it was at a moment is one condition on the view. Write the moment with its offset: the columns are `timestamptz`, and a time without an offset is read in the time zone of your session.

```sql
SELECT * FROM raw_erp.customers__history
 WHERE _valid_from <= '2026-11-13 07:59:00+00' AND (_valid_to > '2026-11-13 07:59:00+00' OR _valid_to IS NULL);
```

This returns customers 7 (Bonn) and 9 (Essen). A moment before the first load returns nothing: there was no mirror yet. The view exists whenever the change log does, and a column the source adds later appears in it, empty for the versions before. After a column took a type of another family, its values of the moments before stand in its retired column `<name>__<run>` (below), and the column of its name is empty for them; the condition on the view is the same. Both exist only for a table with a key and without `log = false`.

**Columns that go, come and change.** A column the source drops leaves the mirror and stays in the change log and the history view. The change log gets a `U` for every row that had a value in it, so the version that had the value ends at the moment the column went and the next one has it empty. A column that comes back continues its old column in the change log, empty for the versions in between. Where a column comes back with a type of another family, the change log's old column is renamed `<name>__<run>` (a retired column, here `city__812` for run 812), keeps its values, and a new column takes the name; the history view shows both. The change log says which of its columns are retired, in a comment on each (`{"retired": "city"}` on `city__812`), and a run knows a retired column by it, not by its name; a person who drops that comment makes the next run fail, and the reason holds the text to put back, which is the column's note in the columns table. A type of the same family that is widened is widened in the change log too. A renamed column is renamed in the change log, so the history view shows it under its new name at every moment, also before the rename; the columns table keeps the old name for the moments before, and its row of the new name says the old one in `was`, which joins the two. The columns table says when each of this happened ([below](#the-columns-table)).

What a change of columns costs in the change log: a column that goes writes a `U` for every row that had a value in it, a type of another family one for every row (a `text` column that takes the source's type in place only one for a row whose value differs), and a changed key a `D` and an `I` for every row, with the mirror rewritten; a new column, a widened type and a rename write none. "What changed yesterday" on such a change log then lists every row. In the shakedown before the merge (H4), 40 changes of columns of a table of 100,000 rows gave 4.2 million change-log rows, 383 MB.

**A changed key.** The mirror is replaced as a whole under the new key, and the change log gets a `D` for every old row and an `I` for every new one, with the moment of the run. The history view then has one branch per key, joined with `UNION ALL`, each over its own stretch of the change log and partitioned by its own key: the stretch of the old key reaches up to the moment of the change and its `D` rows, the next begins with its `I` rows. The keys and the moments they changed are the comment on the change log's column `_op`, and the view is built from that comment and from nothing in `_rowvioli`:

```sql
SELECT col_description('raw_erp.customers__log'::regclass, (SELECT attnum FROM pg_attribute
        WHERE attrelid = 'raw_erp.customers__log'::regclass AND attname = '_op'));
-- [{"key": ["customer_no"]}, {"from": "2026-11-24T09:15:02.113845+00:00", "key": ["customer_no", "name"]}]
```

Every change log the program begins has the comment with its one key; one without it is from before this version (one key) or lost it. A person who drops or changes the comment makes the next run fail after a change of key, and the reason holds the text to put back (`COMMENT ON COLUMN "raw_erp"."customers__log"._op IS '...'`): it is the latest note `the change log's keys: ...` in `columns__log`. A comment that is not what the program wrote, a key that is no list, a `from` that is no moment or a column the change log does not have, counts as lost. A run that renames or retires a column of a key rewrites the comment in the same transaction. A change log from before this version may need the comment once: where the first run after the upgrade cannot tell whether a person or the definition changed the key ([A key](loading.md#columns)), its reason gives both comments, and the one a person puts there says the key the change log was written under.

A changed key costs two log rows per row, and the history before the change is read by the old key. Nothing before it is lost.

What changed in a period is a condition on the change log. An update shows the new values, a delete the last ones:

```sql
SELECT _op, customer_no, city FROM raw_erp.customers__log
 WHERE _loaded_at > '2026-11-13 07:59:00+00' AND _loaded_at <= '2026-11-13 07:59:10+00' ORDER BY customer_no;
```

This returns `U` for customer 7 (Cologne) and `D` for customer 9 (Essen).

On a long history the view is fast for one key and slow for one moment, measured on a log of 499 000 rows ([section 13](measurements.md#13-the-history-view-on-a-long-change-log)). A person who asks for the versions of one key may create an index, which the program never does: `CREATE INDEX ON raw_erp.customers__log (customer_no, _loaded_at)` took such a query from 8.9 to 0.1 ms. For one moment the view takes the time of the whole view (305 ms there) and no index helps; the same moment asked of the log directly took 117 ms, 2.6 times less:

```sql
SELECT customer_no, city
  FROM (SELECT DISTINCT ON (customer_no) * FROM raw_erp.customers__log
         WHERE _loaded_at <= '2026-11-13 07:59:00+00' ORDER BY customer_no, _loaded_at DESC) l
 WHERE _op <> 'D';
```

## The columns table

Which columns and types a mirror had at a moment, and what caused each change, is kept the way rows are: `_rowvioli.columns` is to the columns of the mirrors what a mirror is to its rows, `_rowvioli.columns__log` its change log and `_rowvioli.columns__history` its history view, with `_op`, `_run`, `_loaded_at`, `_valid_from` and `_valid_to` as for any change log; the history view carries `_run` and `_op` as well, and for each version the run that ended it with that run's `by` and `note` (`_valid_to_run`, `_valid_to_by`, `_valid_to_note`, empty while it is current), so that who may read only it reads what changed, in which run and why, also where a version ended with none after it. `_loaded_at` is that of the rows published in the same transaction, so a column's change and the rows loaded with it carry the same moment. The three are written by the publishing transaction only, for every table, with or without a key.

```
columns   target_schema, target_table, column     the key
          type          the type in the target
          source_type   the type as the connector delivered it
          key           the place in the key (1, 2, ...), empty if not a key column
          mirror        whether the mirror has the column; false for one only the change log has
          was           the name before a rename or a retirement
          by            source, definition, reader, hand or found
          note          see below
          id            the table's id in _rowvioli.tables, not part of the key
```

There is one row per column of a mirror and one per column only its change log has: a column that left the mirror (`mirror` false) and a retired column `<name>__<run>`.

- **`by` says what caused the change.** `source`: the source changed. `definition`: the definition did, with a type under `columns`, a `renamed`, a changed `key`, or a column taken out of a REST table's `columns` (every change a run makes to the columns of a REST table is `definition`, and so is every change of a column a table names under `columns`, one that comes included, and a pin taken out of a CSV, Excel or JSON column). `reader`: the change came with another version of the program or of the driver than the table's last successful run had, or that run had none, so it is not necessarily the source's; the note holds both versions (`program 0.4.1 to 0.5.0, driver duckdb 1.5.0 to duckdb 1.5.1`). `hand`: a person changed the mirror or its change log, and the next run that published found it. `found`: the first fill of a table, or the columns of a mirror renamed by hand under its new name; where the first fill is of a mirror that was there, such as the first run after the upgrade to version 4, what the run changed in it has its cause, and only what it found unchanged is `found`.
- **`note`** lists, for a column that left the mirror, the indexes, statistics objects, column grants and the comment that Postgres dropped with it without a word (`index raw_erp.customers_city_idx, the grant of SELECT to reader, its comment went with it`; a consumer's unique index or constraint, check, exclusion or foreign key constraint on it stops the run instead); for a table taken over whose rows the run deleted or changed, on its first column, `taken over: the rows this run found in the table begin the change log, before the rows of this run that deleted or changed them`; for a rename the data proved, `proven by the data: 20 rows unchanged otherwise, 20 of them equal, 5 distinct values`; for a changed key `the change log's keys: ` and the comment on `_op`; for a retired column `the change log's comment: ` and its comment; for a primary key a person changed and the run put back, `the primary key (a) was put back to the definition's (b)`.
- **`source_type` is the type as staged**, not as the source named it: a `json` column arrives as `jsonb`, a `varchar(n)` as `text`, and a mirror that is wider than its source says why in the pair of `type` and `source_type`.
- **A change by hand is dated when it is noticed**, by the run that publishes next, and not at all while its table fails. A column that a person drops from the mirror and the run adds again is recorded as `hand`; the change log gets a `U` for every row whose last version there differs from the mirror after that run, so the history shows the old values until then.

Which columns did the table have on 1 March? A column the mirror has is `mirror`; without that condition the change log's columns come too:

```sql
SELECT "column", type, "key" FROM _rowvioli.columns__history
 WHERE target_schema = 'raw_erp' AND target_table = 'customers' AND mirror
   AND _valid_from <= '2026-03-01 00:00:00+00' AND (_valid_to > '2026-03-01 00:00:00+00' OR _valid_to IS NULL)
 ORDER BY "column";
```

What changed in a table since a moment, in which run, by whom, and what the note says, with the versions that ended since:

```sql
SELECT _valid_from, _run, _op, "column", type, mirror, was, "by", note, _valid_to, _valid_to_run, _valid_to_by,
       _valid_to_note
  FROM _rowvioli.columns__history
 WHERE target_schema = 'raw_erp' AND target_table = 'customers'
   AND (_valid_from > '2026-03-01 00:00:00+00' OR _valid_to > '2026-03-01 00:00:00+00')
 ORDER BY _valid_from, "column";
```

`_op` is `I` for a column the record did not have and `U` for a change. A column a person dropped from mirror and change log, and every column of a mirror renamed by hand under its old name, is closed instead: its last version ends then and none follows, and that version says the run that closed it, `by = hand` (`_valid_to_run`, `_valid_to_by`); `columns__log` has it as a `D` row.

The reader of `columns__history` needs `SELECT` on that view and nothing else in `_rowvioli`, as for the history of a mirror ([Rights](operation.md#the-target)). With it the reader sees the columns of every table of the target, in every schema, and in the notes the names of the indexes and constraints that went with a column and of the roles that had a grant on it.

**The notification.** A run that records a change of columns, a key or a name notifies the channel `rowvioli_schema` in the transaction that publishes it, once per run, so a listener hears it at the COMMIT and never for a run that was rolled back. The payload is small and fixed: `{"schema" : "raw_erp", "table" : "customers", "run" : 812}`, as Postgres writes a JSON object. A listener reads what changed from the history view, the versions the run began and those it ended, a column it closed among them, which needs no right on `columns__log`:

```sql
SELECT target_table, "column", _run, _op, type, mirror, was, "by", note, _valid_to_run, _valid_to_by, _valid_to_note
  FROM _rowvioli.columns__history WHERE _run = 812 OR _valid_to_run = 812;
```

The notification is not sent for a first fill where every column is `found`: a table's first fill is no change of columns. A first fill that changed a column, such as the first run after the upgrade on a table whose source dropped one, sends it. A change `by = hand` or `by = reader` is sent as well.

```sql
LISTEN rowvioli_schema;
```

**The publication.** Every run that publishes notifies the channel `rowvioli_published` in the publishing transaction, so a listener hears it at the COMMIT, never for a run that failed or was rolled back, and a run that changed no row notifies too, with zeros. The payload is `{"schema" : "raw_erp", "table" : "customers", "run" : 812, "inserted" : 3, "updated" : 0, "deleted" : 1}`, the counts of the row of the run in `_rowvioli.runs`. A listener needs a connection that stays with its session, a direct one or one through a pooler in session mode: behind a pooler in transaction mode it hears nothing and cannot tell that from a quiet source. The notification is a signal and no queue: one sent while nobody listens is gone, and after a reconnect the listener reads the runs of `_rowvioli.runs` with `status = 'ok'` and a `finished_at` later than the last one it saw (`run` in the payload is the `run` column there).

```sql
LISTEN rowvioli_published;
```

Every role of the database can listen on a channel, on this one and on `rowvioli_schema`, and so sees the names of tables and their counts.

## Comparing in the target

Staging table and mirror sit next to each other in the target. One query finds the differences and writes them into a small TEMP table. Publishing then touches only these rows.

```sql
-- deleted: in the mirror, no longer in the staging table
SELECT 'D', m.customer_no, m.name, m.city
FROM ONLY raw_erp.customers m
WHERE NOT EXISTS (SELECT 1 FROM stage s WHERE s.customer_no = m.customer_no)

UNION ALL

-- inserted or updated: in the staging table, missing or different in the mirror
SELECT CASE WHEN m.customer_no IS NULL THEN 'I' ELSE 'U' END, s.customer_no, s.name, s.city
FROM stage s LEFT JOIN ONLY raw_erp.customers m ON m.customer_no = s.customer_no
WHERE m.customer_no IS NULL
   OR ROW(s.customer_no, s.name, s.city) IS DISTINCT FROM ROW(m.customer_no, m.name, m.city);
```

- **Row comparison instead of a hash.** `IS DISTINCT FROM` compares column by column and treats nulls correctly. Values that Postgres counts as equal are not carried: `interval '1 month'` against `'30 days'`, `0` against `-0`, `1.500` against `1.5`, `{"a":1.0}` against `{"a":1}` in `jsonb`. The run reports no change and the mirror keeps the value it has. This holds for the columns of a table with a key, and since 0.7.0 for a table without one too.
- **Columns are named explicitly.** `ROW(...)` compares by position. After a column has been added, the order in mirror and staging table can differ, so the program generates the column lists by name. `ROW(s.*)` would be wrong.
- **One pass.** Postgres reads both tables once and joins them on the key. The cost grows linearly with the number of rows.
- **Composite keys** only add columns to the join condition.
- **`ONLY`** reads and deletes the rows of the mirror itself, never those of a table of a consumer's that inherits from it.
- **Without a key** the whole row is the key, and a row may occur more than once. Staging table and mirror are grouped by every column and the copies of each row counted on both sides; the transaction deletes the surplus copies and inserts the missing ones, and NULLs count as equal. There is no change log. The run counts the copies added as inserted and the copies taken away as deleted, none updated, so `0 inserted, 0 deleted` means the mirror was not touched. It costs a comparison of every column: at 10⁷ rows with 1 % changed about twice the CPU time of deleting all rows and inserting them again (what every run did before), and a mirror that keeps its size, a fifth of the WAL and a transaction of 2.6 s instead of 16.3 s (experiment 18); a table with a key costs about the same in comparison, so name a key where one exists. When more than half of the mirror's rows go, or a column is widened or takes the source's type in place in a run that also deletes a row (the rewrite moves the copies the comparison found by their place), the transaction deletes all rows and inserts the staging table and counts them so; a run that widens and deletes nothing changes only the rows that differ. A table whose rows all change on every run therefore takes up twice its size when vacuum runs between two runs, and its whole size more per run while it does not (a long query, an open transaction, or autovacuum not having run yet; under a held snapshot a mirror of 164 MB went to 983 MB in five runs, experiment 18): for it, `autovacuum_vacuum_cost_delay = 0` on the mirror is yours to set, the program sets none. Consumers never see an empty table. If a row the run was about to delete was moved (`VACUUM FULL`) or removed by hand between its comparison and its transaction, the run fails and publishes nothing, and the next run succeeds; another row deleted by hand does not fail it, and the next run puts it back (decision 59).

The comparison is safe although it runs before the transaction: as long as the run holds the table lock, no other run changes the mirror.

Publishing itself:

```sql
BEGIN;
INSERT INTO raw_erp.customers__log (_run, _loaded_at, _op, customer_no, name, city)
SELECT :run, now(), _op, customer_no, name, city FROM diff;                 -- unless log = false
DELETE FROM ONLY raw_erp.customers m USING diff d
 WHERE d._op = 'D' AND d.customer_no = m.customer_no;
UPDATE ONLY raw_erp.customers m SET customer_no = d.customer_no, name = d.name, city = d.city
  FROM diff d WHERE d._op = 'U' AND d.customer_no = m.customer_no;
INSERT INTO raw_erp.customers SELECT customer_no, name, city FROM diff WHERE _op = 'I';
UPDATE _rowvioli.tables SET loaded_at = now(), attempts = 0 WHERE id = :table;
UPDATE _rowvioli.runs SET status = 'ok', finished_at = now(), inserted = ..., updated = ..., deleted = ...
 WHERE run = :run;
COMMIT;
```

Where the plan holds more than added columns ([Columns](loading.md#columns)), publishing begins differently: it locks mirror, change log and history view in one statement with `LOCK TABLE ... IN ACCESS EXCLUSIVE MODE NOWAIT`, tried again for up to ten seconds, so that a run never waits for a lock while it holds another and cannot deadlock with a consumer who reads them in another order. Between two tries it waits for `SHARE UPDATE EXCLUSIVE` on the mirror and then on the change log, one at a time and let go at once: an autovacuum is in the way of that lock, and Postgres cancels one that somebody has waited for longer than `deadlock_timeout` (a second), while readers and writers neither hold it up nor wait behind it. It waits only while nothing but a vacuum is in the way: while a reader holds the table too, the autovacuum goes on, or it would be cancelled at every try and never end. For the same reason a table that keeps failing makes it give way only at its first, second, fourth, eighth try and so on. A cancelled one comes back by itself. A run that only adds columns takes the same lock and goes on with the diff. Otherwise it then drops the history view, carries out the plan (renames, retired columns, the key, columns that go, widened types), applies the diff, creates the history view again, writes the columns table, notifies on `rowvioli_schema` and ends with the check of the target name, as above.

## How Postgres counts

There is no counter that is incremented and decremented. What is counted are the locks that are actually held at this moment.

Every table lock has two numbers: that of the source and that of the target table. Postgres lists all held locks in the system view `pg_locks`. The number of tables of a source that are loading right now is the number of rows there carrying the number of that source. The number of all rows is what the target bears in total.

```sql
BEGIN;
-- 1. Only one worker at a time may count and claim, and none while an init brings the schema
--    further: init holds its lock until after its COMMIT, so the version read next is the one it left.
SELECT pg_advisory_xact_lock_shared(hashtext('_rowvioli')), pg_advisory_xact_lock(0, 0);
SELECT schema_version FROM _rowvioli.meta;  -- another than the program's: it claims nothing and says so

-- 2. Count: table locks held in this database, per source and in total.
SELECT classid AS source, count(*) FROM pg_locks
 WHERE locktype = 'advisory' AND classid <> 0 AND objsubid = 2 AND granted
   AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
 GROUP BY classid;

-- 3. If the total is below max_running: take the lock of a table never tried, else of
--    the most overdue table, whose source is below its parallel, and count the attempt.
SELECT pg_try_advisory_lock(:source, :table);
UPDATE _rowvioli.tables SET attempted_at = now(), attempts = attempts + 1, reason = NULL WHERE id = :table;
INSERT INTO _rowvioli.runs (run, "table", worker, started_at, status) VALUES (:run, :table, :me, now(), 'running');

COMMIT;  -- releases only the counting lock from step 1, the table lock stays
```

- **Step 1 prevents overtaking.** Without it, two workers could read "three of four" at the same time and both take a table.
- **The count cannot drift.** If a worker dies, its lock disappears from `pg_locks` and no longer counts. Nobody has to book anything back.
- **The same view detects dead runs.** A run recorded as `running` whose table lock is missing is dead. Nobody has to act on that: the table becomes due again when its pause is over, and the run that claims it then closes the dead run's row in `runs` as `failed` with the reason `worker lost`.
- **Order when finishing.** A run first records its result and then releases the lock. The other way round, a finished run would briefly look like a dead one. The one exception is a run the worker ends, after `max_seconds` or with its target connection lost: ask, kill, then write. The worker asks the run with SIGINT, which its driver turns into a cancel of the statement it waits for, in the source or the target, and the run ends; one that has not ended after 5 seconds is killed. Only then does the worker write its reason, which replaces the one the run wrote when asked (a cancel) on the run and on its table, but not an `ok` of a run that published meanwhile, and on the table only while no later run claimed it. For every run it did not hear finish (one it ended, one that lost its target connection, one that died) the worker's line and the answer of `run` come from the run's row, after that: the publishing transaction writes the `ok`, so a publish that committed while its answer was lost, or as the kill came, reads `ok` with the row's counts. Meanwhile the run may briefly show as `worker lost`; a claim in that moment closes its row as `worker lost`, which the worker's reason then replaces in `runs`. A run whose worker died asks itself the same way, records `worker lost` and ends after 5 seconds. On Windows a run cannot be sent SIGINT: the worker kills it at once, and a run whose worker died ends at once.
- **Number 0 is reserved.** It marks the counting lock. Sources get numbers from 1.

The prototype claimed this way with 6 workers of 4 slots, two sources with `parallel` 2 and 3, and `max_running = 4`. A probe every 20 ms never saw more than the limits, and both were reached. With the counting lock removed, the same test broke the total limit in 1 of 4 runs. Details in [docs/measurements.md](measurements.md#9-the-prototype).

## Failures

| What happens | Consequence | Lock released after |
|---|---|---|
| Worker crashes while Postgres waits for it | transaction discarded, run dead, retried after the pause | under 0.3 s (measured) |
| Worker crashes while Postgres is computing a statement or waiting for a lock | as above, as soon as Postgres notices the loss | under 4 s with a connection check every 2 s (measured), otherwise when the statement ends |
| Machine or network drops out | as above, detected through the server's TCP keepalive | about 60 s (62 s with a container's network cut, [measurements](measurements.md#11-a-worker-whose-network-is-cut)) |
| Source is unreachable for a moment | the run fails, the next one starts a minute later | right after |
| Source stops answering | the worker ends the run's process after `max_seconds` | right after |
| A table fails again and again | the pause doubles up to `max_age` (up to a minute for a shorter one). The status shows the reason and the number of attempts. | |
| A connector is not installed on a worker | the run fails with a reason that names the worker | right after |
| The target fails over to another node | connections drop, running loads end without publishing, the retry catches up | with the connection |
| An object of a consumer depends on a column, type or key that would change | the run fails and names the object, nothing is published | right after; the next run goes on once the object is changed |
| Target Postgres is unreachable | workers wait and retry. Nothing is loaded. | |
| Target Postgres restarts during a run | the run fails with `connection to the target lost`. `work` records it once the target is back, and loads on. `rowvioli run`, whose own connection is gone too, ends with the line `connection to the target lost` and exit code 1, answers each table in flight in its JSON as failed with that cause, and the status shows `worker lost` until the table's next run | with the connection |
| The target's disk is full | the run fails with Postgres's `could not extend file "base/16384/16385": No space left on device` and the way out, `the target's disk is full: free space there or enlarge it, and the next run tries again`; the file is one of Postgres's own, no value of a row. The way out comes where Postgres reports the error to the run (SQLSTATE 53100). Where the write-ahead log cannot grow, Postgres stops with a PANIC and restarts instead: the run reads `connection to the target lost` and its table `worker lost`, and the server log has the cause | right after |

In no case does anything half-done become visible: a COMMIT needs a command from the worker, and the worker is gone by then.

The target's server log can hold values of rows: Postgres writes every error into it with its message, which may quote a value, and a reason that leaves a message out says that the server log has it. Besides an error a run fails with, a run raises one for a value that does not cast in two checks, where the reason names only the column: the cast of a connector's column to the type its `rowvioli:type` names, and, where a column of a mirror is text and the source now gives it a type, the check whether its values cast to that type in place. From Postgres 16 the run asks `pg_input_is_valid` first, for the first only where the connector is another than `postgres`, and nothing is written; on Postgres 14 or 15, and for the first where the connector is `postgres`, whose text is the source's own output of its type, the value is written, for the first twice: once by the cast and once by the check that names the column. Give the target's server log only to whom may read the data.

The program sets on its own connections:

- Keepalive: `keepalives_idle=30`, `keepalives_interval=10`, `keepalives_count=3`, `tcp_user_timeout=60000` in the URL, so the worker notices a dead server
- The same for the server's side of the session, `tcp_keepalives_idle = 30`, `tcp_keepalives_interval = 10`, `tcp_keepalives_count = 3`, `tcp_user_timeout = 60000`, so Postgres notices a dead worker and frees its locks. Without them the server's default applies, two hours on Linux.
- `client_connection_check_interval = 2s`, so that Postgres looks for the client during a long statement too
- `jit = off`, whatever the server says: on Postgres 18 with `jit` on, the comparison of a table without a key ran in quadratic time. A consumer's trigger on a mirror runs in this session, so without JIT too ([measurements](measurements.md#19-jit-and-the-comparison-of-a-table-without-a-key-on-postgres-18))
- `search_path = pg_catalog, pg_temp`, so that another role's `public.col_description(oid, smallint)` or `public.generate_series(integer, bigint)` is not run as the worker and a `public._diff` or `public._stage` table does not shadow the program's temporary tables (what Postgres does for its maintenance commands since 17). A consumer's trigger on a mirror runs in the session of the run and so under this path, as does a function in a check constraint, a default, an index or a policy of a mirror: it names the schema of what it uses, or carries its own path (`ALTER FUNCTION .. SET search_path = ..`). A consumer's function that does not find a table, a function or a type fails the run with a withheld reason that names the function and says this
- `quote_all_identifiers = off` (also as a startup option, since it breaks the driver's type lookup, which runs before any `SET`; a URL with `options` of its own keeps them, and behind a pooler that refuses the startup option, as PgBouncer does, only the `SET` remains), `standard_conforming_strings = on`, `exit_on_error = off`, `default_transaction_isolation = 'read committed'`, `idle_session_timeout = 0` and `transaction_timeout = 0` (Postgres 17 and later), so that a setting of the database or role cannot change what a statement means or end the session; the planner's `enable_*` switches (`hashjoin`, `mergejoin`, `nestloop`, `sort`, `hashagg`, `tidscan`, `seqscan`, `indexscan`, `indexonlyscan`, `bitmapscan`, `material`) are `on`, so that no plan method is unavailable. `lock_timeout` stays the role's, which ends a run that waits for a consumer's lock on a mirror; only the waits for the program's own advisory locks (the claim, `init`, a schema's first table) are without it
- `vacuum_cost_delay = 0` and `default_statistics_target = 100`, so that the statistics a run gathers on the key of its staging table, before it looks for a key that occurs twice, take the sample Postgres ships, without pauses
- `enable_nestloop = off` for a table whose mirror or change log has fewer rows than pages in Postgres's statistics, as an `ANALYZE` during a load leaves them: the planner takes such a table for an empty one and would compare each row with each. The next `ANALYZE` of the table ends it
- `lc_messages = 'C'` and `session_replication_role = 'origin'`, which an ordinary role may not be allowed to set: the first is left as it is then; for the second the command stops with a message, since under `replica` a consumer's foreign keys and triggers on a mirror would not see what a run writes, and `ALTER ROLE <role> RESET session_replication_role` (or `IN DATABASE`) lifts it. All of these go to the server in one statement
- A run that adds a column locks mirror, change log and history view first, without waiting, tried again for up to ten seconds, as for every change of columns ([Comparing in the target](#comparing-in-the-target)), so that a long-reading consumer cannot block the run forever and the run never waits for one while it holds another. The run then fails with `raw_erp.customers, its change log or its history view stayed in use for 10 s, so its columns could not change; the next run tries again` and loads after its pause. Once it holds them, every other lock it needs is waited for 50 ms at most, so that a reader of the mirror never waits long behind the run: a consumer's table with a foreign key to the mirror that is locked when a deleted row is checked against it, or the table's row in `_rowvioli.tables` while an `apply` holds it. The run then lets go of everything and tries its publishing again, as it tries the lock, so a short `apply` only delays it; when the object stays in use for ten seconds of tries, it fails with `raw_erp.customers, its change log and its history view were held by this run when an object it needed was in use (such as a table with a foreign key to it, or its row in _rowvioli.tables while apply ran), and it stayed in use for 10 s of tries, so the run did not wait for it: nothing was published, the next run tries again`.

The control connection must go to Postgres directly, or through a pooler in session mode, not through one in transaction mode. A command that opens the target reads `pg_backend_pid()` on its connection, on a second connection, and on its connection again, before it claims anything; a run process leaves it to the worker that started it. Postgres gives every connection a server process of its own for its life, so the second connection never has the first one's, and one connection never changes it. A pooler in transaction mode hands a server process to whichever client asks next: an idle one hands the first connection's to the second, a busy one moves the first between its transactions, and a very busy one loses the driver's statement to another client (`SQLSTATE 26000` or `08P01`). Each of the three stops the command with `a connection pooler in transaction mode is in front of the target; use session mode or connect directly`. The second connection costs a command one connection more for a few milliseconds (34 ms on a laptop to a local container); where the server or the pooler has none to spare (`max_connections`, PgBouncer's `max_client_conn`), it is not asked and the two reads on the command's connection decide alone. It was caught in every one of 400 checks with up to 16 busy neighbours ([measurements](measurements.md#14-the-pooler-check-behind-pgbouncer-in-transaction-mode)). Nothing is claimed through such a pooler: a table lock taken there would stay on a server process the pooler keeps, and the table would show `loading` until the pooler restarts.
