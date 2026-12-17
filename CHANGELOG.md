# Changelog

## 0.10.1 (2026-12-17)

What 0.10.0 left open, and what two reviews of that found. Nothing changes in the target's schema: no `rowvioli init` is needed after 0.10.0.

Changed (a working set-up can notice these):

- **A range of dates or timestamps takes its type in place.** A `text` column of a mirror that holds a `daterange`, `tsrange`, `tstzrange`, one of their multiranges or an array of these becomes the source's type without a column that goes and comes, and a table without a change log no longer stops for it, where every value stands in the ISO form (a `tstzrange` with its offset). That is every mirror loaded by 0.9.1 or later. A column that still holds text in another `DateStyle`, from 0.9.0 or before, follows the old rule, since the target would read `03/04/2020` by its own setting.
- **A domain arrives as its base type**, with the domain's precision and scale, single and as an array, also a domain over a domain and a domain over an array. A domain over `inet` was `text` and becomes `inet` in place. An array of a domain over `numeric` arrived as `text[]`, and one of two dimensions flattened in a run that ended `ok`, as did a domain over `int[]`: they are written again once in their shape. An array of a domain over `money` failed the run and loads. A domain over an enum or over a type of an extension stays `text`; an array of a domain over an array arrives as `text[]` of the inner arrays' texts.
- **A table without a change log names every column in one stop.** Columns missing in the source and columns that changed to a type of another family stand in the one reason with one `ALTER TABLE … DROP COLUMN …, DROP COLUMN …`, where each took a run of its own.
- `apply` and `list` refuse a `postgres` source's `url` written as keywords and values, also one a variable gives; before, `apply` took it and every run refused it.
- `run` that stops because a run process could not start, or died before its claim, answers every table it did not try as `failed` with that cause, in its lines and its JSON.

Fixed:

- A consumer's unique index on a `text` column whose values the source's type makes one (`10.0.0.1` and `10.0.0.1/32` as `inet`) failed every run with `could not create unique index`. Where the index holds the column unique by itself, the column follows the old rule (it goes and comes, or the run stops with the statement to run); a unique index over an expression, an exclusion constraint or an index with an operator class of text stops the run with the object's name and the way out.
- A worker under a limit that fails only some starts of its run processes said `a run process could not start` after nearly every claim. It says it once, and again after a round in which every start succeeded; one limit is one cause whether or not the system names a file with it, and a run process that died before its claim in the same round is said as well.
- A line of a run process behind a library's text that holds a brace was lost, and a line missing a field the worker reads ended the worker with a traceback. A claim whose `max_seconds` the worker cannot read is bounded by the default.
- `key new` that could not write one of its two files whole left the other, or a part, behind, and the next call said the key exists.
- A definition file that is not UTF-8 says `<file>: cannot be read: it is not UTF-8; save it as UTF-8`.
- A reason withheld from a consumer's function that did not find a table, a function or a type now says that the run's session has `search_path = pg_catalog, pg_temp`, and how to give the function a path of its own.
- docs/connectors.md says what a single `regproc`, `regclass`, `regtype`, `xid`, `cid` and `tid` arrive as; docs/operation.md says that `no worker is free to take it` also stands while a worker cannot start its run processes.

## 0.10.0 (2026-12-17)

The types of a Postgres source arrive as they are, and what a review of the whole code found is fixed. The rule for a value: the mirror has the source's type and value, or the run fails and says why. Found by loading arrays of 28 types and 46 single types through the driver and back, under opposed settings of source and target and between Postgres 14, 16 and 19, and by six readings of the code with an experiment for each finding.

Changed (a working set-up can notice these):

- **A mirror's column changes its type at the first run.** A `numeric[]` and a `money[]` of a Postgres source arrive as `numeric[]`, with the source's precision and scale, where they arrived as `text[]`; `inet`, `cidr`, `macaddr`, `macaddr8`, `bit` and `varbit` (as `bit varying`), `timetz`, `tsvector`, `tsquery`, `pg_lsn`, `xid8`, the ranges and multiranges Postgres brings, and arrays of these, arrive with their type, where they arrived as `text`; an `oid[]` arrives as `bigint[]`, where it arrived as `integer[]`. The first run alters such a column in the mirror and the change log in place, with or without a key or a change log, where every value casts to the type: the history goes on, and only a row whose value really differs is written. A query, view or function of a consumer that reads the column as text now gets the type; a view, an expression index, a check constraint or a foreign key of a consumer on the column stops the run, which names it. The ranges of dates and timestamps (`daterange`, `tsrange`, `tstzrange` and their multiranges) are not altered in place, since a text written under another `DateStyle` could be read as another day: such a column goes and comes back in a table with a change log, and a table without one stops with the `DROP COLUMN` to run. Every other type the driver cannot name stays `text`: one without an equality (`xml`, `point`), with an equality that is not identity (`box`, `circle`, `path`, `citext`), or one the target may not have (an enum, a domain, a type of an extension).
- **The target's schema is version 7: run `rowvioli init` before the workers of 0.10.0 load.** It changes no object, and from then on a worker of 0.9.3 or before refuses the target, also one left running, which loads nothing and says so once: beside a worker of 0.10.0 it would turn the columns above back into text at each of its runs and split their history. `rowvioli status` of either version reads the other's target ([docs/operation.md](docs/operation.md#deploying-while-loads-are-running)).
- **An array keeps its dimensions and lower bounds.** `{{1,2},{3,4}}` arrived as `{1,2,3,4}` in a run that ended `ok`, and is written again once in its shape; an array whose lower bound is not 1 failed the run and now loads. The `postgres` connector reads an array as the text Postgres writes for it and the target makes it the array again; the types of array columns a mirror has stay as they are, but for those above.
- A `numeric` arrives with the digits the source writes: `1.50` of a `numeric` without precision arrived as `1.5`. Equal for Postgres, so no row of a mirror is written for it. A new mirror's `numeric(p,s)` of more than 38 digits has that precision, where it was a plain `numeric`; an existing mirror keeps its type.
- A table with a key sends `DELETE`, `UPDATE` and `INSERT` to the mirror and to the change log only when they have rows, as a table without a key did. A consumer's statement trigger fired on every run and now fires for a change only ([docs/target.md](docs/target.md) names the exceptions).
- A `postgres` source's `url` is a URL, `postgresql://...`: a keyword/value string (`host=... dbname=...`) fails `list` and the run with a message that shows no part of it. Before, a password with a space was misread and a part of it quoted in the reason.
- `apply` refuses a `max_age` or `log_keep` of more than 6 digits (one of 200,000,000 days overflowed the status view for every table), a key that names a column twice, and a connector `type` with a format character.
- A folder or file of the definition that cannot be read stops `apply` and `apply --check` with its path, also a folder without a definition in it. Before, `apply` skipped it, disabled its sources and emptied their connections.
- Under a primary key a person changed, `max_delete_share` counts the rows the run deletes, not how much the table shrank.
- The reason of a failure is at most about 1,000 characters, but for the program's own, and shows a control or format character of a driver's message as `?`.
- A run of a Postgres table rewrites its temporary staging table once where it has a `numeric`, an array or one of the types above; for that moment the staging table takes about twice its size in the server's temporary space. Measured with a million rows: a table with four `numeric(p,s)` columns loads in 2.5 s instead of 2.8 s, one with a single `numeric` among eight columns in 2.4 s instead of 2.3 s.
- A paged `rest` read uses one connection for all its pages, and a cookie a page sets goes with the next page of that read.

Fixed:

- An `oid` above 2³¹ arrived as a negative number, in a run that ended `ok`. It is read as `bigint`; an existing `integer` column keeps its type while the values fit.
- A `numeric` with `NaN`, `Infinity` or more than 38 digits on a side of the point failed the run, and a `numeric[]` wrote `NaN` as the text `nan`. They arrive.
- A column of a composite type (`CREATE TYPE ... AS (...)`), single or as an array, failed the run with the driver's words, `Can't map Arrow type 'struct' to Postgres type`. It arrives as its text.
- A `timestamp` or `timestamptz` of `infinity` failed the run. It arrives; a moment from `294247-01-10 04:00:54.775807` on, which the driver cannot read, fails the run with its column.
- A run process that had answered and did not end, since a library left a thread behind, held its slot for good, and `run` never ended. It is ended five seconds after its answer.
- A line of a run process that the worker does not know (a library's banner, a newer program's message) ended `work` with a traceback, as did a run process that could not be started (too many open files, a process limit). The line is skipped; the failed start is said once and `work` goes on.
- A cause of failure before the claim that came back after a claim was never said again in the worker's life.
- A table without a change log whose schema holds a relation named `<table>__history` failed every run that changed its columns.
- A change log switched on over a mirror in which a person had set a column `NOT NULL` failed every run once that column went from the source.
- Putting back a primary key a person changed looked up every updated row with a scan of the mirror: 13 s for 100,000 rows with 5,000 changed. It is one hash join.
- A column narrowed by hand outside the numbers (`timestamptz(0)`, `varchar(5)`, `numeric(10,2)[]`) failed every run with a value it does not hold; it is widened again.
- The way out for a lost comment on the change log's `_op` named a key of before a rename; a target name with `{` or `}` turned a stop's reason into a format error.
- A definition file was read in the platform's encoding, so a name with an umlaut arrived broken under a C locale. It is read as UTF-8, and a file that is not is a message.
- `rowvioli list` printed a password that libpq quotes in its refusal; it says a connector's error by the rule a run uses.
- A wrong password or a connect timeout against the target was tried twice; a pooler that refuses the startup option still gets its second try.
- `key new` in a folder it cannot write, a date or time inside `connection`, and the target's refusal of a definition each gave a traceback or two raw lines of the driver, and are a message in one line.
- A connector of one's own whose exception carries `details` of another shape (grpc) or a text that cannot be read was recorded as `worker lost`, and a connection without the value its connector reads failed with `'url'`. Each has its reason.
- A clock set back between a run's claim and its publish made the table's usual run time negative, which made it due late.

For a connector of one's own:

- A connector may deliver a column as text and name the type the target makes of it in the Arrow field's metadata, `rowvioli:type`, and mark a timestamp column in which Arrow's largest timestamp stands for infinity, `rowvioli:infinity` ([docs/connector-guide.md](docs/connector-guide.md)).

A run no longer counts the mirror's rows, `status` reads the share of time a table was fresh only for the tables it prints, and a claim no longer looks up the program's version under the lock every claim shares.

## 0.9.3 (2026-12-16)

Fixed:

- A `numeric` without precision, a `numeric` of more than 38 digits and a `money` of a Postgres source, and any decimal of more than 38 digits a connector delivers, were written into the target about a hundred times slower than other values: the driver takes about 100 µs for each such value. 200,000 rows with three such columns took 60 s and now take 2.2 s. The run hands these columns to the driver as text and makes them `numeric` in the target; the mirror holds the same values in the same form as before ([measurements](docs/measurements.md#21-a-grid-of-types-and-of-the-share-of-changed-rows)).

Changed (a working set-up can notice these):

- A run of a table with such a column rewrites its temporary staging table once, as a run of a table with a `json` column already did: for that moment the staging table takes about twice its size in the server's temporary space.
- A run of a table with a key no longer looks up every updated row in the mirror a second time when the update found them all. A consumer's trigger on a mirror that deletes the row it is fired for, or changes its key, during the run's `UPDATE`, now has its way: before, the run inserted that row again and counted it twice.

## 0.9.2 (2026-12-16)

A run is faster, with nothing to configure and the same result. Found by timing every step of a run over table shapes, phases and 35 setting profiles on Postgres 16 and 18 ([measurements](docs/measurements.md#20-a-grid-of-runs-where-the-time-goes-and-what-was-made-faster)). At 10⁶ rows of 16 columns a first load takes 6.0 s instead of 9.1 s and a run in which nothing changed 5.7 s instead of 6.8 s; at 100,000 rows of 300 columns 8.2 s instead of 13.1 s and 6.9 s instead of 11.5 s.

Changed:

- A run writes the rows into the target while it reads the next ones from the source; before, it read a batch and wrote it in turn. The source is read as before, so a connector of one's own notices nothing. A run holds up to four batches in memory instead of one.
- The first load of a table with a key creates the mirror, inserts the rows and adds the primary key after them, in the same transaction; before, it copied every row once more and filled the index row by row. An event trigger on `ALTER TABLE` therefore fires for a first load too.
- The `postgres` connector reads a `numeric` column as the server's text, which costs the server less than the binary form cost the driver. The values and types that arrive are the same.
- Every session in the target runs with `vacuum_cost_delay = 0` and `default_statistics_target = 100`: a run now analyzes the key columns of its staging table, and both settings shape that.

Fixed:

- On Postgres 18 under `work_mem = 64kB` with `hash_mem_multiplier = 1`, the check for a key that occurs twice took 5.4 s for 10⁶ rows instead of 0.4 s (1.3 s on Postgres 16): without statistics the planner hashed the keys and spilled a batch per row. The run analyzes the key columns first.

## 0.9.1 (2026-12-16)

A run no longer depends on the settings a server, a database or a role carries: every session of rowvioli pins what the program counts on. Found by loading under 64 setting profiles on Postgres 15 to 19.

Changed (a working set-up can notice these):

- Every session in the target runs with `search_path = pg_catalog, pg_temp`, as Postgres's own maintenance commands do since 17. A consumer's trigger on a mirror runs in the session of the run, as does a function in a check constraint, a default, an index or a policy of a mirror: one that names a table or function of another schema without the schema now fails the run. Name the schema, or give the function its own path (`ALTER FUNCTION .. SET search_path = ..`).
- A session of a Postgres source reads with `DateStyle` ISO, `IntervalStyle` `postgres` and `extra_float_digits` 1. A column of a type that is read as text (a range, an array of ranges) is written again once where the source role had another format.
- A worker's role that carries `session_replication_role = replica` and may not change it is refused at the connection, with the statement that lifts it.

Fixed:

- Security: with the default `search_path`, a function that another role had created in `public` under the name of a catalog function with other argument types (`col_description(oid, smallint)`) ran with the rights of the worker's role, in a run that ended `ok`.
- Security: with `pg_temp` named last in the `search_path`, a table `_diff` or `_stage` in a schema before it took the place of the run's temporary table: a mirror that differed from its source was reported `ok`.
- Security: under server messages in another language than English (`lc_messages`), the reason of a failed run could show a row's value that a consumer's trigger had raised. A message the program cannot read is now withheld with its SQLSTATE; a session in the target sets `lc_messages = 'C'` where its role may. A source read through ODBC gives no such sign and is as before.
- Pruning under `log_keep` removed versions still within it, on Postgres 15 to 17 under a `DateStyle` other than ISO with a `TimeZone` whose abbreviation means another zone by default (`Asia/Shanghai`: 14 hours too many, `Asia/Kolkata`: 3.5).
- `quote_all_identifiers = on`: on a Postgres source every column of the mirror became `bytea` in runs that ended `ok`; on the target `init` failed, and a run ended with a traceback.
- Runs that took until `max_seconds`: the delete of a table without a key under `enable_tidscan = off` or a high `random_page_cost`, the comparison of a table with a key under `enable_hashjoin = off` with `enable_mergejoin = off`, publishing under `enable_indexscan = off` with `enable_bitmapscan = off` on Postgres 19. The sessions keep every plan method available.
- `default_transaction_isolation = 'serializable'` or a `lock_timeout` on the server let `run --slots N` load one table and end the other run processes before they claimed anything.
- `idle_session_timeout` and `transaction_timeout` ended a run with `connection to the target lost` while the source produced its rows, and `exit_on_error = on` did so with every error the program goes on from. A `transaction_timeout` on a Postgres source now names itself in the reason.
- `standard_conforming_strings = off`: a comment on a column of a history view that ends in a backslash failed the table in every later run; `rowvioli list` hid a schema of a Postgres source.
- A worker's role whose name needs quotes (`Worker`, `etl.user`) failed every run that changed columns.

## 0.9.0 (2026-12-16)

Fixed:

- A table without a key on Postgres 18 with `jit = on` (the default) and a large `work_mem` ran until `max_seconds` (about 600,000 rows: 3 s on Postgres 14, no end after 180 s on 18). rowvioli now switches JIT off for its own sessions; nothing to configure. A consumer's trigger on a mirror runs in the session of the run, so it runs without JIT too ([measurements](docs/measurements.md#19-jit-and-the-comparison-of-a-table-without-a-key-on-postgres-18)).

## 0.8.0 (2026-12-15)

Changed (a working set-up can notice these):

- The age of a mirror counts from the moment the run that published it began, not from the end of the run. `age` in `rowvioli status` and `_rowvioli.status` is therefore larger than before by the length of the run, and `_rowvioli.freshness` counts a mirror as late, and its `worst_age`, from the read as well. `loaded_at`, `_loaded_at` and the history views stay the moment of publishing. The status view names the moment the read began as `read_at` (decision 60).
- A table is due early enough that its run publishes before the mirror reaches its `max_age`: one `max_age` after its read began, less twice its usual run time and ten seconds. The usual run time is kept per table, the average of its successful runs in which each older run counts half as much as the one after it. Tables are read somewhat more often, every `max_age` minus that lead, and a table whose runs take a third of its `max_age` or more is read without a break. A request, a load time and the pause after a failure work as before. No setting is added.
- A table loaded at times of day whose `max_age` equals the gap between its load times (`at = ["02:00"]`, `max_age = "1d"`) is now read twice per gap: early by the lead for its `max_age`, and again at the load time. Both promises are kept; a `max_age` above the gap reads it once (decision 60).
- A mirror is never older than its `max_age` as long as a worker is free and twice its usual run time and ten seconds fit into it. `docs/definition.md` and the README say so again, and the freshness view no longer is strict: a table that keeps its promise reads 100.0 % in `kept`, and anything less is a finding.

Added:

- The status view has the column `late` (the age above `max_age`, empty while the promise is kept, filled whatever the status) and the column `warning`, apart from `reason`: `runs usually take 2m 28s, so the mirror gets 5m 6s old before the next run can publish: more than max_age 5m` when twice the usual run time and ten seconds no longer fit into `max_age`; when a table is late, due, not loading and not failed, `due for 24m, waiting for a free slot of its source: parallel = 1` if its source has as many tables loading as `parallel` allows, else `due for 24m and no worker is free to take it`. `rowvioli status` shows `late` after `age` and the warning in its last column, after the reason or the progress.
- `rowvioli status --check` breaks on a late table as well, with no grace time, beside `failed` and a table due for longer than `--grace` without loading. A table that cannot keep its `max_age` breaks it in every cycle until `max_age` is raised or the read is made faster.
- `rowvioli run` tries each table at most once and ends: under the new due rule a table whose lead reaches its `max_age` is due again the moment it is published, and a `run` under cron or CI would otherwise never return. `work` is unchanged and loads such a table without a break. A request made while a `run` is loading the table is served by the next `run` or a worker, no longer by the same `run`.

Upgrade:

- The schema of the target is version 6. `rowvioli init` brings a target of version 5 (or 4 or 3) to 6: two columns `read_at` and `usual_run` on `_rowvioli.tables`, filled for every published table from its last successful run in `_rowvioli.runs` (a published table without one takes `loaded_at` and no usual run time; a table never published has neither), and the status and freshness views replaced in place, so grants on them stay. `init` prints no `GRANT`. The status view gets `read_at`, `usual_run`, `late` and `warning` as its last columns. Every worker is updated with this release: a worker of 0.7.0 or older refuses version 6, and this program refuses version 5 until `init` has run. So is every machine that runs `rowvioli status --check`: the `status` of 0.7.0 against version 6 shows no `late`, and its check does not break on a late table.

## 0.7.0 (2026-12-10)

Changed:

- A table without a key is no longer deleted and inserted as a whole on every run: the whole row is the key, a row may occur more than once, and a run changes the mirror by the difference in copies of each row. A run in which nothing changed writes nothing to the mirror; at 10⁷ rows with 1 % changed it writes a fifth of the WAL and its transaction lasts 2.6 s instead of 16.3 s, at about twice the CPU time. The counts change with it: `inserted` and `deleted` are the copies added and taken away, where they were the whole table in and out, and a consumer's trigger on such a mirror fires for the rows that changed. A run that finds more than half of the mirror's rows gone deletes all rows and inserts them again, as before, and so does the run that widens a column. A table whose rows all change on every run takes up twice its size when vacuum runs between two runs, and its whole size more per run while it does not (decision 59). A value that Postgres counts as equal to the one the mirror holds (`interval '1 month'` against `'30 days'`, `1.500` against `1.5`) is no change and is not carried. The schema of the target stays version 5, so the upgrade needs no `init`; a worker of 0.6.0 may run beside one of 0.7.0, but it still deletes and inserts such a table as a whole and writes the old counts, so the mirror keeps its size only once every worker is updated.

## 0.6.0 (2026-12-03)

Added:

- The view `_rowvioli.freshness` says for each table which share of the last 30 days (or of the time since its first publish, if later) its mirror was within its `max_age`, and its worst age in that time. It is computed from the successful runs in `_rowvioli.runs` with today's `max_age`, and is strict: a table is due at its `max_age` and published after the wait for a worker and the run, so a table that is loaded only when due does not stay at 100 %. `docs/definition.md` no longer says a table is "never older than" its `max_age` (docs/target.md "Freshness").
- `log_keep = "365d"` on a source or a table lets a change log forget what ended long ago: at most once a day, in its publishing transaction, a run removes every row whose version ended more than `log_keep` ago and every `D` row older than that, within each stretch of one key. The history view answers every moment within `log_keep` as before, a current version stays however old its beginning, and the newest row of every key still gives the mirror. Without `log_keep` nothing changes. `apply` refuses it on a table without a key or with `log = false`. A run whose role may not `DELETE` from the change log fails with a reason that names the log and the right, and publishes nothing. The first pruning of a long change log may outlast `max_seconds`: the reason then says `while pruning the change log ...`, and `max_seconds` is raised once. What was pruned does not come back, and the disk shrinks only by `VACUUM FULL` (docs/target.md "History", decision 57).
- A `file` source may lie in object storage: `path = "s3://bucket/prefix"`, with `key_id`, `secret`, `region` and `endpoint` as values of the connection (sealed like every connection; without a key, DuckDB's credential chain). The same files, options, patterns and `rowvioli list` as for a directory, and a table stays inside its `path`. DuckDB fetches its `httpfs` extension at the first read, so a worker without internet access needs it brought along (docs/package.md). Tried against MinIO only. `region` and `endpoint` stay readable in reasons beside `path`; `key_id` and `secret` never show. A run and `list` refuse a connection they would misread: another value than these, `key_id` without `secret` or the reverse, an `endpoint` without `http://` or `https://`, and a `path` with another scheme (`gs://`), which was read as a directory; without a key on a machine that offers none the reason says so.
- `rowvioli status` shows the column `kept` between `due` and `status`: the share from `_rowvioli.freshness` in percent, cut to one decimal, so that a table late for a minute in 30 days reads 99.9 %, not 100.0 %. It is empty for a table never published and for a role that may read only the status view.

- `rowvioli status --check` prints only the tables that are `failed` or have been due for longer than `--grace` (default `5m`) without loading, in the form of `status`, and exits 1 if there are any; with none it prints nothing and exits 0. It takes a source and a table as `status` does, and exits 1 with a message for a name that names no enabled table. `--grace 0s` counts a table other than `new` as soon as it is due; `--grace` without `--check` is refused. An unreachable target exits 1 with the message on stderr; plain `status` still exits 0 whatever the state (docs/commands.md, docs/operation.md).
- `NOTIFY` on `rowvioli_published` with schema, table, run and the rows inserted, updated and deleted, from the transaction of every publish, also for a run that changed no row (zeros) and never for a failed run. Every role of the database can listen, and so sees table names and counts (docs/target.md "The columns table").

Changed:

- The schema of the target is version 5. `rowvioli init` brings a target of version 4 to 5 (and one of version 3 to 5), as the role that owns `_rowvioli.runs` or a superuser: it adds the columns `log_keep` and `pruned_at` (for the `log_keep` above) to `_rowvioli.tables`, and an index on `_rowvioli.runs` by table and run, which bounds the claim's search for a dead run, and the view `_rowvioli.freshness`. It prints `GRANT SELECT ON _rowvioli.freshness TO worker;`, which `status` under the worker's role needs to show `kept`. Every worker is updated with this release: a worker of 0.5.2 or older refuses version 5, and this program refuses version 4 until `init` has run (docs/operation.md "The target").

- `apply` refuses a control character in the name of a connector option and in `type`, and a format character (U+202E, zero width, U+FEFF) in a source name, `target_schema` and `target_table`, showing it as an escape. Every line and cell the program prints shows a format character as `?`, as it does a control character, so a name from a source (a CSV header) cannot show reversed. So does a reason stored in `_rowvioli.runs` and `_rowvioli.tables`, read in `psql` or a dashboard, and a name the way out quotes is written as an escape (`U&"a\202Eb"`); the mirror's column keeps the name the source gave it. Option values are untouched: `sep = "\t"` works.
- A `max_age` with a digit that is not 0 to 9 (`1٣h`) gets a message that says the digits 0 to 9.
- A worker can be stopped while its target does not answer, behind a paused host or a firewall that drops packets: Ctrl+C ends `work` and `run`, and SIGTERM an idle `work`, within seconds, where before they waited for the target. A `work` told to stop says `stopping, 1 run finishes` at once, lets its run finish, and once no run is left ends after at most one more question of a minute to the silent target; while the target is silent a run's `max_seconds` is checked only between two questions of a minute (docs/open-points.md). A question of the worker that has had no answer for 60 seconds counts as an unreachable target: `work` writes `the target is unreachable, connecting again every two seconds: it gave no answer for 60 seconds` and later `the target is reachable again`, `run` ends with `the target gave no answer for 60 seconds`. A Ctrl+C no longer cancels the query the worker is asking at that instant, which made `work` write `canceling statement due to user request` and `run` end with it.
- `rowvioli run` ends on SIGTERM as it ends on Ctrl+C: it kills its run processes, writes `stopped by SIGTERM, 2 runs ended` and exits with 143. Before, cron or CI cancelling it left no line. `work` still lets its runs finish.
- `apply` empties the sealed connection and key id of a source that is no longer in the definition, so a removed source leaves no connection in the target; applying it again writes them anew. `apply` says what it disables: `disabled, since no longer in the definition: 1 sources (crm) and 2 tables (...)`, the names when there are at most five, so a wrong or partial directory shows at once. `rowvioli list <source>` from the target says that such a source is not in the definition any more.
- A run ended after `max_seconds`, or with its target connection lost, is asked to end before it is killed: SIGINT, which its driver turns into a cancel, and a kill only after 5 seconds. So a `postgres` source's read that has not delivered its first rows is cancelled in the source instead of computing on for nobody, beside the retry. A run whose worker was killed does the same for itself and records `worker lost`. The reason of the worker, `ended after max_seconds = ...`, still stands on the run and its table. Where a run cannot be interrupted (docs/open-points.md) it is killed after the 5 seconds, so it ends up to 5 seconds later than before. Not on Windows, where runs are killed at once as before.
- For a run it did not hear finish, the worker reads the run's row before it says anything: a run whose publish committed while its answer was lost (its target connection dropped at COMMIT, or it was killed there), or that published as it was ended after `max_seconds`, gets the line `ok` with the row's counts, and `run` answers `ok` and exits 0, where before they said `failed`. The line of a run ended after `max_seconds` now comes once the run has ended, up to 5 seconds later, and gives the time until then. A run asked to end just after its publish committed keeps its `ok` too, where before it could write `failed` over it.
- `rowvioli run <source>` asks for its tables, and `run` looks for tables that wait out their pause, under the same 60-second bound as the worker's other questions, so Ctrl+C ends it within seconds while the target does not answer, where before it waited or showed a traceback.
- The tests run on Python 3.14 too, which every dependency ships wheels for, and the package names it among its classifiers.
- A key file that holds no private key (garbage, a wrong length, an empty file) stops `run`, `work` and `list` at the start with its path and where the right file comes from, in place of `Incorrect padding` at the first run.
- Messages that name the way out: `key new` where `worker.pub` is left but `worker.key` was lost says to remove `worker.pub`, make a new pair and `apply` again; `apply` without `worker.pub` names `--key <file>` beside `key new`; `max_age = "0s"` and `log_keep = "0d"` get a message that says the number is above 0; `init` as a role without `USAGE` on `_rowvioli` names the owner, as it did for a role with it.
- `rowvioli key new` says that `worker.key` is not to be committed and that `.gitignore` is yours to write; the README says the same where `key new` is introduced.

## 0.5.2 (2026-11-25)

Changed:

- A missing right on a source table read through ODBC from Informix (SQLSTATE 42000, native error -272, `No SELECT permission for <table>`) or SQL Server (42000 with native error 229 or 230) is shown in the reason again. Since 0.5.0 it was withheld with every other message of 42000, the catch-all both use, which also carries syntax errors that quote a value; every other 42000 stays withheld.

## 0.5.1 (2026-11-25)

Changed:

- The run lines of `run` and `work` stand in columns: the table column is as wide as the longest target table name in scope (it was 28 characters), the counts have thousands separators and stand right-aligned in columns of 11, and a duration from one minute on reads `5m 12s` or `1h 3m`. A script that reads these lines by field reads `_rowvioli.runs` instead, where the counts and times are numbers.

## 0.5.0 (2026-11-25)

Added:

- **The mirror follows the source where a change log keeps what was** (decision 54). A table with a key and a change log no longer stops at a changed shape:
  - A column the source drops leaves the mirror and stays in the change log and the history, with a `U` for every row that had a value. One that comes back in its old family continues its log column; in another family the old values stay under `<name>__<run>`, a retired column, which the change log's comment on it says (`{"retired": "<name>"}`).
  - A type of the same family is kept while every value fits and widened, in mirror and change log, when one does not. A type of another family is a column that goes and comes back. This replaces the handling of `numeric` alone: a value that does not fit a `numeric(p,s)` no longer fails the run.
  - Another key replaces the mirror as a whole and keeps the history: the change log gets a `D` per old row and an `I` per new one, and the history view has a branch per key. A first key adds the primary key and begins the change log; the same columns in another order are the same key; a primary key changed by hand is put back.
  - A column the data prove renamed, or the table says is, is renamed in mirror and change log with no row written, and a consumer's view on it keeps working.
  - A run stops where a consumer's view, foreign key or other object depends on what would change; Postgres refuses, nothing is published and the reason names the object.
- `renamed = { new = "old" }`, a setting of a table for a rename the data cannot prove (docs/definition.md).
- `_rowvioli.columns`, `columns__log` and `columns__history`: which columns and types every mirror and change log had at a moment, what caused each change (`source`, `definition`, `reader`, `hand`, `found`) and a note. `NOTIFY` on `rowvioli_schema` when a run commits a change of columns, key or name, not for a first fill that changes nothing. Queries in docs/target.md.
- Version 4 of `_rowvioli`: `rowvioli init` brings a target of version 3 to 4, changes nothing else and prints the `GRANT` statements a worker's role needs. `_rowvioli.runs` records the version of the program and of the driver. A connector may report its driver's version (`driver_version`); the shipped ones report the package they read with. A connector may say that it has no catalog (`catalog = "data"` as `file` says, `"definition"` as `rest` says) and gets their rules for a missing column (docs/connector-guide.md).
- A field named under `columns` that a file lacks is empty, in every reader and in a pattern, as in REST. Before, DuckDB's `Binder Error` failed the run.

Changed (a working set-up can notice these):

- **The `file` extra needs `duckdb>=2`** (was 1.5). DuckDB 1.5 reads a Parquet `timestamp` with a time zone and a `time` of nanoseconds cut to microseconds before the connector sees them, so the run could neither refuse nor round them; 2.0 delivers them whole.
- A row the source changes is updated in the mirror, no longer deleted and inserted: a consumer's trigger on the mirror fires `ON UPDATE` for it, no longer `ON DELETE` and `ON INSERT`, so a trigger `BEFORE INSERT` alone that rewrites a value holds only until the next run updates the row to the source's value.
- **A consumer's unique index on a column of a mirror that is not its key stops a run in which the source swaps values between two rows** (or moves them along a chain), which a delete and an insert let through: Postgres checks a unique index row by row in an update. The reason names the index and the way out, a constraint `UNIQUE ... DEFERRABLE`, which Postgres checks at the end of the statement, in its place; an exclusion constraint (`EXCLUDE`) likewise, `EXCLUDE ... DEFERRABLE` (docs/target.md).
- `adbc-driver-postgresql` and `adbc-driver-manager` stay below 2: the `postgres` connector reads the driver manager's reader through a private attribute, which keeps the SQLSTATE of a source's error and so decides what of its message a reason shows.
- **After `rowvioli init` brings a target to version 4, a worker's role needs `GRANT SELECT, INSERT, UPDATE, DELETE ON _rowvioli.columns` and `GRANT SELECT, INSERT ON _rowvioli.columns__log`** (`init` prints them on that upgrade). Without them every publish fails with `permission denied`. Auditors and consumers who read the columns need `SELECT` on `_rowvioli.columns__history` and nothing else. All workers of a target run the same drivers. A worker of 0.4.1 refuses version 4, and every command of this version but `init` and `status` refuses version 3: stop the old workers, run `init`, grant, start the new ones (docs/operation.md).
- A change log is complete from its last change of key: replaying it from there gives the mirror.
- A timestamp or time finer than a microsecond, the finest the target holds, fails the run and names the column: `ns.parquet: column t has a time finer than a microsecond, which the target does not hold; columns = { t = "timestamp" } reads it rounded to microseconds`; from another connector, cut it in a view of the source. Before, the driver cut it with the run `ok`. Whole microseconds load as before, also from a Parquet column of nanoseconds.
- A changed key no longer stops the table. A key taken away still stops while a change log exists, and a key column of another family stops.
- A column missing from one file, one page or one run of a file or REST table is empty, and with a change log never goes. A REST column absent from every row of a page no longer fails the run, and the files of a pattern may have different columns. Where the definition names the columns it is the catalog: a type under `columns` that changes to another family goes and comes back, a pin taken out of a CSV, Excel or JSON column goes back to `text` or `jsonb` the same way, and a column taken out of a REST table's `columns` leaves the mirror, all recorded `by = definition`. A Parquet column of another family than before stops with the hint to pin it, and the drop where a pin was taken out.
- A table without a change log stops at a column that is gone or of another family, as before, and the reason now says the way out (`ALTER TABLE ... DROP COLUMN ...`). So does a file or REST table without one at a mirror column missing from the data. A column a person added to the mirror, or dropped from the change log, is never dropped or written, also when the source brings its name: the run stops with `is not in the change log` and says to drop it, after copying its values. A type a person changed in the mirror to another family stops, and the reason says to drop the column. A column a person drops from the mirror is closed in the change log by the next run and what the source delivers comes back, whether the source keeps the column or not. A primary key a person changed to the definition's new key before a run did is changed as the definition would; a key column a person dropped from the mirror stops, and the reason says to give the table another `target_table`.
- A column the change log keeps costs change-log rows: a `U` per row that had a value for a column that goes, one per row for a type of another family, a `D` and an `I` per row for a changed key (docs/target.md, with the shakedown's numbers). A `numeric(p,s)` a run widened to plain `numeric` reads without trailing zeros (docs/connectors.md).
- The history view is dropped and created again whenever a run does more than add columns, so a consumer's view on a history view stops a change to any column of it. The grants on it are given again in the same transaction, a granted column's under its new name after a rename, and one a grantee passed on by that grantee, where the worker's role may act as it (docs/target.md); so are the view's comment and its columns', its columns' defaults, its options, its triggers and its rules with their comments, and its owner. A rule or trigger on it that names a column the run renames, retires or drops stops the run and is named, since created again from its text it would name another column or none. A history view a person gave to an owner the run cannot keep (one the worker's role is not a member of, or without `CREATE` on the schema or `UPDATE` on the change log, which a lock of the view takes from its owner) stops a change of columns and says what it needs and how to give it back; before, one given to a role that only reads failed every change of columns with `permission denied for table customers__log`, a publication of the mirror's deletes stops a change of key and says how to go on, and a child table of another owner, or a schema the worker's role may not use or create in, says what right it needs (`USAGE` and `CREATE`; told `CREATE` alone, a role without `USAGE` was told the same again after granting it). A statement prepared on a mirror fails after its columns change, a new one, one that goes or a widened type, on every call until it is prepared again; a reader that lists the columns and then selects them reads the list again when one is gone.
- `columns__history` carries `_run` and `_op`, and for each version the run that ended it with that run's `by` and `note` (`_valid_to_run`, `_valid_to_by`, `_valid_to_note`), so that the queries of docs/target.md, also what a listener reads after a notification, need `SELECT` on that view alone, and list a column a person closed by hand. Who may read it sees the columns of every schema of the target, and the names of indexes, constraints and roles in the notes.
- `renamed` onto `_op`, `_run`, `_loaded_at`, `_valid_from` or `_valid_to` is refused by `apply`, and a run that meets such a name stops with `is a name of the change log or the history view` before anything else; no reason tells a person to rename a column of the change log's own. `_op cannot be freed` says to read the source through a view that names the column otherwise.
- A retired name the source has taken stops the run with `a later run keeps them under its own number, nothing is to be done`, and the next run whose name is free retires the column by itself. Before, the reason said to rename the change log's column, which cut the old values off and led into a second stop.
- A source that delivers a type of another family than before writes a row per row into the change log, once, on every affected table, at the first run of this version.
- docs/loading.md: the table of checks and "What a person does by hand" are rewritten. The recipes for a dropped column, a changed type, more digits and a changed key are gone for tables with a change log and stay for tables without one; every stop gives its reason and its way out.

Fixed:

- A table stuck on `is missing in the source` or `has changed its type` resolves with the first run of this version, if it has a change log; what that run changes is recorded `by = reader` and notified.
- A table stuck on a primary key other than the definition's resolves too: one a person changed by hand is put back (`by = hand`) and the history stays right, one the definition changed is taken with the history kept. The run tells the two by the definition of the table's last successful run or by the change log, and where neither tells it stops with the two comments on `_op` that settle it (docs/loading.md). A primary key changed by hand to the definition's new key before the first run of this version stops where the change log does not fit it, one changed to a third key where the change log fits neither, and asks for the comment on `_op` with the key it was written under, after which the run changes the key as the definition says. A comment that names only some columns of that key, under which the change log has several rows of one value at one moment, stops the run again with the same way out.
- A run refused `_rowvioli.columns` or `columns__log` says that the worker's role lacks a right there, which `rowvioli init` printed with the upgrade, and a target of version 3 is refused with `rowvioli init brings it to 4`. Stop every old worker before `init`: one forgotten writes a line several times a second and changes nothing (docs/operation.md). Two `init` at once, from init containers on several replicas, both end as on a ready target: the second waits for the first. A superuser's `init` gives the new objects the owner of `_rowvioli.runs`; another role is told that owner's name, and Ctrl+C that nothing was changed. Before, the second `init` failed with `column "program_version" of relation "runs" already exists`, a superuser's left objects a later `init` by the owner could not alter, and the others printed Postgres's bare message.
- A `numeric` no decimal holds is said to be `NaN` or `Infinity`, or a value of more than 38 digits before or after the point. A REST value not of its column's type says the way out, as the file connector's does.
- A line break or other control character in a name no longer cuts a reason: it is written `?`.
- `N % of the rows would be deleted` says the `max_delete_share` it exceeds, that the source table may have been replaced or emptied, and that `max_delete_share = 1.0` on the table lets one run through. A source table created anew with other columns and rows stopped with the share alone.
- A stop for a consumer's object names every object in the way of the run's changes, through the layers (a view on a view on the history view, a materialized view on a column that goes, every view, rule, trigger, policy, publication and generated column on a widened column), so that one round of work clears it. Before, it named those of the first change Postgres refused, and only one view for a widened type. A run that is stopped so never waits for a consumer's view it would drop with a column: a consumer reading that view while the run held the mirror had its query ended by Postgres as a deadlock (story 43); the catalogue names that view. Every object is named with its schema, also one in `public`. A key whose old column leaves it, stopped by a consumer's foreign key, names the foreign key, where it failed with `column "customer_no" is in a primary key`.
- A retired name longer than 63 bytes names every such column of the run in one reason, and its way out, the same shorter name in mirror, change log and history view, leads out in one step. Before, it named one column at a time, and renaming the change log's column alone led into a stop at the mirror's.
- A comment on `_op` edited into a key that is no list, a `from` that is no moment or a column the change log lacks stops with the reason of a lost comment and the text to put back, instead of Postgres's message.
- A column name longer than 63 bytes from a file or REST source fails the run before anything is written and names the column, and two names equal in their first 63 bytes name both. Before, the driver's message did.
- A reason no longer shows a value of the source: a value a type under `columns` does not take names the file, the column and the type instead of DuckDB's message with the value; a `numeric` that no decimal holds from the `postgres` connector names its column. A database's message, of the source or the target, through ADBC or ODBC, is shown only where its SQLSTATE says that it holds names alone (a lost connection, a refused login, a missing right, a full disk, an object in use and the like, a list of SQLSTATE codes, not of classes, since a cast of a value writes the other codes of a class; an ODBC driver's failure to connect) or it is Postgres's own message of a violated constraint; every other is withheld, and the reason names its SQLSTATE, the function that raised it where the driver names one, the source table, and the server's log that has the message: `function guard() raised an error (SQLSTATE P0001) in the target; ...`, `a statement raised an error (SQLSTATE 22P02) in the source, reading public.orders; ...`. Before, a message raised under a consumer's code in any language (`raise exception 'bad row %', NEW` in a trigger, a function a source view calls), Postgres's own message of a value (`date field value out of range: 2000-13-01`, `relation "Anna" does not exist` of a cast to `regclass`, `syntax error in tsquery: "…"`) and an ODBC driver's in its own words (psqlODBC's `invalid input syntax for type integer: "…";`, SQL Server's `'…'`) reached the status, `_rowvioli.runs` and the lines.
- A run ended after `max_seconds` while it writes the change log's rows for a column that goes, replaces a mirror under another key or compares the rows for the proof of a rename names that step and says to raise `max_seconds` once, as a widening did. Before, the reason was `ended after max_seconds = N` alone.
- An unconstrained `numeric` far beyond 38 digits before the point fails the run with the reason of more than 38 digits. Before, Arrow's cast wrapped it without an error, and `1.5e400` arrived as `0` with the run `ok` (in 0.4.1 too).
- A table that was never tried is claimed before the tables that are overdue, and among those the most overdue first, as before. Before, a new table counted as hardly late and waited behind tables that stayed overdue: 34 of 50 new tables were still `new` after four minutes with `max_age = "1s"` (in 0.4.1 too).
- A pooler in transaction mode in front of the target is refused at the start of every command, idle or busy, with `a connection pooler in transaction mode is in front of the target; use session mode or connect directly`, before anything is claimed. Before, an idle one passed the check, and `run` and `work` failed with `bind message supplies 2 parameters, but prepared statement "" requires 0` or `relation "_stage" already exists` and left tables `loading` until the pooler restarted (in 0.4.1 too). A run process no longer makes the check: its worker has.
- A password that occurs in the driver's wrapper (`x`, `query`, `Failed`) no longer keeps the wrapper and the statement in the reason: the reason is cut first and scrubbed last. An error a connector raises while its rows are read is given as the connector raised it, so a name with a line break in it is no longer cut there, and a source's message read through the `postgres` connector loses `Execution error [PGRES_FATAL_ERROR]: ERROR:` before it.
- The counts of a run that drops a column are rows of the mirror: `~3` for three rows whose other columns changed. Before, they counted the change log's `U` rows, one for every row that had a value in the column (`~60`).
- `rowvioli run` whose own connection the target drops, as a restart does, ends with the line `connection to the target lost`. Before, its last line was Postgres's bare `FATAL:  terminating connection due to administrator command`.
- A run that adds a column never waits for the change log while it holds the mirror: it locks mirror, change log and history view first, without waiting, as for every change of columns, and a long reader makes it fail with `... stayed in use for 10 s, so its columns could not change` instead of `lock timeout`. Before, a consumer joining the history view with its mirror meanwhile had its query ended by Postgres as a deadlock (in 0.4.1 too). Once it holds them, a run waits for no other lock longer than 50 ms (a consumer's table with a foreign key to the mirror, the table's row while `apply` runs): it lets go of everything and tries its publishing again for up to ten seconds, and then fails with `... were held by this run when an object it needed was in use ...`; before, it waited without end, or 10 s after adding a column, while readers of the mirror waited behind it.
- A run process that fails before it claims a table says its cause (`... before it claimed anything: cannot execute UPDATE in a read-only transaction`, or `the target has schema version 5, this program works with version 4` after another version's `init`), a worker says one that stays once instead of about four times a second, and a restart of the target at the start of `run` is `connection to the target lost`, as later in the run (in 0.4.1 too).
- A `statement_timeout` of a role in the target or the source that ends a run is named with the way to lift it for the run's role, and the driver's `Failed to execute COPY statement` before it is cut (in 0.4.1 too).
- A key column that is null, a key combination that occurs twice and a key column the source does not have say the way out: give it a value or make it unique in the source, or give the table a key that identifies a row, of the columns the source has (in 0.4.1 too).
- A change log that `log = false` or a key taken away would leave behind is told before a column gone from the source, and with `log = false` the reason says the column's drop too, so that its way out leads into no second stop. Before, the run said `without a change log its values are nowhere else` and to drop the column, and doing so led into the stop for the change log.
- A consumer's table that inherits from a mirror keeps its rows. Before, a run read them as the mirror's, deleted them as `D` rows and counted them towards `max_delete_share` (in 0.4.1 too). The history view reads only the change log's own rows.
- A `float8` read through `odbc` arrives whole: every float is read as `double precision`, so a `real` arrives as one too. Before, psqlODBC's description made the reader take it for a single, and `0.1234567890123456` arrived as `0.12345679`, `1e300` as `Infinity`, with the run `ok` (in 0.4.1 too). What psqlODBC delivers otherwise than the source holds and the connector cannot tell (booleans as text, `timestamptz` in the session's time zone, infinite and BC dates) is in docs/connectors.md, with the setting that avoids it where there is one.
- A value the target's type refuses while the rows are staged names the source table, the column, its type in the target and the way out: `public.t: column ts has a value its type in the target, timestamp without time zone, cannot hold (SQLSTATE 22008); cast it in a view of the source or change it there`. Before, the reason was `a statement raised an error (SQLSTATE 22008) in the target`, without a column, for a timestamp before 4713 BC or psqlODBC's `-infinity` (in 0.4.1 too).
- A `timestamp` or `timestamptz` of `infinity` from the `postgres` connector, also in an array, fails the run with a reason that names the column and says to cast it in a view of the source; the driver cannot write it into the target. Before, the reason was `Error occurred writing COPY data:` (in 0.4.1 too). `-infinity` and a date's `infinity` load as before.
- A Parquet column of a struct or a map, also in a list, or of a list of lists loads as `jsonb`, as a nested value of a JSON file does. Before, the run failed with the driver's `Can't map Arrow type 'struct' to Postgres type`, naming no column (in 0.4.1 too).
- An Excel date or date and time read with `columns = { d = "date" }` or `"timestamp"` arrives as that date and time. Before, the run stopped with `column d is not date in every row`, a way out that did not work: the cell holds a number of days (in 0.4.1 too). Unnamed, such a cell still arrives as its number (docs/connectors.md).
- A target or a `postgres` source whose database is not UTF8 keeps the text as it is: the sessions ask for UTF8, and a text the target's encoding has no character for fails the run with `SQLSTATE 22P05`. Before, a `LATIN1` target stored `Müller` as `MÃ¼ller` with the run `ok`, a schema name with `ü` there ended `rowvioli status` in a traceback and every run before its claim, and a `LATIN1` source failed the run (in 0.4.1 too).
- A `uint64`, of a Parquet file or any connector, arrives as `numeric(20,0)` and whole. Before, the driver wrote it as `bigint` and `18446744073709551615` arrived as `-1`, with the run `ok` (in 0.4.1 too).
- A Parquet decimal of more than 38 digits fails the run and names the column. Before, DuckDB read it as a double and `10^39 + 1` arrived rounded, with the run `ok` (in 0.4.1 too).
- `uhugeint` under `columns` is refused and names the column, with `hugeint` or `text` as the way out. Before, DuckDB handed a value above 2^127 − 1 over wrapped, and 2^128 − 1 arrived as `-1`, with the run `ok`.
- A CSV file that is not UTF-8 fails with `orders.csv: the file is not UTF-8; give its encoding to the table, such as encoding = "latin-1"`, also where the first such character comes after the lines DuckDB samples. Before, the reason was `Invalid Input Error: CSV Error on Line: 2`, with no way out.
- A shipped connector whose extra is not installed says which to install, in `run`, `work` and `list`: `connector "file" cannot be loaded: No module named 'duckdb'; pip install "rowvioli[file]" installs it`.
- A source table that does not exist, misspelt or renamed, is said so in the program's words: `an object the statement reading public.customers2 names does not exist (SQLSTATE 42P01): the table itself, a column, or one a view of it reads; rowvioli list erp shows the tables, and a table renamed or moved in the source keeps its mirror and history when the definition names it anew and keeps its target_table`. Before, the reason withheld the message and said only the SQLSTATE.
- A withheld message of a source says that the source's server log or a trace has it: SQL Server keeps no failed statement in its log by default.
- A table or view of a person's named like a mirror's change log or history view (`<table>__log`, `<table>__history`) stops the run before anything else with `raw_erp.customers__log is not rowvioli's change log (a table with the columns _run, _op and _loaded_at), so the run leaves it alone: rename it, or give the table another target_table`; the history view's name counts only for a table with a change log. Before, the run took it for its own and stopped with a way out that dropped a source column, printed SQL that did not run, or a withheld SQLSTATE.
- A type a person changed in the mirror to another family stops with the way out (drop the column from the mirror) also where the source changed its type too. Before, the run failed with a withheld `SQLSTATE 42804` on every run.
- The stop for a column missing in the source, or of another family, without a change log says `and no change log keeps its values` instead of `without a change log its values are nowhere else`: it also fits the first run onto an existing table, whose change log only begins.
- A key taken away while a change log exists says the least that works, the drop of the change log with its history view, as for `log = false`: the mirror stays and the next run loads it without a key. Before, the reason also told to drop the mirror, which consumers read.
- The stop for a comment on `_op` that names another key last says its causes: the comment was changed, or the mirror's primary key was changed by hand to the definition's new key before a run changed it. Where the columns table cannot tell (a mirror renamed by hand), it gives the statement that puts the old primary key back, and a comment beside it only where the columns log noted the keys: without a note the comment it gave was built from the definition's new key, and following it gave a wrong history.
- A column a person drops from the mirror while the source drops it too is closed in the change log by the next run, a `U` for every row that had a value. Before, the history view showed its last values as current for good. The first run after the upgrade also closes a value 0.4.1 left current where a person dropped a column the source kept. Closing is no change of columns: a consumer's view on the history view does not stop it.
- A row the source changes is updated in place in the mirror. Before, an update was a delete and an insert: a consumer's foreign key onto the mirror failed every run that changed a row it refers to, and one with `ON DELETE CASCADE` or `SET NULL` deleted or emptied the consumer's rows (in 0.4.1 too). A row the source deletes that such a key refers to stops the run with the way out. A row of a `U` that a person deletes from the mirror while a run compares comes back with it, as before.
- The text offered to put back a lost comment on `_op` is a note of this change log only, no older than its first row: a change log created again, or one under a new target name, no longer stops with the keys of an earlier one. A mirror renamed by hand still gets its own.
- A connector's `driver_version` that is no text of one line and at most 200 characters fails the run naming the connector. Before, it was stored as given with every run: an integer as text, a line break, 100,000 characters. docs/connectors.md says the contract's three optional names in one place, and the README points to them.
- A connector that delivers something that is no Arrow record batch, or a batch of another schema than its first, fails with `connector "<type>" delivered ..., which the contract does not allow`. Before, the reason was Arrow's own words (`'list' object has no attribute 'schema'`, `Expected array with 2 buffer(s) but found 3`).
- A source that refuses a connection (a wrong password, an unknown host, a missing ODBC driver) adds to the reason that the connection is the one the last `apply` stored: after changing a variable, run `apply` again.
- A password written plainly into a `postgres` source's URL that breaks it (`postgresql://lena:p@ss/w:rd#1@host/db`) is refused by `apply` and `list`, with the way to write it, as the target's address is. Before, it applied and the run failed with `could not translate host name "ss" to address`, a part of the password in the reason.
- `apply` on a directory without a source file says to write one, as the README shows, which is the first step on an empty target too.
- A date's `infinity` or `-infinity` read through `odbc` from psqlODBC, which gives it as `0000-00-00`, fails the run naming the column: the connector reads dates as their text. Before, it arrived as the day of the run with the run `ok`.

## 0.4.1 (2026-11-23)

Fixed:

- A run whose target name `apply` changes while it loads, or whose table leaves the definition, fails and publishes nothing: `the target name changed to raw_erp.clients while this run loaded raw_erp.customers; nothing was published, the next run loads raw_erp.clients`. Before, it published into the old name, also when `apply` had given that name to another table, whose mirror then held the wrong rows with status `ok` (decision 53). It holds once every worker runs this version: a worker of 0.4.0 still publishes under a name it lost.
- A worker whose stderr fails once, on a full disk or a log stream that stalls, writes its lines again once the failure passes. Before, it stayed silent for good, and a later crash printed no traceback. A line that fails is lost (decision 52).

Changed:

- `rowvioli apply`, `apply --check` and `list` fail on a control character (C0, DEL, C1, U+2028, U+2029) in a source name, a source table, a key column, `target_schema` or `target_table`, and name the file, the setting and the name with the character as an escape such as `\x1b` (decision 39). A name already in a target keeps loading until the definition is applied again, which `apply` refuses until the name is changed. To leave it, give the table a clean `target_table`, apply, and drop the old tables by hand (docs/loading.md "What a person does by hand").
- `rowvioli status` (every column), the lines of `rowvioli apply` and every message a command stops with (a file or folder name in an error of `apply`, a connection key, a key file path, the refusal of a target) write a control character (escape, carriage return, DEL, C1) as `?`, as the lines of `work` do. A reason that quotes source data can no longer clear the terminal. What is stored and the JSON of `run` and `list` stay as they are.
- `rowvioli apply` accepts only ASCII digits in `max_age` and in `at`; an Arabic-Indic or full-width digit gets the usual message instead of the database's.
- A target address that does not start with `postgresql://` or `postgres://` says so (without printing the address) instead of `invalid connection option`. A target password with an unencoded `/` or `?` is refused before connecting, with the way to write it (`%2F`, `%3F`): such an address never worked, and the driver's message showed the password up to the `/`. A table that had a key and has none in the definition now fails with a reason that says so and names the ways out (put the key back, another `target_table`, or drop the change log and the mirror to load without a key), instead of `the key [] differs from the mirror's primary key`.

Added:

- Ctrl+C ends `work` and `run` with one line, `stopped by Ctrl+C, 2 runs ended`, instead of a traceback: the run processes are ended before the program exits with 130. The tables of the ended runs close as `worker lost`. SIGTERM keeps its meaning of letting the runs finish (decision 33). For this the run processes have a process group of their own: a signal sent to the worker's group (`timeout`, `kill -- -PGID`, `tini -g`) reaches the worker alone, and the runs end when the worker does. On Windows a run still gets Ctrl+C itself and may record it as its reason.
- `work` writes `✔ the target is reachable again after <seconds>s` once when an outage of the target ends, after the `⚠ the target is unreachable` line, so a log shows how long it lasted.

## 0.4.0 (2026-11-23)

Changed:

- The lines of `run` and `work` on stderr are the same at a terminal and in a log, and easier to read in both: date and time, a mark (`▶` started, `✔` ok, `✘` failed, `⚠` the target is unreachable), then a run's target table, `started`, `ok` or `failed`, its seconds and `+inserted ~updated -deleted` or the reason, in columns. `raw_erp.customers ok after 0.4s: 3 inserted, 0 updated, 0 deleted` is now `✔ raw_erp.customers            ok          0.4s  +3 ~0 -0`; a script that reads the old lines has to adapt. They are coloured by default, in a pipe, a file and a container log too, except when `NO_COLOR` is set and not empty, `TERM=dumb` or stderr is the systemd journal (decision 52).
- A control character in a target table name or in a reason (escape, newline, carriage return, DEL, C1) is written as `?` in the lines, so a name cannot clear the screen, set the window title or forge a line in the log (decision 52).

## 0.3.1 (2026-11-18)

Fixed:

- A NUL byte in a text value no longer fails the run with `invalid byte sequence for encoding "UTF8": 0x00`: it is removed while staging, for every connector. Text inside a list, a struct or a JSON value is not cleaned.

## 0.3.0 (2026-11-18)

Added:

- `rowvioli list` reads the source from the target where there is no `sources/` in the current directory and no `--definition`: it decrypts the stored connection with the worker key, so it runs on a worker's machine, which has the connector, the route to the source and no checkout. A new source is applied with an empty `tables` block, listed on a worker's machine and applied again. With `sources/` here or `--definition`, `list` works as before.

Fixed:

- `rowvioli run <source>` for a source applied with an empty `tables` block says ``erp has no tables; `rowvioli list erp` prints them``, and for a source no longer in the definition `erp is not in the definition any more`, instead of `erp is no source`.
- `rowvioli list` of a `file` source with a missing directory names the directory instead of `***`.
- `rowvioli list` of a source whose connection lacks a field says `the connection of source erp has no url` instead of `'url'`.

## 0.2.2 (2026-11-18)

Changed:

- `apply`, `apply --check` and `list` read the source files in the subfolders of the definition directory too; an error in one of them names it with its subfolder (`crm/crm.toml: ...`). A source file that was kept in a subfolder, a hidden one too, is therefore applied now: move it out of the directory to keep it disabled.

## 0.2.1 (2026-11-18)

Fixed:

- A password with a `[` written plainly in a URL of the definition no longer fails the run with `Invalid IPv6 URL`: the run goes on to connect, and the password is still scrubbed from every reason and error.

## 0.2.0 (2026-11-18)

Added:

- The README has a section "Try it in a minute": with Python and Docker, a CSV file and a throwaway Postgres, copy and paste give a first mirror and its history; a test runs the block.
- The README is short: what the program is, the start, "Try it in a minute", the guarantees and a paragraph per topic. The reference it held lives on pages under `docs/` (definition, loading, target, connections, commands, operation, connectors), word for word.
- The first mirror needs one variable, `ROWVIOLI_TARGET_URL`: `ROWVIOLI_KEY_FILE` falls back to `worker.key` in the current directory, and `apply` without a directory takes `sources`. The start is `key new`, `apply --init`, `work`, `status`.
- `run` and `work` stop at the start when the key file cannot be opened, and name the path and the reason. A missing one says to copy `worker.key` from where `rowvioli key new` was run; a key of the wrong pair fails each table with a reason that names both ways out. `apply` without `worker.pub` says that `rowvioli key new` creates it.
- Slips named: `apply` without a `sources` directory names where it looked; `run <name>` where the name is no source says so and suggests the source; a target address with a second `@` fails before connecting; `rows` that is no field name fails the run.
- The `rest` connector reads rows from a field of a wrapped answer: `rows = "data"` or `rows = "result.items"`.
- The `file` connector reads JSON files (`.json`, `.jsonl`, `.ndjson`, every column as `jsonb`) and patterns such as `orders_*.csv`, which read every matching file as one table; a file that lands later arrives on the next run. A pattern reads any number of files, 50 at a time (measured with 5000).
- `rowvioli key new --help` says what it writes. The `odbc` connector without the driver manager says to install `unixodbc`.

Changed (a working set-up can notice these):

- Update every worker before applying new tables. A new mirror has `numeric(p,s)` where the source has it (up to 38 digits, with a scale from 0 to the precision), so `137.00` stays `137.00`; DuckDB's `decimal(10,2)` arrives as `numeric(10,2)`. A worker of 0.1.0 fails on such a mirror (`column price has changed its type from numeric(10,2) to numeric`); going back to 0.1.0 needs `ALTER TABLE ... ALTER price TYPE numeric` on those columns, in the mirror and its change log.
- A mirror made by 0.1.0 keeps loading with nothing to do and keeps `numeric`, so a row loaded before shows `137` and one loaded after `5.50`; they compare equal. A target table with `numeric(10,2)` where the source has `numeric` loads the values that fit and fails on the first that does not, naming the column, the type and the value. "What a person does by hand" in `docs/loading.md` widens such a column.
- An option that a `postgres`, `odbc` or `rest` connector does not know (`incremental = "updated"` on `postgres`) fails the run and names the option and those the connector knows, whether it is set on the table or on the source; set on the source, it fails every table of it.
- A `type` one letter from `postgres`, `file`, `odbc` or `rest`, and `postgresql`, fails `apply` with a hint (`did you mean file?`) unless a connector of that name is installed where `apply` runs. A setting of three letters or fewer one letter from `key`, `log` or `at` (`kye`) fails like the longer ones, and two neighbouring letters swapped count as one edit (`fiel`, `max_aeg`).
- A source that delivers zero rows publishes when the table says `max_delete_share = 1.0`; without it the run still fails, and the reason says so.
- The `path` of a `file` connection stays readable in a reason; every other value of a connection is still hidden.
- A CSV skips no line before its header unless `skip` says so. A CSV with lines before its header needs `skip`.
- A CSV that splits into a single column fails unless `sep` is given. A CSV of one column needs `sep`.

Lower dependency floors, each tried with the whole suite (CI now runs it on the floors): `pyarrow>=19` (was 26), `pynacl>=1.5` (was 1.6), `duckdb>=1.5` (was 2), `arrow-odbc>=9.3.0` (was 10.7). `adbc-driver-postgresql>=1.13` and `httpx>=0.28` stay.

Fixed:

- The next run of a table closes the row of a run that died: `failed`, reason `worker lost`, with a finish time, instead of `running` for ever.
- An empty file fails and says that it is empty.
- A ragged CSV fails instead of losing its header or arriving as one column.
- A file name with `[`, `*` or `?` is no longer expanded a second time by DuckDB, which could read another file than the one named.
- A `numeric` with a negative scale, such as `numeric(5,-2)` (Postgres 15 and later), loads as `numeric` instead of failing with `Rescaling Decimal value would cause data loss`.
- A table whose target schema or table changes is new again: due at the next run, without the age, attempts and reason of the old name, since no mirror exists under the new name.
- A run whose connection to the target is lost ends within seconds of its worker reaching the target again, with `connection to the target lost`; before, it read its source to the end, and the retry could read it at the same time.
- `work` and `run` say an error of the target in one line, without the query that was sent.
- A run ended because its target connection was lost, or after `max_seconds`, keeps that reason in `runs` and the status, also when another worker's claim found it dead first; before, both could show `worker lost`.

## 0.1.0 (2026-11-17)

First release.

- Commands: `init`, `key new`, `list`, `apply` with `--check` and `--init`, `run`, `work`, `status`.
- Connectors: `postgres`, `file` (CSV, Excel, Parquet), `odbc`, `rest`.
- Core: table lock, staging, checks, diff, publishing, mirror and change log, encrypted connections, the status view, retry.
- History: the change log `<table>__log` and the view `<table>__history` over it.
- Per table: target names (`target_table`, `target_schema`), load times (`at` with `timezone`).
- Limits: per worker, per source, per target.

There is no migration of the `_rowvioli` schema between versions yet. The program refuses a target with another schema version.

Known limits and open points are in `docs/open-points.md`.
