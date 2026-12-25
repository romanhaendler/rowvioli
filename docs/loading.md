# Loading

When a table is loaded, what a run does step by step, the checks before publishing, what a person does by hand, and how workers share the work.

## Overview

The definition names every table and its maximum age. `rowvioli apply` writes it into the target. Workers know nothing but their connectors: they take the next due table from the target, load it and publish it in its own transaction.

```mermaid
flowchart LR
    subgraph Deploy[Deployment of the definition]
        D["sources/*.toml<br/>worker.pub"]
        E["environment<br/>ERP_PASSWORD=…"]
        A[rowvioli apply]
    end
    subgraph PG[Target Postgres]
        S[("_rowvioli.sources<br/>type, encrypted connection")]
        T[("_rowvioli.tables<br/>one row per table")]
        L[["table locks<br/>one per target table"]]
        M[("raw_erp.*<br/>mirrors and change logs")]
    end
    subgraph Workers[Workers, any number, all alike]
        W1[Worker 1]
        W2[Worker 2]
        Wn[Worker n]
    end
    Q[(Sources)]

    D --> A
    E --> A
    A -->|writes| S
    A -->|writes| T
    W1 -->|takes a due table| T
    W2 -->|takes a due table| T
    Wn -->|takes a due table| T
    Q -->|reads| W1
    W1 -->|loads| M
```

Whoever deploys the definition needs access to the target and nothing else: no driver, no route to a source. A worker needs no checkout, no configuration file and no address under which it can be reached.

The terms are defined in the [glossary](../GLOSSARY.md).

## When a table is loaded

The target stores only facts per table. When a table is due is computed from them on every query.

| Fact | Meaning | Written by |
|---|---|---|
| `max_age` | allowed maximum age | `apply` |
| `at`, `timezone` | load times and the time zone they are meant in | `apply` |
| `loaded_at` | when the table was last published | the worker, inside the publishing transaction |
| `read_at` | when the run whose rows are published began; the age counts from it | the worker, inside the publishing transaction |
| `usual_run` | the usual run time: the mean of the last run's time and the value before, so each older run counts half as much; of a table with `changed_at`, of its reads of what changed | the worker, inside the publishing transaction |
| `changed_at` | the column that says when a row last changed | `apply` |
| `whole_at` | when the last published run that read the whole table began | the worker, inside the publishing transaction; `apply` empties it when it changes how the table is read |
| `attempted_at` | when the last run began | the worker, when it claims the table |
| `attempts` | runs since the last success | the worker: plus one when claiming, zero on success |
| `requested_at` | when somebody asked for a load now | a person or another system |

```
due_at =  at once                       if never attempted
          requested_at                  if requested after the last run began
          read_at + max_age - (2 x usual_run + 10 s)
                                        if the last run succeeded
          attempted_at + pause          otherwise

          or the next load time after the last run began, if that is earlier
```

- **Load times.** A load time is a request the clock makes. Everything said about a request under [Loading now](#loading-now) holds for it. A table loaded at times of day takes a `max_age` above the gap between its load times, or it is read once more before each: with `at = ["02:00"]` and `max_age = "1d"` early by the lead for the `max_age` (below), and again at 02:00. Both promises are kept (decision 60).

- **Early by the run.** A table is due early enough that a run twice as long as usual, and the ten seconds a worker needs to take it, still publishes before the mirror reaches its `max_age`. A table of `5m` with runs of 30 seconds is due at 3m 50s. Of a `max_age` below 20 seconds the ten seconds would leave little or nothing, so half of it counts instead, but at least three seconds, since a worker looks every two: a table of `10s` is due after some five seconds. One of about `3s` and less loads without a break; that may keep it, but nothing promises it, and `status` warns. Without a usual run time (never published) only the ten seconds count, or what stands for them; a due time before `loaded_at` is simply due now. So a table is read every `max_age` minus the lead, a little more often than once per `max_age`, and without a break when its runs take a third of `max_age` or more. A table can keep its `max_age` only if twice its usual run time and these seconds fit into it; otherwise it is late in every cycle and `status` says so ([Operation](operation.md)). A load time stays the moment the read begins.
- **Order.** A worker takes a table that was never tried (`new`) first, then the table that is the most overdue measured against its own `max_age`. A five-minute table that is two minutes late overtakes hourly tables that are ten minutes late, and a new table does not wait behind tables that stay overdue: it is due the moment it comes and would count as hardly late at all. Once tried, a table that failed takes its turn by how overdue it is, so tables that always fail cannot take every slot. A table that cannot keep its `max_age` (the slow-run warning of `status`) is due again the moment it publishes, so by this order it stays ahead of tables that could keep theirs; with too few slots those wait and get late.
- **Retry.** After a run that did not succeed, the pause is one minute, then 2, 4, 8 minutes and so on, but never longer than `max_age`. With a `max_age` below a minute it begins with that and doubles up to a minute: 5, 10, 20, 40, 60 seconds for `5s`, so that a source that is down is not asked all the time. A success resets it. A nightly table that fails at 02:00 is tried again at 02:01, 02:03, 02:07, 02:15, 02:31, 03:03 and so on.
- **A crash needs no bookkeeping.** The attempt was counted when the table was claimed and the success never came. The pause follows from that. A crashed worker and a failed check go through the same formula.
- **A changed `max_age`, `at` or `timezone` takes effect at once**, because nothing derived is stored. A shortened `max_age` makes a table late at once if its age is above it.
- **All times come from the clock of the target.** Clocks of workers and callers do not matter.

A table that loads only at night still has the `max_age` of its source, and is due when that is over as well. Give the table a long one of its own:

```toml
"public.orders" = { key = ["order_no"], at = ["02:00"], timezone = "Europe/Berlin", max_age = "7d" }
```

`rowvioli status` shows it as due at the next 02:00, for example `in 4h 27m`, whatever its age.

### Loading now

For a load that should not wait, for example after the nightly batch of the ERP system has finished or after the cause of a failure has been fixed:

```sql
UPDATE _rowvioli.tables SET requested_at = now() WHERE source = 'erp';
```

`rowvioli run erp` does the same and then loads in its own process.

| Requested | Consequence |
|---|---|
| before a worker starts | one run, however often it was requested |
| while the table is loading | it loads once more afterwards, because the running read can be older than the request; under `rowvioli run` that load is the next `run`'s or a worker's |
| while the table is loading, and that run fails | one more run at once, because the request was not served (under `rowvioli run`, by the next `run` or a worker). Then the pause. |
| and the run that serves it fails | the normal retry with its pause takes over |
| by the clock, at load times that passed while no worker ran | one run as soon as a worker runs, however many load times passed |
| by the clock, at a load time while the table is loading | it loads once more afterwards, as in the second row |

Nobody ever resets `requested_at`. The formula only compares two points in time, so there is no flag that a worker could clear while somebody sets it.

## A run

A run loads exactly one table, in a process of its own. It uses a single connection to the target, the control connection. On it the run holds the table lock, fills the staging table, checks, compares and publishes.

```mermaid
flowchart TD
    A["1 Claim<br/>take the table lock, count the attempt"] --> B["2 Read the table's row, decrypt the connection<br/>hand it to the connector"]
    B --> C["3 Fill the staging table<br/>connector reads, COPY writes, chunk by chunk"]
    C --> D["4 Check and plan<br/>columns, keys, zero rows"]
    D --> E["5 Compute the diff<br/>into a small table, check the share of deletions"]
    E --> F["6 Publish<br/>one transaction: plan, change log, mirror, columns, loaded_at"]
    F --> G["7 Close the connection<br/>lock released, staging table gone"]

    B -.->|connector missing or connection broken| X["run failed<br/>target table unchanged, retried after the pause"]
    C -.->|source drops out| X
    D -.->|check violated| X
    E -.->|too many deletions| X
    F -.->|SQL error, rollback| X
```

Until the COMMIT in step 6, consumers see the old state. Any abort before that leaves the target table unchanged.

Three things hang on the control connection inside Postgres: the table lock, the TEMP tables and the open transaction. If the process dies in the middle of a step, Postgres removes all three. Nothing has to be cleaned up, and the run shows as dead until the retry.

### Reading what changed

A table with `changed_at` (decision 61) takes the same path; only step 3 reads less, and step 5 finds no deletions.

**The whole table is read** when somebody asked for it since the last whole read that was published began, by a request or a load time; at the first run; at the first run after `apply` changed the table's `key`, `changed_at`, options, target name or its source's type or options; when the mirror is empty, missing or lacks the column; when the run would change the columns or the key of the mirror, since a new column would stay empty in every row not read; and when a consumer's constraint on the mirror refuses what changed, such as a unique index whose value moved from a deleted row to a new one. A whole read that fails is tried again as a whole read. `apply` cannot see that a connection now leads to another database, since it is sealed: ask for the source's tables then (`rowvioli run erp`).

**Otherwise the run reads the rows whose `changed_at` is at or after the newest one of the mirror less one hour**, and those without one. The hour is for a transaction of the source that set the time before it committed. What is read again and has not changed writes nothing.

- **A time after the last read** does not count as the newest, or one row dated 2099 would end the reading of changes; such a row is read each time. A `timestamp` or a `date` says no zone, so there only what is at least 12 hours older than the last read counts, the distance of the zone furthest west from UTC: no zone, and no change of the source's or its session's, loses a row, and in exchange each run reads the changes of the last half day again (a day and a half in the zones furthest east). A `timestamptz` read by `postgres` is exact and reads the last hour; through `odbc` a driver may deliver one as a local time, which counts as a `timestamp`.
- **`max_delete_share` and the protection against zero rows** judge the whole reads only: a read of what changed deletes nothing, and finding nothing is its usual result.
- **A row deleted from the mirror by hand** comes back with the next whole read.
- `_rowvioli.runs.read_from` says from when a run read, and is empty for the whole table; `rows_read` counts what it read.
- The newest time is asked of the mirror, which Postgres reads whole for it unless an index on the column answers (`CREATE INDEX ON raw_erp.orders (updated_at)`); in the source an index on the column is what makes the read fast.

### How the program works

Heavily simplified:

```python
def work(slots):                                   # the whole server
    while not sigterm_received():
        if a_slot_is_free() and something_is_claimable():   # due, within parallel and max_running
            start_process(load)                    # one process per table
        else:
            sleep(2)
    wait_for_running_processes()                   # each still ends after max_seconds

def load(target):                                  # target = control connection
    table = target.claim()                         # most overdue table: lock taken, attempt counted
    if table is None: return                       # another worker was faster

    read   = connectors[table.type].read           # the only thing a worker brings along
    chunks = read(decrypt(table.connection), table.name, table.options)
    target.copy_into_staging(chunks)               # writes chunk by chunk

    target.sql("check columns, keys, zero rows; plan what happens to the columns")
    target.sql("compute the diff into a small table, check the share of deletions")

    target.begin()
    target.sql("carry out the plan: columns that go, widen, key")
    target.sql("diff into the change log")
    target.sql("apply diff to the mirror")
    target.sql("record the columns")
    target.sql("loaded_at = now, attempts = 0")
    target.commit()                                # visible from here on
    target.close()                                 # lock released
```

Data passes through the program only in the lines `read` and `copy_into_staging`. Everything else is SQL sent to the target. The program never learns which rows changed, only how many.

`rowvioli run` is the same loop that ends when nothing is due any more.

### Checks before publishing

Step 4 compares staging table, mirror, change log, key and `renamed` and makes a plan: what the run will do to the columns besides adding new ones. Every stop that follows from a rule happens here, before anything is written. What only Postgres can find, an object of a consumer that depends on a column, stops the run in publishing, which rolls back.

| Check | Aborts if | Runs |
|---|---|---|
| Column names | a delivered column name is longer than 63 bytes, the most Postgres keeps of a name, or two are equal in their first 63 bytes. | step 3, as soon as the connector has delivered its columns, before the staging table exists |
| Columns | the plan cannot carry out what the source changed: a column is gone or of another family in a table without a change log, a column of another family is a key column or a column whose type a Parquet file brings itself, not pinned under `columns`, a column of the mirror is not in the change log, a table or view of a person's has the name of the change log or the history view, a name the change log keeps for a retired column is taken, a stated rename cannot act, or the target is a table rowvioli has not published whose columns or primary key are not the source's. A new column is added, a column gone from a table with a change log leaves the mirror, a type of the same family is kept or widened: see [Columns](#columns) and [The stops](#the-stops). | step 4, on the filled staging table |
| Key | a key column is not in the source, a key combination occurs twice in the staging table, a key column is null, a key column is of another family than the mirror's or was dropped from it by hand, the key was taken away while a change log exists, the comment on the change log's column `_op` is lost after a change of key, nothing in the target tells whether a person or the definition changed a primary key from before the upgrade, or a change log from before the upgrade was not written under the primary key. A key that differs from the mirror's primary key is no failure: see [Columns](#columns). | a missing key column in step 3, as soon as the connector has delivered its columns, before the staging table exists; the rest in step 4 |
| Safety limits | the source delivers zero rows while the mirror has rows and `max_delete_share` is below 1, or more than `max_delete_share` of the rows would disappear, or, while `max_delete_share` is below 1, the first run onto a table rowvioli has not published would delete or overwrite a row of it without a change log. | zero rows at the end of step 3; the share after step 5 |
| Change log | a change log exists and this run would not write to it (`log = false`, or the key was taken away), or it exists and its mirror does not. | step 4 |
| Target name | `apply` gave the table another target name, or took it out of the definition, while the run loaded. Nothing is published; a renamed table loads its new name at once (decision 53). | step 6, the last statement before COMMIT |

The share of deletions is known only from the diff, so it is checked after step 5. The safety limits keep a broken source from emptying the mirror in a perfectly consistent way. Zero rows protects a mirror that has rows. A table on its first load, or a mirror that is empty, publishes zero rows: a new empty table in the source is mirrored as an empty table. `max_delete_share = 1.0` on a table (or its source) says that every row may go, so an emptied source then gives an empty mirror (with a key, a `D` row in the change log for each row; without one, an empty table: the mirror's copies all go). The reason for zero rows names this way out (decision 48), and so does the reason for a share: `62 % of the rows would be deleted, more than max_delete_share = 0.5 allows: the source table may have been replaced or emptied; if so, max_delete_share = 1.0 on the table lets one run through`. A source table dropped and created anew with other rows looks the same; set `max_delete_share = 1.0` on the table, apply, let one run load it, and set it back. Under another key, and without a key, only the shrinkage of the mirror counts: a table without a key whose rows all change loads, one that shrinks by more than the share stops.

A table with a key cannot have a column `_op`, and with a change log neither `_run`, `_loaded_at`, `_valid_from` nor `_valid_to`: the diff, the change log and the history view use these names. The run says so before anything else about the columns, and `apply` refuses `renamed` onto one of them.

A change log that exists is complete, so a run that could not keep it complete fails and names the log. The program never renames or drops a table. A person does, and the next run builds anew.

#### Columns

A run changes the columns of a mirror by itself where its change log keeps what was, and stops where a person must decide. The record of every change is in [the columns table](target.md#the-columns-table).

| The source | A table with a key and a change log | Without a change log |
|---|---|---|
| a new column | added to mirror and change log | added |
| a column is gone | leaves the mirror, stays in the change log | stops |
| a type of the same family | the mirror's type stays while every value fits, else mirror and change log are widened | the same |
| a type of another family | the column goes and comes back; a `text` column of a database source takes some types in place (below) | stops; the same `text` column takes such a type in place |
| another key | the mirror is replaced as a whole, the history stays | the mirror is replaced as a whole |
| a renamed column | a rename where the data prove it or `renamed` states it | a rename where `renamed` states it |

The middle column holds for a table with a key and a change log. A table with `log = false`, a table without a key and a table whose change log this run would begin have none that keeps what was.

**A column is gone.** It is dropped from the mirror and stays in the change log, which gets a `U` for every row that had a value in it, so replaying the change log still gives the mirror and the history ends the version that had the value at the moment the column went. Rows that differ only in that column are not rewritten in the mirror. Postgres drops what is on the column with it without a word. A guarantee a consumer gave on it, a unique index, a unique, check, exclusion or foreign key constraint, also over several columns, stops the run instead, named in its reason with the way out of a view in the way (`column city is gone from the source and would leave the mirror raw_erp.customers, but Postgres would drop constraint city_check on table raw_erp.customers with it without a word: change or drop that, and the next run goes on`); every one is named once, in the one stop. Its indexes, its statistics objects, its comment and the grants on it go with it, and the columns table notes them. A column of a key is a changed key, below. A column that is only missing from one file, one page or one run of a file or REST table is empty there and never goes, when the change log has it: the change log says whether the column is the source's. So a column that a file's header lost for good stays in the mirror, empty. To be rid of it, drop it from the mirror after a run has emptied it ([What a person does by hand](#what-a-person-does-by-hand)).

**A column comes back.** In the family of its old type it continues its column in the change log, and `columns__history` shows the gap. In another family it begins a new column: the change log's old column is renamed `<name>__<run>` (a retired column), keeps its values and is no longer read, and the new one takes the name. The change log says it of itself, in a comment on the retired column (`{"retired": "city"}`), and a run knows a retired column by that comment, never by its name: a source column `x__2024` goes and comes back like any other.

**A type.** One test for every family: a staged value fits when it passes into the target's type and back unchanged. A column of the mirror's family keeps the mirror's type while every value fits, whatever type the source declares, so a view on the mirror does not stop a table that loads fine. When a value does not fit, mirror and change log are altered to the type that holds both (`integer` to `bigint`; more digits in a `numeric`, an integer counting as 5, 10 or 19 digits before the point; `real` and `double precision` to `double precision`; `date` and `timestamp` to `timestamp`; of a length or a precision the larger, `varchar(10)` for `varchar(5)` and `varchar(10)`, and where one of the two has none the type without it, `timestamptz` for `timestamptz(0)` and `timestamptz`). A source that narrows a type changes nothing in the target. An array is a family of its own for each type of its elements: `integer[]` to `numeric[]` goes and comes back like a type of another family (the old values under `<name>__<run>`), since Postgres compares no two arrays of different element types, so a kept `integer[]` could not be compared with the `numeric[]` the source delivers. A column widened to plain `numeric` keeps the values it has; the `postgres` connector delivers a `numeric` as its text, so `3.00` stays `3.00`, while another connector's `decimal256` arrives without trailing zeros, `3.00` as `3`, an equal value. A column of another family goes and comes back in the same run, with one exception (decision 54, item 9): a `text` or `text[]` column of the mirror, from a source with a catalog of its own (a database, not a file or REST), takes the source's type in place, as a widening does, with and without a change log, where that type, without `[]`, is one whose text reads the same under any setting of the target, `numeric` with or without its precision and scale, `inet`, `cidr`, `macaddr`, `macaddr8`, `bit varying`, `time with time zone`, `tsvector`, `tsquery`, `pg_lsn`, `xid8`, `int4range`, `int8range`, `numrange` or their multiranges, or `daterange`, `tsrange`, `tstzrange` or their multiranges where every moment in the text is written in ISO (`2024-01-01`, `2024-01-01 10:00:00+05:30`), which every `DateStyle` reads alike, and with its offset where it has a time zone, so that `TimeZone` does not read it either, and where every value of mirror and change log casts to it unchanged: not a value a `numeric(p,s)` would round, nor, in a key column or one a unique index holds unique by itself (one column, no expression, no condition), two values that would become one (`'10.0.0.1'` and `'10.0.0.1/32'` as `inet`). It serves a mirror loaded before 0.10.0, which got `text` where the `postgres` connector now delivers `inet`, `numeric[]` or a range, and `integer[]` where it delivers an `oid[]` as `bigint[]` (a `regproc[]` up to 0.10.0 too), which takes `bigint[]` the same way. The change log's old values are then shown in the new type, and only a row whose value differs from the source's gets a `U` (an array that arrived flattened). A date, a time, a timestamp, an interval, a range over them in another form than ISO (as before 0.9.1, in the source role's `DateStyle`) and every other type go and come back, since the target would read the text by its own `DateStyle` or otherwise than the source wrote it (`'03/04/2020'` as another day, `'007'` as `7`), and so does a value that does not cast unchanged; a column that goes and comes stops where a consumer's guarantee is on it, as one that is gone (above), so the unique index under which two values would become one is named. A consumer's object that the new type breaks stops the run and is named, as for a widening: a view on the column (`"raw_shop"."hosts" would be given the source's type, which each of its values casts to, column ip to inet, but view public.v depends on column ip of table raw_shop.hosts`), and an index on an expression, with a condition or an operator class of text (`text_pattern_ops`), a check, an exclusion or a foreign key constraint whose function or operator the new type lacks, or a unique index or constraint that values the new type makes one would break, one on an expression, over several columns or with a condition, or an exclusion constraint (`but index raw_shop.hosts_lower_idx depends on column ip of table raw_shop.hosts`); every one of them is named in the one stop, whichever Postgres refuses first; its grants, its plain indexes and its unique constraints over that column alone stay. The widening can rewrite mirror and change log under an exclusive lock; a worker ends a run that exceeds `max_seconds` meanwhile, and the reason says so (`ended after max_seconds = 3600 while widening "raw_shop"."items", column amount to numeric(12,4); raise max_seconds once, until a run has widened it`). The same holds for the other steps of a change that read or write every row: the rows of the change log for a column that goes (`while writing a row of the change log for every row of raw_shop.items that had a value in note; raise max_seconds once, until a run has written them`), a mirror replaced under another key, and the proof of a rename.

A file's types are what the file brings: text for CSV and Excel, `jsonb` for JSON, its own for Parquet, except the columns the table names under `columns`. Where the definition names the columns it is the catalog: a type under `columns` that changes to another family goes and comes back like any column, a first type given to a CSV column that was loaded as `text` too, and a column taken out of a REST table's `columns` leaves the mirror as a column a database source drops; all recorded with `by = definition`. A pin taken out of a CSV, Excel or JSON column is a change of type by the definition too: the column goes back to `text` or `jsonb` the same way. A type that a Parquet file brings itself in another family stops instead, since a Parquet file's own types can change from one file to the next: pin it under `columns`. The run keeps no memory of an earlier pin, so a pin taken out of a Parquet column stops the same, and there the way out is to drop the column. A field named under `columns` and missing from the data is empty and never goes.

**A key.** The key of the definition is compared with the primary key of the mirror as a set, after renames: the same columns in another order are the same key. A first key (a table that had none), another key and a key taken away without a change log replace the mirror as a whole under the new primary key. A change log that exists gets a `D` for every old row and an `I` for every new one with the moment of the run, and its history view reads each stretch by its own key ([History](target.md#history)). A table without a change log begins with every row, as before. A primary key that a person changed by hand while the definition stayed is put back, and the columns table records it as `by = hand`; one a person changed to the definition's new key before a run did, or to a third key while the definition changed it, is changed as the definition would, from the key the columns table recorded, with a stretch of its own, since the change log is written under that key. A key column is widened like any column.

Which of the two it is, a person or the definition, the run reads from the key the columns table recorded for the table. On the first run after the upgrade from 0.4.1 there is no record, and the program before refused every run under a primary key other than the definition's, so the table's last successful run loaded under the definition's key of its day. Where the whole definition is the same now, every other table's too (`definition` in `_rowvioli.runs`), a person changed the primary key. Otherwise the change log tells, which was written under one of the two keys only: under the other a key value has two rows at one moment, an `I` while it lives, or a `U` or `D` while it does not. Where neither tells, as for a change log that holds only its first rows, the run stops and gives the two comments on `_op` that settle it, one for each cause; the program never guesses what identifies a row. A primary key that is the definition's is read the same way where the definition changed: a change log that does not fit it was written under the key the table had before, and a person changed the primary key by hand before a run changed it, so the run stops and asks for the comment on `_op` with that key, after which it changes the key as the definition says; so does a change log that fits neither the definition's key nor a primary key a person changed to a third.

**A rename.** One column gone and one come in the same run, of one family, is a rename in mirror and change log when the data prove it or the table says so, and no row is written. The proof is one query over the mirror's old column and the staged new one, joined by the key, over the rows whose other columns are unchanged: every such row must be equal, there must be at least 20 such rows holding at least 5 different values, the gone column must have exactly one candidate and the new one exactly one, and the new name must not be in the change log. Nothing is proven for a table without a key or a change log, for a file or REST source, where the key changes, or where a key column is of another family; a flag, a small table and two candidates are not proven, and what is not proven is a column that goes and one that comes. A column renamed and retyped within its family is a rename, and its type is fitted to the old column. The columns table gets a `D` of the old name and an `I` of the new one with `was`, and for a proof the note `proven by the data: 20 rows unchanged otherwise, 20 of them equal, 5 distinct values`. A consumer's view on the renamed column keeps working under its own column name. A rename where the data cannot prove it is stated in the definition with [`renamed`](definition.md); it acts when the old column is gone and the new has come, and does nothing while the source still delivers the old one.

Two columns that swap names, or a name reused in the run its column was renamed, are seen by nobody: every row of the two is a `U`. Where a column is renamed and a new one takes its old name in the same run the data do not prove either.

**A consumer's object** that depends on a column, a type or the key that would change stops the run. Postgres refuses, nothing is published, and the reason says which column would have changed and then Postgres's own detail, which names the object:

```
column city is gone from the source and would leave the mirror raw_erp.customers, but view reporting.by_city depends on column city of table raw_erp.customers: change or drop that, and the next run goes on
```

The same holds for a foreign key, or a view that depends on the primary key (one that groups by the key and reads other columns), when the key changes; a view that only reads the key columns does not stop it: `the key of raw_erp.customers would change from (customer_no) to (customer_no, name), but ...`. A view on a history view stops a change of any column of its table, also of one the view does not read, since the history view is dropped and created again: `the columns of raw_erp.customers change, but view public.names depends on view raw_erp.customers__history: change or drop that, and the next run goes on`. A consumer who wants to be asked before a column changes builds a view on it. The reason names every object in the way of the run's changes at once, with the views on those views, layer by layer, and a materialized view as a view, joined by `; and ` where several changes are stopped: `the columns of raw_erp.customers change, but view public.v1 depends on view raw_erp.customers__history; view public.v2 depends on view public.v1; and column city is gone from the source and would leave the mirror raw_erp.customers, but materialized view public.m depends on column city of table raw_erp.customers: change or drop that, and the next run goes on`. A widened type is stopped by a view, a rule, a trigger that names the column, a policy, a publication or a generated column on it; Postgres names the first of them, and the reason names all of them from the catalogue: `"raw_erp"."prices" would be widened for values of the source, column price to numeric(14,4), but policy p on table raw_erp.prices depends on column price of table raw_erp.prices; view public.w depends on column price of table raw_erp.prices: change or drop that, and the next run goes on`. One round of work clears the way. The run goes on once the objects are changed or dropped. Every object is named with its schema, also one in `public`. A drop locks what depends on what it drops before Postgres refuses it, so a consumer reading such a view while the run holds the mirror would deadlock with the run; the run asks for that lock without waiting, and the catalogue, which takes no lock, names what depends on the change: `column city is gone from the source and would leave the mirror raw_erp.customers, but view public.cities depends on column city of table raw_erp.customers, in use, so the run did not wait for it: change or drop that, and the next run goes on`. Where the catalogue finds nothing, the reason says `an object that depends on it was in use, so Postgres did not name it; the next run does`. If a consumer holds a lock on the mirror, its change log or its history view while the run tries to change them, the run asks without waiting for up to ten seconds and fails with `raw_erp.customers, its change log or its history view stayed in use for 10 s, so its columns could not change; the next run tries again`.

### The stops

Every stop gives its reason in the status view and says the way out. For `raw_erp.customers` and a column `city`:

| Reason | What it means and the way out |
|---|---|
| `column city is missing in the source, and no change log keeps its values, so a person drops it: ALTER TABLE "raw_erp"."customers" DROP COLUMN "city"` | A column is gone from a table without a change log (also a file or REST table without one, where a column missing from the data stops again). Drop it as said, after copying its values into a table of your own if they are to be kept; the next run is `ok`. Where an index, a constraint or a grant of a consumer's is on the column, the reason names it, since the drop takes it along (`; dropping column city drops index raw_erp.city_idx, the grant of SELECT to reporting too`). A table with a change log drops it by itself. |
| `raw_erp.customers exists and rowvioli has not published it, which takes such a table over only where its columns, their types and its primary key are those of the source and no table inherits from it, and changes none of them; here column balance is not in the source, column city of the source, text, is not in it, column name is integer there and text in the source: make them the source's, or give the table another target_table` | The target names a table that no run has published: no run loaded it under this name, no change log is beside it and the record of the columns does not know it. It may be a consumer's, named by mistake in `target_table`. A run never drops, adds, renames or retypes a column of it, nor changes its primary key: every difference is named, a column only the table has, one only the source has, one of another family (`is integer there and text in the source`), one whose type a value of the source does not fit (`is integer there, which a value of the source's bigint does not fit`), and a primary key that is not the table's key (`its primary key is none, the table's key (customer_no)`). Where the table is the right one, make its columns the source's; else give the table another `target_table`. A table whose columns are the source's is taken over, and its rows change only where a change log keeps them: with one, the change log begins with the table as the run found it and the first run brings the rows to the source's state; without one, the stop below. |
| `raw_erp.customers is a partitioned table, where the mirror is to be a table of its own, which rowvioli creates or takes over: give the table another target_table` | At the mirror's name lies a relation that is no ordinary table: a view, a materialized view, a partitioned table, a foreign table, a sequence. (A partition of a partitioned table holds its own rows and is a mirror as any table, also one a consumer attaches the mirror to.) No run could keep it the source's: the rows of a view are another table's, those of a partitioned table its partitions'. Give the table another `target_table`. Every run stops so, before it reads the source. |
| `raw_erp.customers exists, rowvioli has not published it and it holds 15 rows, of which 87 % would be deleted, more than max_delete_share = 0.5 allows: check that target_table names the table meant; if so, max_delete_share = 1.0 on the table lets one run through` | The limit on deletions, for a table taken over: its first run would delete more of it than the share allows. A `target_table` mistyped onto another table of the same columns looks so; check it before raising the share. |
| `the trigger keep on the mirror raw_erp.customers kept 1 of 1 rows from being deleted, so the mirror would differ from the source; nothing was published: drop it or disable it, and the next run goes on: ALTER TABLE "raw_erp"."customers" DISABLE TRIGGER "keep"` | A consumer's `BEFORE` trigger on the mirror returns `NULL`, so a statement of the run changed fewer rows than it compared. The run publishes nothing. Drop the trigger, or disable it ([Target](target.md#target-schema)). A trigger that changes a value, or gives an updated row its old values back, is not caught. |
| `row level security is active on raw_erp.customers for the worker's role etl, which sees only the rows its policies let through, so a run would write again what it does not see; the program cannot tell a policy that lets every row through: drop it, or let the role through, and the next run goes on: ALTER TABLE "raw_erp"."customers" NO FORCE ROW LEVEL SECURITY, or ALTER ROLE "etl" BYPASSRLS, by a superuser` | Row level security on the mirror or its change log is active for the worker's role, which sees only the rows its policies let through. Every run stops so, before it reads the source, also under a policy that lets every row through. Not for the table's owner without `FORCE`, a superuser or a role with `BYPASSRLS`. Where another role owns the table, the only way out offered is `ALTER ROLE … BYPASSRLS`, by a superuser. |
| `raw_erp.customers is a partition of public.all_customers, which gives it its columns and its key, and this run would change them: detach it, and the next run goes on: ALTER TABLE public.all_customers DETACH PARTITION "raw_erp"."customers"` | The source added, dropped or changed a column of a mirror that a consumer attached as a partition, whose columns only its parent can change, or the table takes another key where the mirror's is the parent's too. |
| `raw_erp.customers has the rule keep, which does something instead of what a run writes into it, so the mirror would differ from the source: drop it, and the next run goes on: DROP RULE "keep" ON "raw_erp"."customers"` | A consumer's rule `DO INSTEAD` on the mirror for `INSERT`, `UPDATE` or `DELETE`, also one with a condition, or on the change log for `INSERT` (`raw_erp.customers__log has the rule keep, … so the change log would lose the rows of every run`). A disabled rule stops nothing. Postgres reports the count of what the rule did, so no count could tell. Every run stops so, before it reads the source. |
| `raw_erp.customers exists and rowvioli has not published it, and without a change log its first run would lose rows it changes: 11 of its rows the source lacks and 5 differ from the source's; max_delete_share = 1.0 on the table lets one run through, or give the table another target_table` | A table taken over as above, with `log = false` or without a key, whose first run would delete or overwrite a row. Nothing is written. Where the table is the right one and its rows may go, `max_delete_share = 1.0` on the table lets the run through (take it out again after); else give the table another `target_table`. A table as the source has it, or one the run only adds to, loads without the stop. |
| `the mirror raw_erp.customers holds rows of one value of its key ("customer_no") more than once, which rowvioli did not write, added while its primary key was changed by hand: delete the copies, and the next run puts the primary key back: DELETE FROM ...` | A person dropped the mirror's primary key, or changed it, and something wrote rows into the mirror meanwhile (a restore appended to it). The run puts the primary key back and cannot while a key value has two rows. The statement keeps the first row of each value; the next run compares it with the source and corrects it. |
| `raw_erp.customers, raw_erp.customers__log and raw_erp.customers__history belong to etl_old, whose member the worker's role etl is not, and a run needs the rights of their owner: the mirror, its change log and its history view must belong to the worker's role, or to one it is a member of: ALTER TABLE "raw_erp"."customers" OWNER TO "etl"; ...` | Another role made the mirror, and the worker's role lacks a right a run needs on it or its change log (to read and write their rows), or the run changes their columns, which only their owner may. Give them to the worker's role as said, or make it a member of their owner. |
| `column amount has changed its type from text to numeric, and no change log keeps its values, so a person drops it and the next run adds it anew: ALTER TABLE ... DROP COLUMN "amount"` | A type of another family in a table without a change log. Drop the column as said; to keep its values, copy them into a table of your own first. Every such column of the table is named in the one reason, and every column missing in the source with it, with one statement that drops them all (`column city is missing in the source, column amount has changed its type from text to numeric, column paid_on has changed its type from text to date, and no change log keeps their values, so a person drops them and the next run adds those whose type changed anew: ALTER TABLE ... DROP COLUMN "city", DROP COLUMN "amount", DROP COLUMN "paid_on"`). |
| `column amount has changed its type from text to bigint; a source without a catalog guesses its types, so pin it under columns in the table's definition; where its pin was taken out, a person drops it and the next run adds it anew: ALTER TABLE ... DROP COLUMN "amount"` | A Parquet file brings a column in another family than before, and the column is not pinned under `columns`. Pin the type, and the next run goes and comes by the definition. Where a pin was just taken out, drop the column as said instead. |
| `column id has changed its type from integer to text, a type of another family in the key, so a row before cannot be told from one after: give the table another target_table, which begins a new mirror` | A key column changes its family. The old rows cannot be told from the new ones. A text key column that would take the source's type in place stops alike where its values do not all cast unchanged, and the reason says so (`whose values do not all cast to it unchanged (two would become one, ...)`). |
| `column memo of the mirror is not in the change log, so it is not known to be from the source; drop it from the mirror, after copying its values into a table of your own if they are to be kept: CREATE TABLE <a table of yours> AS SELECT "customer_no", "memo" FROM "raw_erp"."customers"; ALTER TABLE "raw_erp"."customers" DROP COLUMN "memo"` | A column that a person added to the mirror, or dropped from the change log, while the source does not deliver it. A run never drops or writes it. Copy its values if they are to be kept, and drop it. Adding it to the change log is no way out: the next run would take it out of the mirror as a column gone from the source, and its values with it. |
| `column city of the mirror is not in the change log, so it is not known to be from the source; the source brings a column city, which a run would write into: drop it from the mirror, after copying its values into a table of your own if they are to be kept: CREATE TABLE <a table of yours> AS SELECT "customer_no", "city" FROM "raw_erp"."customers"; ALTER TABLE "raw_erp"."customers" DROP COLUMN "city"` | The same while the source delivers a column of that name, in any family: a person's own column, or one a person dropped from the change log. Renaming it does not help, since the renamed column stops the same. After the drop the next run brings the source's column. A table without a change log cannot tell: it stops with `is missing in the source` while the source lacks the column, and loads the source's values into it once the source brings it. |
| `column amount of the mirror has the type text, of another family than the integer it has in the change log, and a run does not change it back; drop it from the mirror and the next run brings it again: ALTER TABLE ... DROP COLUMN "amount"` | A person changed the mirror's type to another family, also where the source changed its type too. The drop works whatever values were written into the column; putting the type back fails when one does not cast. |
| `column city__812 of the source has the name under which the change log keeps the old values of city: rename that column of the change log and drop its history view, which the next run creates again: ALTER TABLE "raw_erp"."customers__log" RENAME COLUMN "city__812" TO <another name>; DROP VIEW "raw_erp"."customers__history"` | The source delivers a column with the name of a retired column, which the change log's comment on that column says (`{"retired": "city"}`). Rename the one in the change log as said; the comment goes with it. |
| `the comment on column city__812 of the change log raw_erp.customers__log, which says that it keeps the old values of city, is missing or unreadable: put it back, COMMENT ON COLUMN "raw_erp"."customers__log"."city__812" IS '{"retired": "city"}'` | A person dropped or changed the comment the run wrote on a retired column. Run the statement; the text is the note the columns table holds for that column. |
| `column city of the change log is to keep its old values under city__812, a name that is taken: a later run keeps them under its own number, nothing is to be done` | A column of another family has to retire the old one, and the source has a column of that name. The next run has another number and retires it by itself, or, where the source has that name too, the first run after it whose name is free. |
| `the change log is to keep the old values of <city…> under <city…>__812, names longer than 63 bytes, the most Postgres keeps of a name: give each the same shorter name in mirror, change log and history view, and the next run lets it go as a column gone from the source, in one step: ALTER TABLE "raw_erp"."customers" RENAME COLUMN "<city…>" TO <a shorter name>; ALTER TABLE "raw_erp"."customers__log" RENAME COLUMN ...; ALTER VIEW "raw_erp"."customers__history" RENAME COLUMN ...` | A column of another family has to retire the old one, and its new name is too long. The reason names every such column of the run, with the statements for each (the mirror's only where the mirror still has the column). Run them with one shorter name per column: the next run lets the renamed column go, its values staying in the change log, and adds the source's column. |
| `column city is renamed town in the table's definition, but text and integer are types of two families, so their values are not the same: take town out of renamed` | A stated rename across two families. |
| `column city is renamed town in the table's definition, but the change log has a column town already: rename that column of the change log and drop its history view, which the next run creates again: ...` | A stated rename onto a name the change log has. A name of the change log's own (`_op`, `_run`, `_loaded_at`) stops with `is a name of the change log or the history view` instead, and `apply` refuses it in `renamed`. |
| `the comment on column _op of the change log raw_erp.customers__log, which says the keys it was written under, is missing or unreadable, and the key has changed: put it back, COMMENT ON COLUMN "raw_erp"."customers__log"._op IS '...'` | The comment is gone after a change of key, or a person changed it into something the program did not write: a key that is no list, a `from` that is no moment, a column the change log does not have. The reason holds the text to put back. The same with `names (city) last, where the change log is written under (customer_no)` for a comment whose last key is another than the one the change log is written under, with or without a change of key; the reason names the two causes, a comment changed, or the mirror's primary key changed by hand to the definition's new key before a run changed it. The second stops only where the columns table has no key recorded under the target name (a mirror renamed by hand in the same breath); elsewhere the run changes the key as the definition would ([Columns](#columns)). There the reason gives the statement that puts the old primary key back (`ALTER TABLE "raw_erp"."customers" DROP CONSTRAINT "<its name>", ADD PRIMARY KEY ("<the old key>")`), after which the run changes the key as the definition says; where the comment is not the one the program wrote, it gives both statements, the comment's and the primary key's, for the one that was changed, and the comment's only where the columns log noted the keys. |
| `key column customer_no is missing in the mirror raw_erp.customers, dropped by hand, so its rows cannot be told apart: give the table another target_table, which begins a new mirror` | A person dropped a column of the key from the mirror, and with it Postgres dropped the primary key. The run compares by the key, and in the run that changes the key writes the old rows' `D` by the old one, so it cannot go on. Another `target_table` begins a new mirror and change log; the old ones, with their history, stay until a person drops them. |
| `the primary key of raw_erp.customers is (customer_no, name), the definition's key is (customer_no), and nothing in the target tells which of them the change log raw_erp.customers__log was written under: say it, COMMENT ON COLUMN "raw_erp"."customers__log"._op IS '[{"key": ["customer_no"]}]' where a person changed the primary key, which the next run puts back, or COMMENT ON COLUMN "raw_erp"."customers__log"._op IS '[{"key": ["customer_no", "name"]}]' where the definition changed the key` | The first run after the upgrade from 0.4.1 meets a primary key other than the definition's and cannot tell who changed it ([Columns](#columns)). Run the statement for the cause; the next run puts the primary key back, or takes the definition's key and keeps the history. |
| `the change log raw_erp.customers__log was not written under (name), the key of the definition and of the mirror's primary key, as after a primary key changed by hand before a run changed it, or rows of the mirror deleted by hand: say the key it was written under, every column of the key the table had when its change log was written, by the names the change log has, and the next run changes the key as the definition says: COMMENT ON COLUMN "raw_erp"."customers__log"._op IS '[{"key": ["<each column of that key>"]}]'` | The first run after the upgrade from 0.4.1, under a changed definition, meets a primary key that is the definition's, but the change log has two rows of one key value at one moment under it ([Columns](#columns)). Put the key the table had then into the comment (the same key, where only rows were deleted by hand), one name per column; the next run changes the key as the definition says and keeps the history. The same way out where the primary key is a third one and the change log fits neither: `the primary key of raw_erp.customers is (city), the definition's key is (name), and the change log raw_erp.customers__log was written under neither, so ...`. A comment that names only some columns of that key is no key the change log was written under, since its first fill has several rows of one value of them at one moment, and the run stops again with the same way out: `the comment on column _op of the change log raw_erp.customers__log names (customer_no) last, but the change log has several rows of one value of it at one moment, so it was not written under it: ...`. |
| `raw_erp.customers__log is not rowvioli's change log (a table with the columns _run, _op and _loaded_at), so the run leaves it alone: rename it, or give the table another target_table` (or `__history is not rowvioli's history view (a view with the columns _valid_from and _valid_to)`) | A table or view of a person's has the name the change log or the history view of this table would have, typically where the program moves onto existing tables. The run checks it before anything else and touches neither it nor the mirror. Rename your object, or give the table another `target_table`. A history view's name counts only for a table with a key and a change log; beside one without, an object of yours under it is left alone. |
| `the change log raw_erp.customers__log exists and this run would not write to it (log = false or no key): drop it with its history view (DROP TABLE "raw_erp"."customers__log" CASCADE), or rename both with the mirror` (or `and its mirror is missing`) | The change log would no longer be complete. See below. Where the mirror has a column the source no longer has, or has in another family, the reason adds its drop (`, and with it the columns of the mirror the source no longer has, whose values are nowhere else then (ALTER TABLE ... DROP COLUMN ...)`), which a table without a change log would stop at next. |
| `the mirror of raw_erp.customers was changed or rewritten while this run compared; nothing was published, the next run compares again` | A table without a key: a row the run was about to delete was moved (`VACUUM FULL`, a rewrite by `ALTER TABLE`) or removed from the mirror between the comparison and the transaction. Nothing is to be done; the next run compares again and succeeds. |
| `column amount cannot be added to "raw_erp"."customers": Postgres counts the columns once dropped from a table towards its 1600; rewrite the table to free them, by dump and restore` | A table has used up Postgres's 1600 columns with dropped ones. |
| `column <a name of 64 bytes> of the source is longer than 63 bytes, the most Postgres keeps of a name: give it a shorter name in the source` | Postgres keeps the first 63 bytes of a name and would cut the rest. The run stops before anything is written. A name of 63 bytes loads whole; bytes count, not characters, so `ä` counts two. |
| `columns <name>y and <name>z of the source are equal in their first 63 bytes, the most Postgres keeps of a name: give them names in the source that differ there` | Two names that Postgres would cut to one. |
| `a.csv: column amount is not integer in every row; change the value in the file, or its type under columns` | A type under `columns` that a value of the file does not take, also a first type for a CSV column. The reason names the table, the column and the type, and never the value. A REST table says the same with `the source` for the file (`readings: column temp is not float8 in every row; change the value at the source, or its type under columns`). |
| `function guard() raised an error (SQLSTATE P0001) in the target; its message may hold a row's values, so it is left out here: the target's server log has it` | An error was raised under a consumer's code, here a trigger on the mirror, by the code (`RAISE`, `ASSERT`, `plpy.error`) or by Postgres inside it (`relation "Anna" does not exist` of an `EXECUTE`), in whatever language; `in the source, reading public.checked` for a function a source view calls. Its message may quote the row, so the reason never shows it. Read it in the server's log, and change the row or the code. Postgres's own messages of a violated constraint, such as `new row for relation "customers" violates check constraint "c"`, are shown as they are, but not from inside a function, whose code may copy their words. |
| `an object the statement reading public.customers2 names does not exist (SQLSTATE 42P01): the table itself, a column, or one a view of it reads; rowvioli list erp shows the tables, and a table renamed or moved in the source keeps its mirror and history when the definition names it anew and keeps its target_table` | The source has no object of a name the statement names (SQLSTATE 42P01, 42703, 42704, 42883, ODBC's 42S02 and 42S22): a misspelt or renamed table, which `apply` cannot know, or an object a view of it reads. The program says it in its own words, since the database's message may name a row's value (`relation "Anna" does not exist` of `::regclass`). `rowvioli list` shows the tables. A table renamed or moved in the source is named anew in the definition; with its `target_table` kept, the next run loads the same mirror and its history goes on. Raised under a consumer's function, it is withheld like any message of a function. |
| `a statement raised an error (SQLSTATE 22P02) in the source, reading public.orders; its message may hold a row's values, so it is left out here: the source's server log or a trace has it` | The source or the target raised an error whose SQLSTATE does not say that its message holds names alone (decision 54, item 8), through ADBC or ODBC alike: a value that does not convert (`invalid input syntax for type integer: "…"` of a cast in a source view, `date field value out of range: 2000-13-01` of a check constraint), every SQLSTATE not on the program's list of codes whose messages name objects alone, since a cast of a row's value or a function given one can write it (`relation "Anna" does not exist` of `::regclass`; `syntax error in tsquery: "…"` of `to_tsquery`; `could not open file "…"` of `pg_read_file`), a consumer's function in C or in a language that names no frame, or a driver's error of a code the program does not know (an ODBC driver's `HY000`). `in the target` for the target. Read it in the server's log. A lost connection, a refused login, a missing right (also SQL Server's: 42000 with native error 229 or 230, and Informix's: 42000 with native error -272, told by the driver's native error since 42000 is their catch-all), a full disk, an object in use, a deadlock, a cancel and a violated constraint keep their messages (SQLSTATE 08000, 08001, 08003, 08004, 08006, 08P01, 08S01, 28000, 28P01, 25006, 2BP01, 40001, 40P01, 42501, 53000, 53100, 53200, 53300, 53400, 55006, 55P03, 57014, 57P01 to 57P05, an ODBC driver's failure to connect whatever its SQLSTATE, and 23 in the words of a constraint, also of one a widening or a new primary key checks again: `check constraint "c" of relation "prices" is violated by some row`). |

The rest of the stops are not about columns: `a key column of ("customer_no") is null in a row of the source: give it a value there, or give the table a key whose columns always have one` (for a file or REST table: `... or missing from its data, where it may be named otherwise, also in case: ...`), `a key combination of ("customer_no") occurs twice in the source: make it unique there, or give the table a key that identifies a row`, `table dbo.Customers has no column customer_no, which the key names: give the table a key of the columns it has: ...` (with a change log, another key keeps the history), `column _op is a name of the change log or the history view, so a table with a key cannot have it; _op cannot be freed: read the source through a view of it that names that column otherwise` (`log = false frees it` for the other names), the safety limits and the target name, and `canceling statement due to statement timeout: the statement_timeout of the role in the target ended it; to let a run take longer, ALTER ROLE <its role> IN DATABASE <its database> SET statement_timeout = 0` (`in the source` for the source's), since a run's statements may take minutes and `max_seconds` is the bound a run has. A name in a reason that holds a line break or another control character is written with `?` for it, as the messages a command stops with are, and in a statement the reason gives as the way out with Unicode escapes (`DROP COLUMN U&"a\000Ab"`), so that it works when pasted.

### What a person does by hand

What a run does by itself is above. What is left for a person are the failures about a change log, a changed name, a table without a change log, and a column or type changed by hand, here for `raw_erp.customers`.

**The target name changed** (`apply` said so), and mirror and history should come along. Rename the three before the next run, here to `clients`:

```sql
ALTER TABLE raw_erp.customers RENAME TO clients;
ALTER TABLE raw_erp.customers__log RENAME TO clients__log;
ALTER VIEW raw_erp.customers__history RENAME TO clients__history;
```

A changed `target_schema` moves them instead, here to `hr`, with `ALTER TABLE raw_erp.customers SET SCHEMA hr;`, the same for `customers__log`, and `ALTER VIEW raw_erp.customers__history SET SCHEMA hr;`. Both change: move, then rename. The columns table follows a mirror renamed by hand: the next run closes the old name's rows and enters the columns under the new one with `by = found`.

Left alone, the old three stay where they are, and the next run builds a mirror under the new name with every row as `I`.

**`log = false` was set, the key was taken away, or the mirror was dropped.** The change log would no longer be complete. Drop it, and its view goes with it:

```sql
DROP TABLE raw_erp.customers__log CASCADE;
```

After a key taken away the mirror stays: the next run replaces its rows as a whole and drops its primary key, and a new change log is not begun. To keep the old history instead, rename mirror, change log and history view as above. A changed key needs none of this: the run keeps the history.

**A name with a control character from an older version.** A target may hold a table whose name has one (such a name is refused now). Give the table a clean `target_table` and run `apply`: it prints the change with `?` for the character, and the next run builds the new tables. The old tables stay, and their name cannot be typed. Find it with `\dt` in `psql`, which shows the character as `\x1B`, and write it as an identifier with Unicode escapes with the character as `\001B` (a backslash in the name is doubled). Drop the mirror and its change log, and the history view goes with the log:

```sql
DROP TABLE raw_erp.U&"c\001B[31mred" CASCADE;
DROP TABLE raw_erp.U&"c\001B[31mred__log" CASCADE;
```

**A column was dropped in the source of a table without a change log**, here `city`. The run fails with `column city is missing in the source, and no change log keeps its values, so a person drops it: ALTER TABLE "raw_erp"."customers" DROP COLUMN "city"` and keeps failing until the column is dropped, since its values would be nowhere else:

```sql
ALTER TABLE raw_erp.customers DROP COLUMN city;
```

A view of a consumer's own that reads `city` makes the `DROP` fail; drop that view first and create it again afterwards. A table with a change log does this by itself, and keeps the values of `city` in its change log and history.

**A column's type was tightened after the first load of a table without a change log**, for example `columns = { amount = "decimal(10,2)" }` for a CSV column that arrived as text. The run fails and names the column and the way out:

```
2026-11-12 14:03:05 ✘ raw_shop.items failed      0.1s  column amount has changed its type from text to numeric(10,2), and no change log keeps its values, so a person drops it and the next run adds it anew: ALTER TABLE "raw_shop"."items" DROP COLUMN "amount"
```

Drop the column, and the next run adds it with the new type; its values come from the source again. A table with a change log goes and comes back by itself: the old values stay in the change log under `amount__<run>`.

**A table that was stuck before this version**, on `is missing in the source` or `has changed its type`, resolves with its first run if it has a change log, also a mirror with a `json` column from before json arrived as `jsonb`. A table without one stops as above, with its way out.

**A column or a type changed by hand in the mirror.** A column a person adds to the mirror is never dropped or written: the run stops with `is not in the change log` until the column is dropped, after its values are copied into a table of one's own if they are to be kept. A rename is no way out: the renamed column stops the same. A type widened by hand in the mirror, within its family, is followed in the change log by the next run, as a change of columns: under the lock that does not wait, and stopped by a consumer's view on the history view like any other change, and by one on the change log's column with its cause: `"raw_erp"."prices__log" would be widened to follow the mirror, which a person widened, column amount to numeric(12,2), but ...`. A type changed by hand to another family stops the run, as in the table above, and the way out is to drop the column. A column a person drops from the mirror is closed by the next run, whether the source drops it too or keeps it: a `U` in the change log for every row whose last version differs from the mirror after the run, so that the history view ends the old value, and `columns__log` records the drop `by = hand`. What the source still delivers comes back as a column that comes back, in its family into its log column, in another family as a new one beside the retired old values; this is the way out of a type changed by hand. The run knows such a column by the columns table, which recorded it in the mirror; on a table without a record (last loaded before version 4) its first run looks at every column of the change log, in one pass over the change log, and closes a value that differs from the mirror's, which 0.4.1 left current where a person dropped a column the source kept.

**A change log that was changed by hand.** A column a person drops from the change log while the mirror keeps it cannot be told from a person's own column: the next run stops with `is not in the change log`, and the way out is the same, the drop from the mirror. The next run records it `by = hand`. Its values in the change log are gone.

**A column gone for good from the files of a table with a change log**, here `note`. It stays in the mirror, empty, since a file that lacks a column is no proof that the source dropped it. (A REST table's columns are those under `columns`: take it out there, and the next run lets it go by itself.) Once a run has emptied it, drop it from the mirror:

```sql
ALTER TABLE "raw_files"."orders" DROP COLUMN "note";
```

Its values stay in the change log and the history view, the run that emptied it ended their versions, and the columns table records the drop `by = hand` with the next run. A later run does not bring it back while no file has it. A table without a change log stops at such a column and says the same statement.

**A table of one's own that inherits from a mirror or a change log** (`CREATE TABLE ... () INHERITS (...)`) keeps its rows. (A table found at the mirror's name, which rowvioli has not published, is not taken over while another inherits from it: its children's rows show in a read of it, and a run would neither compare nor log them.) A run reads, compares, counts and deletes only the rows of the mirror itself, and the history view reads only those of the change log (`ONLY`), so the child's rows are never `D` rows and never count towards `max_delete_share`. A new column, a column that leaves the mirror, a rename, a widening and a key column freed of `NOT NULL` reach the child too: Postgres alters a child with its parent. The lock a run takes before it changes columns takes the child too, so a long read of the child holds a change of columns off for up to ten seconds as a read of the mirror does; a new primary key is the mirror's alone. A child that the worker's role does not own, nor a role it is a member of, stops every change of columns with Postgres's `must be owner of table vip`, followed by the way out: `the worker's role must own it, or be a member of the role that owns it, to change its columns with the mirror's (ALTER TABLE <it> OWNER TO "etl")`, with the worker's role, quoted. A history view built before this version reads the child of a change log until a run builds the view anew.

## Workers

A worker is stateless. It brings three things: its connectors, the address of the target and a key to decrypt connections. Everything else comes from the target. Scaling means starting another worker, and a crash loses nothing because nothing was kept in the worker.

```mermaid
sequenceDiagram
    participant P as Target Postgres
    participant A as Worker A
    participant B as Worker B
    participant C as Worker C

    Note over P: customers, orders, order_lines and suppliers are due
    par
        A->>P: customers: claim, load, COMMIT
    and
        B->>P: orders: claim, load, COMMIT
    and
        C->>P: order_lines: claim, load, COMMIT
    end
    B->>P: suppliers: claim
    Note over B: worker B drops out
    Note over P: lock released, run counts as dead
    Note over P: one minute later suppliers is due again
    C->>P: suppliers: claim, load, COMMIT
```

If one table fails or dies, the others are published all the same. The price of this independence: for a short time `orders` can already be new while `customers` is still old.

### States of a table

```mermaid
stateDiagram-v2
    [*] --> due: apply creates the row
    due --> loading: a worker claims it
    loading --> fresh: published
    loading --> pausing: failed or worker lost
    fresh --> due: one max_age after the read, less the usual run; load time, or requested
    pausing --> due: pause is over, load time, or requested
```

None of these states is stored. They follow from the facts in the row and from the locks that are held at this moment.

### Rules

- **One process per run.** The worker starts a process for every table it loads. A hanging run is ended after `max_seconds`, and a crashing driver takes only its own table with it.
- **Three limits.** `--slots` limits what one machine loads at the same time. `parallel` limits what a source has to bear. `max_running` limits what the target has to bear, 20 unless `rowvioli.toml` says otherwise ([Definition](definition.md)). The last two are counted in the target, across all workers.
- **Connections to the target.** One per running table, plus one per worker with which it asks whether something is claimable: due, and within `parallel` and `max_running`.
- **All workers on one target are equipped alike.** A worker takes any due table. If its connector is missing or the connection cannot be decrypted, the run fails with a reason that names the worker, for example `connector "sap" is not installed on worker etl-02`. Providing the connectors is the operator's task.
- **The definition is read when a table starts.** A change made by `apply` never interrupts a running load.
