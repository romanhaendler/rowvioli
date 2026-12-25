# Operation

Running rowvioli: the definition's repository, a worker as a service and what it says, the target with its rights, and deploying while loads are running.

The same command at every size:

| Size | What runs | What is added |
|---|---|---|
| One machine, no service | cron starts `rowvioli run` every minute | nothing |
| One worker as a service | `rowvioli work --slots 4` | a service to supervise |
| Several workers | the same on more machines | nothing else changes |

## The definition

```
etl-definition/
  sources/
    erp.toml
    crm.toml
    weather.toml
  worker.pub         public key for encrypting connections
  pyproject.toml     names the program as a dependency, for apply
  uv.lock            pins its version
```

[examples/definition](../examples/definition) is a template, with a GitLab pipeline.

- A merge request is the only way to change a source. Its pipeline runs `rowvioli apply --check sources/`.
- The pipeline runs `rowvioli apply sources/` after the merge. The organisation's secret manager injects the secrets as environment variables.
- The pipeline needs access to the target. It needs no driver and no route to any source.
- Every run records a hash of the definition it ran with.

## A worker

To be set up once: the program with its connectors, for example `uv tool install "rowvioli[file,odbc,rest]"`, and the drivers they need.

```
/etc/rowvioli/env          ROWVIOLI_TARGET_URL and ROWVIOLI_KEY_FILE
/etc/rowvioli/worker.key   the private key, readable only by the service user
```

```ini
# systemd service for a worker
[Unit]
StartLimitIntervalSec=0

[Service]
User=etl
EnvironmentFile=/etc/rowvioli/env
ExecStart=/home/etl/.local/bin/rowvioli work --slots 4
Restart=always
RestartSec=5
# as long as max_seconds, so running tables can finish
TimeoutStopSec=3600
# SIGTERM to the worker only, so its run processes are not ended with it
KillMode=mixed
```

`ExecStart` needs the program's absolute path: `uv tool install` puts it into `~/.local/bin` of the user who installed it (`command -v rowvioli` shows where). `RestartSec` and `StartLimitIntervalSec=0`, which belongs under `[Unit]`, where systemd reads it, are there because a worker started while the target is down exits with 1 at once (`Failed to connect: ...`, so a wrong address is seen at the first start); only a worker that has connected once retries every two seconds. Without them systemd restarts it five times within a second and then leaves the service failed, which a target that comes up a minute later does not undo.

- **A worker says what it does**, one line per event on stderr, the same line wherever stderr goes: local date and time, a mark (`▶` started, `✔` ok, `✘` failed, `⚠` the target is unreachable), then the text. A run's line has columns: the target table, as wide as the longest target table name in scope, `started`, `ok` or `failed`, the time since its claim (in tenths of a second under a minute, as `5m 12s` or `1h 3m` from there), then the counts (`+inserted ~updated -deleted`, each with thousands separators and right-aligned in a column of 11) or the reason. The counts are rows of the mirror, also in `_rowvioli.runs`: a column that leaves the mirror gives a `U` in the change log for every row that had a value in it, and none of those counts as updated unless another column of its row changed. A rename counts no row. A table without a key counts the copies of rows added as inserted and the copies taken away as deleted; one whose key the definition changed, and one without a key that loses more than half of its rows or has a column widened in this run, is replaced as a whole: every old row counts as deleted and every new one as inserted. A run that read only what changed (`changed_at`) says so after the counts, `what changed since 2026-12-25 08:56:35+00:00`, and in the JSON of `run` as `read_from`. `run` writes the start and end lines of its runs, not the worker's start line. A worker with nothing to do writes no line, and `rowvioli status` shows what is due when. Nothing is stored and nothing is configured: the lines are for a person at a terminal and for the log system you already have (journald, Docker), and what happened to a table stays in `_rowvioli.runs`. At a terminal the worker first shows its mascot.

  ```
  2026-11-12 14:03:00   worker mac:4711 started with 4 slots on dwh
  2026-11-12 14:03:01 ▶ raw_shop.orders  started           run 17
  2026-11-12 14:03:01 ✔ raw_shop.orders  ok          0.4s           +0          ~3         -10
  2026-11-12 14:03:03 ▶ raw_crm.contacts started           run 18
  2026-11-12 14:03:05 ✘ raw_crm.contacts failed      2.1s  62 % of the rows would be deleted, more than max_delete_share = 0.5 allows: the source table may have been replaced or emptied; if so, max_delete_share = 1.0 on the table lets one run through
  2026-11-12 14:05:40 ⚠ the target is unreachable, connecting again every two seconds: …
  2026-11-12 14:05:52 ✔ the target is reachable again after 12s
  2026-11-12 14:09:12   stopping, 1 run finishes
  ```

  The lines are coloured, in a pipe, a file and a container log too: the time dim, a `✔` line green, a `✘` line red, a `⚠` line yellow. `NO_COLOR=1` (any non-empty value, `NO_COLOR=0` too) or `TERM=dumb` switches the colour off and leaves the lines as they are. Under cron, the mail or log file gets the colour codes unless `NO_COLOR` is set. A worker whose stderr is the systemd journal, as it is for a service by default, writes no colour: `journalctl` strips escape codes in its usual view, but the journal keeps them, and `journalctl -o json` hands such a message to a log shipper as an array of bytes. The legacy Windows console prints the escape codes as text; set `NO_COLOR=1` there.

  Control characters in a table name or a reason are written as `?`; `rowvioli status` and the error messages of `list` and of a refused target do the same. What is stored and what is JSON stays as it is.

  Output never ends a worker or changes the exit code of `run`. A line that cannot be written, to a pipe whose reader is gone, to a full disk, or to a stderr that does not block and is full, is lost, and the next line is tried again, so a worker speaks again once the failure passes. A stderr that blocks and whose reader stalls is another matter: the worker waits in its write until the line is read, and meanwhile starts no run, ends none past its `max_seconds` and acts on no Ctrl+C or SIGTERM; its runs go on. So give a worker a log stream that does not block, such as Docker's `--log-opt mode=non-blocking`, which drops lines when its buffer is full, rather than one that can stall.

  A failure carries the reason of the status view; `worker lost` and `ended after max_seconds` are failures too. A run process that fails before it claims a table, where no reason can be stored, says its cause on the line, by the rule of every reason: `a run process ended with exit code 1 before it claimed anything: cannot execute UPDATE in a read-only transaction` (a role with `default_transaction_read_only`), `the target has schema version 8, this program works with version 7` once another version's `init` has run, or `connection to the target lost` where the target restarted; a worker writes a cause that stays once, and again only when it comes back after a round in which no start failed, no run process died before its claim and every one started has claimed its table, and starts the next run process after two seconds, as `run` says `connection to the target lost` for a restart at its start. `the target is unreachable` is written once per outage, and `the target is reachable again after <seconds>s` once when it ends, so a log shows how long it lasted. A target that has not answered a question of the worker for 60 seconds, behind a paused host or a firewall that drops packets, is unreachable as a refusing one is: the line ends `it gave no answer for 60 seconds: it cannot be reached, or a statement waits for a lock there (pg_stat_activity shows it)`, as a question that waits a minute for a lock, during an `init` that upgrades the schema, is told the same way, and each attempt to connect again waits as long. While a question waits, a run past its `max_seconds` is ended once the answer or the minute has come. `run` has neither line: it fails on an unreachable target, with `the target gave no answer for 60 seconds` on a silent one, as `status`, `apply` and `list` from the target do, with exit code 1; once it has begun, it still prints its JSON, with each table in flight answered as failed with that cause (`connection to the target lost`), and exits 1. A run process that cannot be started, under a limit of processes or of open files, is one that failed before its claim, with the system's words and the way out: `a run process could not start: [Errno 24] Too many open files: a limit of open files stopped the run process; raise it (ulimit -n, LimitNOFILE of a systemd unit, a container's nofile ulimit)`, and a table's reason `Too many open files` with the same words. A limit of processes or threads (a container's pids limit, `TasksMax` of a systemd unit, `ulimit -u`) is named as one, with the way out, also when it stops a run process that has started: `a run process could not start: [Errno 11] Resource temporarily unavailable: a limit of processes or threads stopped the run process; raise it (a container's pids limit, TasksMax of a systemd unit, ulimit -u)`, and a table's reason `can't start new thread` with the same words. A run process ended by a signal before its claim names it; SIGABRT, which Python sends itself when it cannot start a thread, names the limit as the likely cause: `a run process ended by SIGABRT before it claimed anything; likely a limit of processes or threads stopped the run process; raise it (…)`. A limit that fails only some starts lets the others claim their tables in between, so it is one cause, whether a start failed, the thread of a start, or a run process died before its claim while it holds: written once, not after each claim. A run process a signal ends after its claim fails its table with the signal, `the run process was ended by SIGKILL; the system ends a process so when memory runs out: give the worker more memory, or fewer slots`; `worker lost` stays for a run whose worker died with it, which another worker's claim closes. `run` starts nothing more after either kind of failure before a claim, exits 1, and answers each table it did not try as failed with the first such cause as its reason, in its lines and its JSON (`✘ raw_erp.orders  failed  0.0s  a run process could not start: [Errno 24] Too many open files: a limit of open files …`). Run processes keep their stderr discarded, so no driver message from a source can carry a connection value into a log, and what a library writes to their stdout is dropped too; a line a library writes there before the run takes its stdout, which the worker does not understand, is skipped. A run's claim whose `max_seconds` the worker cannot read, from a newer version installed under a running worker, is bounded by the default, 3600 seconds. A run process that has answered and does not end, because a library leaves a thread or an exit handler behind, is killed 5 seconds after its answer, which stands. The line for an unreachable target keeps the driver's message as one line, like a reason, with the password of `ROWVIOLI_TARGET_URL` replaced by `***`.
- **`rowvioli status` shows what is**, without `psql`. It prints the status view as a table; the `due` column says `now` or `in 20m`. The `age` counts from the moment the read of the rows began. The column `late` is the age above the maximum age and empty while the promise is kept; it is filled whatever the status, so a long run and a failing table do not hide it. Late is the one thing to alarm on. The last column shows the reason of a failure, the progress of a loading table, or a warning, in that order, and the warning says why a table is or will be late. Three warnings exist. `runs usually take 2m 28s, so the mirror gets 5m 6s old before the next run can publish: more than max_age 5m` says that twice the usual run time and the ten seconds a worker needs to take the table do not fit into the maximum age, so the table is late in every cycle: it shows from the first slow run on, late or not, and the way out is to raise that table's `max_age`, to make its read faster, or to give the worker more slots. Such a table is due again the moment it publishes, so by the claim order it stays ahead of tables that could keep their `max_age`; with too few slots those wait and get late. `due for 24m, waiting for a free slot of its source: parallel = 1` says the table is late because as many tables of its source are loading as `parallel` allows: raise `parallel`, if the source can take it. `due for 24m and no worker took it: none is running (start rowvioli work), every slot is busy, or a worker's output says why` says the table is late and nobody loads it although its source has a free slot: no worker runs, or every slot of the workers is busy or `max_running` is reached, and the way out is to start a worker or give it more slots; or a worker cannot start its run processes, and its output says `a run process could not start`: raise the limit of processes or open files it runs under. A table that is slow and late shows the first, and a failed table its reason. It computes nothing the views `_rowvioli.status` and `_rowvioli.freshness` do not. `rowvioli status --check` prints only the tables that are `failed` or late, or have been due for longer than `--grace` (five minutes unless `--grace 30m` says otherwise) without loading, in the same form, and exits 1 if there are any; with none it prints nothing and exits 0, and a table that is loading breaks it only when it is late. `--grace` covers only a table that is due and not late (a late table breaks the check at once): a table that is `failed` breaks it at its first failure, so a probe that asks every minute pages also for a failure that its retry after a minute would have mended. Plain `status` exits 0 whatever the state. An unreachable target exits 1 with the message on stderr, as with every command. From cron, which mails what a job prints:

  ```
  ROWVIOLI_TARGET_URL=postgresql://etl@pg01/dwh
  */10 * * * *  rowvioli status --check --grace 15m
  ```

  Cron starts with an empty environment, so the variable is set in the crontab; without it the command exits 1.

  A table that is `new` is due at once but has no time to be late for, so it breaks the check only after it has been attempted.
- A worker has no checkout and no file that describes a source. A new source needs no change on any worker. `rowvioli list` run on a worker's machine, where there is no `sources/`, reads the source from the target with the worker's key.
- Source passwords are not on the worker. They are inside the encrypted connections in the target and are decrypted when a run starts.
- Test and production are separate targets with their own workers, their own key pair and the same definition.
- Whoever runs containers can build an image from the program and the drivers, starting from [examples/Dockerfile](../examples/Dockerfile). It is not required. Its log gets the coloured lines, which `docker logs` shows as colour; for a log collector that does not render them, set `NO_COLOR=1`. Give the container a restart policy (`restart: always` in Compose, `docker run --restart unless-stopped`) and never one that gives up after a few tries: a worker that starts before its target exits at once, as for the unit above, and must be started again until the target is there.

## The target

The target is exactly one database. Mirrors and bookkeeping have to be in the same database, because both are published in one transaction.

- **A cluster with failover.** The address names all nodes and asks for the one that accepts writes: `postgresql://etl@pg01,pg02/dwh?target_session_attrs=read-write`. Without `target_session_attrs` libpq takes the first node that answers, a standby too.
- **Moving onto existing tables.** A table already there under a mirror's name is taken over when its columns, their types and its primary key are those of the source ([Target schema](target.md#target-schema)). Its rows change only where a change log keeps them. With a change log, the first run begins it with the table as it found it, at the moment of the claim, and then deletes the rows the source does not have and overwrites those that differ, as any run; the history view shows the table as found until that run's publish, and the note of the first column's record in `_rowvioli.columns` says it was taken over. Without one (`log = false`, or no key) the first run stops before it deletes or overwrites a row, naming how many of each (`raw_erp.customers exists and rowvioli has not published it, and without a change log its first run would lose rows it changes: 11 of its rows the source lacks and 5 differ from the source's; max_delete_share = 1.0 on the table lets one run through, or give the table another target_table`); a table as the source has it, or one the run only adds to, loads. Before 0.10.1 the first run brought the rows to the source's and said it only in its counts, and `max_delete_share = 0` stopped it only for the deletes, never for the rows it overwrote. A table whose columns, their types or primary key differ from the source's, or that another table inherits from, stops before anything changes, naming each difference (`raw_erp.customers exists and rowvioli has not published it, which takes such a table over only where its columns, their types and its primary key are those of the source and no table inherits from it, and changes none of them; here column fax is not in the source: make them the source's, or give the table another target_table`): the run never alters such a table, a column it lacks included. A table or view of your own named `<table>__log` or `<table>__history` stops it with `is not rowvioli's change log` (rename yours, or give the table another `target_table`), and a consumer's foreign key onto the table holds: a row the source changes is updated in place. A unique index of yours on a column that is not the key stops a run in which the source swaps values between rows, since Postgres checks it row by row: make it a constraint `UNIQUE ... DEFERRABLE` ([A consumer's unique index](target.md#target-schema)), an `EXCLUDE` constraint likewise.
- **A bookkeeping rebuilt** (the schema `_rowvioli` dropped, then `init` and `apply` again) knows no mirror as published. A mirror with a change log goes on as before. One without (`log = false`, or no key) is taken over as a table found there (above): its first run stops where the columns differ from the source's, naming them, or where it would delete or overwrite a row, naming how many, and loads where the mirror is as the source has it or the run only adds rows. For many such tables, `max_delete_share = 1.0` in the source's settings for one `apply` and one round of runs lets each through; then take it out and `apply` again.
- **Several target databases.** Each gets its own workers and its own definition.
- **Consumers on replicas** see only published states.
- **A backup with `pg_dump`** of the whole database keeps all a run needs: the mirrors, change logs and history views with their grants, the comments on `_op` and the record of the columns; a run against the restored database goes on as before. While a dump reads, rows load as usual, and a run that would change columns gives up after 10 s, since the dump holds its share lock to the end; the next run after the dump makes the change.
- **Was it as fresh as promised?** `_rowvioli.freshness` says for each table which share of the last 30 days its mirror was within its `max_age`, and its worst age, both counted from the read ([Freshness](target.md#freshness)). It measures the whole time with the `max_age` of today: a table whose `max_age` was changed is measured as if it had always had the new one. Load times (`at`) are not part of it, only `max_age`. It reads the successful runs of `_rowvioli.runs` and stores nothing, so runs deleted from it count as time without a publish (whoever deletes old runs keeps at least the last 31 days, and each table's last `ok` run before them), a table that leaves the definition and comes back counts the whole time away as late (the view looks only at `runs`), and before a table's oldest successful run left there nothing is measured: a bookkeeping rebuilt by `init` measures from its first run.
- **Old runs.** `_rowvioli.runs` grows by one row per run and the program deletes none. This is safe while workers run, as the owner of the table; it keeps what the freshness view reads, the last 31 days and each table's last `ok` run before them:

  ```sql
  DELETE FROM _rowvioli.runs r
   USING (SELECT "table", max(run) AS run FROM _rowvioli.runs
           WHERE status = 'ok' AND finished_at < now() - interval '31 days' GROUP BY 1) last
   WHERE r."table" = last."table" AND r.run < last.run AND r.finished_at < now() - interval '90 days';
  ```
- **A connection pooler** in front of the target works in session mode only. One in transaction mode is refused at the start of every command, before anything is claimed ([Failures](target.md#failures)).

Rights in the target:

| Who | Needs |
|---|---|
| The pipeline that runs `apply` | to write the definition |
| The workers | to read the definition (`rowvioli list` run there without `sources/` reads `_rowvioli.sources` and `_rowvioli.meta` with the worker's role), to write what they experienced, to create and write the mirrors, and to write the record of the columns: `SELECT, INSERT, UPDATE, DELETE` on `_rowvioli.columns` and `SELECT, INSERT` on `_rowvioli.columns__log`; a run reads `columns__log` for the text to put back when the comment on a change log's `_op` is lost. `SELECT` on `_rowvioli.freshness` lets `rowvioli status` under the worker's role show `kept`. A table with `log_keep` needs `DELETE` on its change log where somebody else owns it; without it every publish fails, naming the log and the right. Without these every publish fails with `permission denied for table columns: the worker's role lacks a right on _rowvioli.columns, which rowvioli init printed with the upgrade to version 4 (docs/operation.md "The target")` (or `columns__log`). A mirror or change log that another role made, of which the worker's role is no member, stops the run before its first statement where the run must change their columns or lacks a right on them that writing rows needs; the reason names the owner and the statements that give them to the worker's role, `… a run needs the rights of their owner: the mirror, its change log and its history view must belong to the worker's role, or to one it is a member of: ALTER TABLE "raw_erp"."customers" OWNER TO "worker"; …`. |
| Whoever may request a load, for example an application of your own | to read the status view, to write `requested_at` and nothing else; to see progress, membership in `pg_read_all_stats` |
| Consumers | to read the mirrors and, for history, the views `<target table>__history`. A view is a plain view and runs with its owner's rights, so the right to read it is enough; the change log needs none. Default privileges on tables cover views. A grant on a history view given by name stays when a run builds the view anew ([Target schema](target.md#target-schema)). To tell a quiet source from a worker that is gone, `USAGE` on `_rowvioli` and `SELECT` on `_rowvioli.status`: that gives the view and nothing else in the schema (`tables`, `runs` and the connections stay closed). To see how fresh each table was, `SELECT` on `_rowvioli.freshness` as well, likewise a plain view. |
| Auditors, and consumers who want to know which columns a table had | `USAGE` on `_rowvioli` and `SELECT` on the view `_rowvioli.columns__history`, and nothing else: the view is a plain view and runs with its owner's rights, so `columns` and `columns__log` stay closed. The view shows the columns of every table of the target, in every schema, and its notes name indexes, constraints and roles with grants: give it to whom may know them. |

The same as SQL, for the roles `pipeline`, `worker`, `requester` and `consumer` and a target database `dwh`. It was tried out with exactly these statements:

```sql
-- the pipeline that runs apply
GRANT USAGE ON SCHEMA _rowvioli TO pipeline;
GRANT SELECT, INSERT, UPDATE ON _rowvioli.sources, _rowvioli.tables, _rowvioli.meta TO pipeline;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA _rowvioli TO pipeline;

-- the workers
GRANT USAGE ON SCHEMA _rowvioli TO worker;
GRANT SELECT ON _rowvioli.sources, _rowvioli.tables, _rowvioli.meta, _rowvioli.status TO worker;
GRANT UPDATE ON _rowvioli.tables TO worker;
GRANT SELECT, INSERT, UPDATE ON _rowvioli.runs TO worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA _rowvioli TO worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON _rowvioli.columns TO worker;     -- from version 4, which `rowvioli init` prints
GRANT SELECT, INSERT ON _rowvioli.columns__log TO worker;
GRANT SELECT ON _rowvioli.freshness TO worker;          -- from version 5, which `rowvioli init` prints: kept in status
GRANT CREATE ON DATABASE dwh TO worker;                -- or, for a target schema created beforehand, GRANT CREATE ON SCHEMA raw_erp TO worker

-- whoever may request a load (add pg_read_all_stats for progress)
GRANT USAGE ON SCHEMA _rowvioli TO requester;
GRANT SELECT ON _rowvioli.status, _rowvioli.tables TO requester;
GRANT UPDATE (requested_at) ON _rowvioli.tables TO requester;

-- consumers: what the workers create from now on, and what exists
ALTER DEFAULT PRIVILEGES FOR ROLE worker GRANT USAGE ON SCHEMAS TO consumer;
ALTER DEFAULT PRIVILEGES FOR ROLE worker GRANT SELECT ON TABLES TO consumer;
GRANT USAGE ON SCHEMA raw_erp TO consumer;                  -- for a schema that exists already
GRANT SELECT ON ALL TABLES IN SCHEMA raw_erp TO consumer;   -- and its tables
GRANT USAGE ON SCHEMA _rowvioli TO consumer;                -- optional: to read the status; without it a stopped mirror looks like a quiet source
GRANT SELECT ON _rowvioli.status TO consumer;
GRANT SELECT ON _rowvioli.freshness TO consumer;            -- optional: how fresh each table was in the last 30 days
GRANT SELECT ON _rowvioli.columns__history TO consumer;     -- optional: which columns a table had at a moment
```

A role without `USAGE` on `_rowvioli` is told the two lines a reader of the status needs: `permission denied for schema _rowvioli: a role reads the status with GRANT USAGE ON SCHEMA _rowvioli TO <its role>; GRANT SELECT ON _rowvioli.status TO <its role>`.

A worker needs `CREATE` on the database only to create the schemas of the target tables. With the schemas created beforehand, `GRANT ALL ON SCHEMA raw_erp TO worker` replaces it. Default privileges apply to objects the role named in `FOR ROLE` creates, so name the worker's role there.

**All workers of a target run the same drivers.** The types a table gets follow what the driver delivers, so they would depend on the worker that loads it. A run that changes columns under another version of the program or of the driver than the table's last successful run had records the changes `by = reader`, with both versions ([The columns table](target.md#the-columns-table)); it does not stop.

The program creates no roles. Whoever can write the definition decides what is loaded, so that right belongs to the pipeline alone. A small set-up can use one user for everything.

## Deploying while loads are running

| Change | Running tables | Takes effect from |
|---|---|---|
| Changed definition | keep running untouched | the next table a worker starts |
| New source or table | keep running untouched | at once. It has never been attempted and is therefore due. |
| New password | keep running untouched | the next table of that source |
| New connector | keep running untouched | when it is installed on every worker. Install first, then apply the source that uses it. |
| New program version | run to completion, each within `max_seconds` | installed in place (`pip install -U`, `uv tool upgrade`): every run process the worker starts from then on, since each is a new process, while the worker keeps its own code until its restart. A new image or environment: the restart of the worker. On SIGTERM it starts nothing new, waits for its runs and exits. A version with a new schema version of `_rowvioli`, such as 0.11.0 with version 9, loads only after `rowvioli init`, and a worker of before refuses the target from then on (below). |

On Windows the stop signal is Ctrl+Break instead of SIGTERM.

Between an upgrade in place and its restart, a worker runs the old code and its run processes the new. A line of a new run process that the old worker does not know is skipped (by a worker of 0.10.0 or later), and the run's answer and line then come from its row in `_rowvioli.runs`. Restart the workers soon after such an upgrade.

`run` answers SIGTERM as it answers Ctrl+C (below): it ends its run processes, writes `stopped by SIGTERM, 2 runs ended` and exits with 143. Nothing is recorded: its tables close as `worker lost` and load at the next start. Only `work` lets its runs finish.

Ctrl+C (SIGINT) is the opposite of SIGTERM, for `work` and for `run`: nothing waits. The run processes have a process group of their own, so at a terminal only the worker gets the signal (on Windows a run gets it too and may record it as its reason). It ends its run processes, writes one line, `stopped by Ctrl+C, 2 runs ended` (`1 run ended` for one), and exits with 130, without a traceback. It notices the signal within two seconds, also while the target does not answer: the worker waits for the target in a thread of its own and leaves that question unanswered. SIGTERM ends a `work` that waits for the target as soon, once its runs have ended. Nothing is recorded: the tables of the ended runs close as `worker lost`, as after a hard kill, and are retried after the pause. `run <source>` interrupted while it requests its tables, before its loop starts, ends the same way, with `stopped by Ctrl+C, 0 runs ended` and 130. Ctrl+Z stops the worker alone: its runs go on, and it hears of them after `fg`.

**A worker of the older version** loads nothing once `init` has run: it refuses the target at its start with `the target has schema version 9, this program works with version 8` (0.10.1; `… with version 7` from 0.10.0, `… with version 6` from 0.9.3) and exits with 1; the hint `install it here too` comes only from 0.10.1 on. One left running writes once `a run process ended with exit code 1 before it claimed anything: the target has schema version 8, this program works with version 7`, and only when a table next falls due, so it may be silent for a while after `init`; it stays running, so it is stopped by hand. A run it had claimed before `init` finishes and publishes. `init` says nothing of workers or runs still in flight: stop or update every worker before it. `rowvioli status` of the older version still reads the target, and so does its `list` from a definition directory; its `list` from the target refuses it. This holds for each step below.

**From version 8 of `_rowvioli` (0.10.1) to 9.** Version 9 adds the columns `changed_at` and `whole_at` to `_rowvioli.tables` and `read_from` to `_rowvioli.runs`, for tables that read what changed (decision 61), and replaces the view `_rowvioli.status` in place, so grants on it stay. Stop the workers of before, install the new version, run `rowvioli init` once, as the owner of `_rowvioli.runs` or a superuser, start the workers. It prints no `GRANT`, changes no mirror, and no table loads differently until its definition says `changed_at`.

**From version 7 of `_rowvioli` (0.10.0) to 8.** Version 8 replaces the view `_rowvioli.status` in place, so grants on it stay, and so do the options a person set on it (`security_invoker`, `security_barrier`, which a consumer's row-level security needs), which `init` sets again in the same transaction: the warning of a late table that no worker took, `due for 24m and no worker is free to take it`, read as if every slot were busy also where a worker could not start its run processes, and now names the three causes, `due for 24m and no worker took it: none is running (start rowvioli work), every slot is busy, or a worker's output says why`. Install the new version on every worker, then run `rowvioli init` once, as the owner of `_rowvioli.runs` or a superuser as above; it prints no `GRANT`. A target of version 6 (0.9.3) is brought to 8 by the same one call, both steps in one transaction: `the schema _rowvioli is brought from version 6 to 8`, and what the paragraph below says of 6 to 7 holds, with 8 in place of 7 in the messages. `init` waits for the claims under way, milliseconds, and for no run; a worker whose run processes wait for an `init` that holds the schema longer says so once, `run processes are waiting for an init under way, which holds the schema _rowvioli: they claim once it has finished`. A run process of 0.10.0 or before that had read the version just before `init` could still claim one table after it; from this version on a run process reads the version again in its claim, after an `init` under way has finished, so none claims a table once an `init` of a later version has run.

A program refuses a target of a newer schema version than its own with the way out, `the target has schema version 9, this program works with version 8; a newer rowvioli brought it there: install it here too (rowvioli --version shows the one installed here)`. `rowvioli status` reads a target of another version all the same, and says so in one line on stderr, `the target has schema version 7, this program works with version 8: what status shows may lack what version 8 added`; what it prints and its exit code, with `--check` too, stay as they are. A role that may read only the status view cannot read the version, and is told nothing.

**The first runs after the upgrade change column types.** The columns of a Postgres source that 0.10.0 gives their type (`numeric[]`, `money[]`, `inet`, the ranges and more) and those 0.10.1 adds (a domain over `inet`, a range or `numeric[]`, which arrived as text, a range of dates, a `regproc[]`) change their type in the mirror at the first run of the new version. A consumer's object on such a column stops that table's runs, with a reason that names each, until it is dropped or changed: a view, an index on an expression or with a condition (a partial index), an index with an operator class of text (`text_pattern_ops`), a check, exclusion or foreign key constraint, the column's default, and a unique index or constraint whose values the type makes one (`10.0.0.1` and `10.0.0.1/32` as `inet`). A consumer's view over a history view (`... FROM raw_erp.customers__history`) stops them when any column of that table changes its type, also one the view does not read, since the run creates the history view again ([Target schema](target.md#target-schema)). Going from 0.9.3 straight to 0.10.1 keeps the history of a range of dates under its column's name, where the way over 0.10.0 retires that column in the change log.

**From version 6 of `_rowvioli` (0.9.3 and before) to 7.** Version 7 changes no object of `_rowvioli`; it exists so that a worker of 0.9.3 or before refuses the target. Such a worker delivers the columns of a Postgres source that 0.10.0 gives their type (`numeric[]`, `money[]`, `inet`, the ranges and more) as text: left running beside a worker of 0.10.0, a forgotten machine or a unit its supervisor starts again, it would turn them back into text at each of its runs and the next run of 0.10.0 would give them their type again, each turn writing rows and leaving a retired column in the change log, so that the history under the column's name splits, and a table without a change log would stop with a `DROP COLUMN` of the column 0.10.0 made. Install the new version on every worker, then run `rowvioli init` once, as the owner of `_rowvioli.runs` or a superuser as above: until then the new version refuses version 6 (`the target has schema version 6, this program works with version 7; rowvioli init brings it to 7`). `init` prints no `GRANT` and waits for no run. A run of 0.9.3 claimed before `init` publishes the columns as text, as they were, and the next run of the new version gives them their type in place. `rowvioli status` of either version reads the other's target.

**The way back.** The steps on `_rowvioli` from 6 to 7 and from 7 to 8 change only the version and the words of the status view, and the one to 9 adds three columns, but the first run of the new version changes the column types of mirrors (above), which an older version undoes at the cost of the history: after `init` a program of 0.9.3 refuses the target, and with `schema_version` set back by hand its first run turns each typed column back into text, the typed values go into a retired column of the change log (`ip__3`) and the history under the column's name is cut there. So the way back is a dump of the target taken before `init` (`pg_dump`), restored, losing what was loaded since; never point an older program at an upgraded target by setting the version back by hand.

**From version 5 of `_rowvioli` (0.7.0 and before) to 6.** Version 6 adds the columns `read_at` and `usual_run` to `_rowvioli.tables` and replaces the views `_rowvioli.status` and `_rowvioli.freshness` in place, so grants on them stay: the status view gets `read_at`, `usual_run`, `late` and `warning` as its last columns. `init` fills the two columns for every table that has been published (`loaded_at` is set) from its last successful run in `_rowvioli.runs`: `read_at` is the run's `started_at` and `usual_run` its duration. A published table without such a run takes `loaded_at` as `read_at` and has no usual run time until its next run; a table never published has neither. So no table looks fresher or later than it is on the first day. `init` prints no `GRANT`: there is no new object. Install the new version on every worker, then run `rowvioli init` once, as the owner of `_rowvioli.runs` or a superuser as above. A worker of 0.7.0 refuses version 6, and the new version refuses version 5 until `init` has run, so every worker is updated with this release, and so is every machine that runs `rowvioli status --check`: the `status` of 0.7.0 against version 6 shows no `late`, and its check does not break on a late table; one forgotten through `init` loads nothing and says so once, as above. A run it had claimed before `init` finishes and publishes, but it does not write `read_at` or `usual_run`: the table then counts its age from the older read until its next run on the new version.

**From version 4 of `_rowvioli` (0.5.2 and before) to 5.** Version 5 adds two columns to `_rowvioli.tables`, an index on `_rowvioli.runs` and the view `_rowvioli.freshness`. Install the new version on every worker, then run `rowvioli init` once, as the owner of `_rowvioli.runs` or a superuser as above. It prints one `GRANT`, which the program does not give: `GRANT SELECT ON _rowvioli.freshness TO worker;`, for the column `kept` of `rowvioli status` under the worker's role. Without it loading goes on, and `status` under that role shows `kept` empty, as it does for a table never published and for a target still at version 4: an empty `kept` has these three causes. A worker of 0.5.2 refuses version 5, and the new version refuses version 4 until `init` has run, so every worker is updated with this release. A worker of 0.5.2 forgotten through `init` damages nothing: it writes `a run process ended with exit code 1 before it claimed anything: the target has schema version 5, this program works with version 4` once, stays running and loads nothing, so a supervisor sees nothing wrong with it: it is stopped by hand. A run it had claimed before `init` finishes and publishes.

**From version 3 of `_rowvioli` (0.4.1 and before) to 4.** Version 4 adds the columns table with its change log and history view, and the version of the program and of the driver to `runs`. Install the new version on the workers, then run `rowvioli init` once, as the role that owns `_rowvioli.runs`, which is the one that ran the first `init`, or as a superuser: the step alters that table, which Postgres allows only its owner, and creates tables in `_rowvioli`, which get that owner also when a superuser runs it. Rights granted to another role are not enough: `init` then fails, names the owner and changes nothing (`_rowvioli belongs to the role etl_owner: run rowvioli init as etl_owner or as a superuser; nothing was changed`). It brings the target to version 4, changes nothing else, and prints the two `GRANT` statements above, with `worker` standing for the role of your workers; give them to that role, which the program never does:

```
the schema _rowvioli is brought from version 3 to 4; a worker's role needs these rights on its new objects, which the program does not grant (worker stands for that role):
GRANT SELECT, INSERT, UPDATE, DELETE ON _rowvioli.columns TO worker;
GRANT SELECT, INSERT ON _rowvioli.columns__log TO worker;
the schema _rowvioli is ready in the target
```

A worker of 0.4.1 refuses version 4 (`the target has schema version 4, this program works with version 3`) and every command of the new version but `init` and `status` refuses version 3 (`the target has schema version 3, this program works with version 4; rowvioli init brings it to 4`), so stop every old worker before `init` and start the new ones after the grants. An old worker forgotten through `init` damages nothing: each of its run processes refuses version 4 before it claims a table, and it writes `a run process ended with exit code 1 before it claimed anything` several times a second, without a pause, until it is stopped; a run it had claimed before `init` finishes and publishes as it would have. A target that `init` builds new is of version 4 and prints nothing more than that it is ready. The first run after the upgrade records every table's columns as `found`, but what it changes, which it records by its cause (`reader`, since the version before recorded none) and notifies; a table that was stuck on a missing column or a changed type resolves by itself if it has a change log. A table that was stuck on a primary key other than the definition's resolves too: a primary key a person changed is put back, a key the definition changed is taken, and where nothing in the target tells which, the run says the statement that does ([A key](loading.md#columns)).

There is no way back to 0.4.1 after `init`: no step brings version 4 back to 3. Who may want it takes a dump of the target before `init` (`pg_dump`) and restores it to go back, losing what was loaded since. Two `init` at once, from containers on several replicas, are one: the second waits for the first and then finds the target ready. Ctrl+C on `init` rolls its step back and says `init was interrupted; nothing was changed`.

From 0.1.0, update every worker before applying new tables: a mirror that a new worker creates has `numeric(p,s)` where the source has it, and a worker of 0.1.0 fails on it with `has changed its type from numeric(10,2) to numeric`. Going back to 0.1.0 needs `ALTER TABLE ... ALTER <column> TYPE numeric` on such columns, in the mirror and its change log.

A worker that is killed hard takes its runs with it. They show as `worker lost` and are retried after the pause.
