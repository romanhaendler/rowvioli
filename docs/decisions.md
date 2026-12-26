# Decisions

Every decision of the concept with its reason, its price and what was rejected. The order follows the discussion of 2026-11-11, so the document also shows how the design got to where it is.

There were two rounds on that day. Decisions 1 to 19 are the first round. The second round (decisions 20 to 30) replaced the model of orders, a jobs repo and an external scheduler with a maximum age per table, definitions in the target and stateless workers. Decisions of the first round that no longer hold are marked and kept, with their text unchanged. A third round (decisions 32 to 35) followed on 2026-11-12, after a throwaway prototype had tried out the model of the second round. A fourth round (decision 36) added load times, a fifth (decision 37) the lines of a worker, a sixth (decision 38) the rule for licences, a seventh (decisions 39 and 40) target names and history. An eighth (decisions 41 to 43) followed on 2026-11-15, after the shakedown of the built wheel, a ninth (decisions 44 to 46) on 2026-11-17, after the first mirror out of the box, and a tenth (decisions 47 to 49) on 2026-11-17, after the shakedown of the second wave. An eleventh (decisions 54 and 55) followed on 2026-11-24, after the design of schema changes and its shakedown. Decision 60 followed on 2026-12-15, after the owner asked what a mirror's age is.

Evidence refers to `docs/measurements.md`.

## Starting point

The first idea was a very fast Rust program. The discussion showed that speed was not the problem. The problem was complexity: load modes, hashes, key ranges, partitions, views, fencing tokens. The goal of this concept is therefore **half as many concepts**, with speed as a constraint and not as the aim.

## 1. PostgreSQL is the only target and the only place of coordination

**Decision.** The program loads into PostgreSQL only. Definitions, runs, locks and status live in the target database. There is no other state: no state file, no broker, no service that has to be reachable.

**Why.** Session locks, transactions and the system view `pg_locks` give locking, dead-run detection and counting without building anything.

**Price.** Other targets are out.

## 2. Compare in the target, by row comparison

> **Changed by decision 55.** The comparison and publishing read and write the rows of the mirror alone (`ONLY`), never those of a table that inherits from it.

**Decision.** Every run writes the complete source table into a staging table in the target. Postgres finds the differences with a join and `ROW(...) IS DISTINCT FROM ROW(...)`.

**Why.** No hash, no canonical text form of values, no type normalisation in the program. The comparison happens in the target types, where it is exact. The program stays a pipe.

**Price.** Every run writes the whole table once, even if nothing changed. At 10⁷ rows staging, diff and publishing add up to more than a minute.

**Rejected.**
- *Hash per row in the worker*. It brings the hash definition, its recomputation after type changes and key ranges for bounded memory.
- *A stored hash column in the mirror.* Would roughly halve the comparison on wide tables because only key and hash of the mirror are read. Kept in reserve for a concrete table that is too slow.
- *`EXCEPT`.* 40 times slower on a wide table.
- *Sorted merge of two ordered streams.* Needs identical sort order in source and target, which collations do not guarantee.

## 3. One flow instead of load modes

> **Changed by decision 59.** Tables without a key are compared too: the whole row is the key, and a run changes the mirror by the copies that differ instead of deleting and inserting every row.

**Decision.** Initial load, follow-up load and tables without a key take the same path: staging, compare, apply in one transaction. There is no `append`, `scd1`, `scd2`, `replace` or `snapshot`.

**Why.** Every mode is a code path of its own with its own edge cases. One path can be tested completely.

**Price.** The initial load writes twice (staging table, then mirror). Tables without a key are deleted and re-inserted on every run, which bloats the table until autovacuum has cleaned up.

**Rejected.**
- *Swapping tables by renaming or attaching a partition.* Needs an exclusive lock that long-reading consumers block, and breaks dependent views.
- *`TRUNCATE` and reload.* Not safe under MVCC: a concurrent reader can see an empty table.
- *Views that switch to a published run number.* Only needed when several transactions write the same table in parallel, which this design does not do.

## 4. Mirror plus change log instead of a history table

> **Changed by decision 31.** The change log is on unless it is switched off.
>
> **Changed by decision 40.** The validity periods are a view over the change log, and its speed is measured (section 13 of `docs/measurements.md`).

**Decision.** The target table is an exact mirror. An optional second table records per run what was inserted, updated and deleted, and only ever grows.

**Why.** Consumers read a normal table without validity columns, views or filters. The diff exists anyway, so the change log costs one more insert. History is not a mode but a by-product.

**Price.** Validity periods (SCD2) have to be computed by a view over the change log. Its speed on a long history is not measured. Tables without a key have no change log.

## 5. Compute the diff before the transaction

**Decision.** The diff goes into a small table first. The publishing transaction only applies it.

**Why.** The expensive part moves out of the transaction. At 10⁷ rows the transaction shrinks from 59 s to about 15 s and depends only on the number of changes. Long transactions hold back vacuum and keep locks.

**Why it is safe.** As long as the run holds the table lock, no other run changes the mirror between comparison and publishing.

**Price.** Anyone who writes to a mirror by hand, bypassing the lock, can make a diff stale. Mirrors are written by the program only.

## 6. Staging and diff are TEMP tables on the control connection

**Decision.** A run uses exactly one connection to the target for everything. Staging table and diff are TEMP tables on it.

**Why.** No naming scheme, no clean-up, no leftovers of dead runs: the tables disappear with the connection.

**Price.** Postgres does not scan TEMP tables in parallel workers. The gain measured with an unlogged staging table (40 s down to 26 s at 10⁷ rows on two cores) is lost. In the working range of up to 10⁶ rows this is irrelevant. Parallelism comes from loading several tables at once.

**Rejected.** *Unlogged staging tables with a fixed name.* This was the design until the write-up. It needs a second connection, names per run and a clean-up step for dead runs.

**To be revisited** if a single large table has to get faster.

## 7. The lock hangs on the connection, and publishing happens on that connection

> **Changed by decision 55.** A pooler in transaction mode is refused at the start of every command, also an idle one.

**Decision.** A session-level advisory lock per target table, taken on the control connection. The publishing transaction runs on the same connection.

**Why.** If the process dies, connection, lock and open transaction are gone together. A zombie cannot commit, because a COMMIT needs a command from a client that no longer exists. This makes a fencing token unnecessary.

**Price.** The control connection must reach Postgres directly, not through a pooler in transaction mode. Advisory locks share one number space per database with every other application that uses them. During a long statement Postgres notices a dead client only with `client_connection_check_interval`. After a machine or network failure, release depends on TCP keepalive.

## 8. Every table on its own

**Decision.** Each table has its own lock, its own run and its own transaction.

**Why.** A broken table does not hold up the others. Parallelism and distribution over machines become simple. This was the user's correction of an earlier draft.

**Price.** Tables of one source are published at different moments. For a short time `orders` can be new while `customers` is old.

**Rejected.** *All tables of a source in one transaction.* Gives a consistent state across tables, but one failing table blocks all, the transaction gets long, and the work cannot be spread over workers. If cross-table consistency is ever needed, it would be an explicit group of a few tables, not the default.

## 9. One file per source with include and exclude

> **Changed by decision 21.** One file per source stays. Tables are named one by one, there are no patterns.

**Decision.** A source file holds the connection once, patterns for tables, and overrides for single tables.

**Why.** With 200 tables in an ERP system, one file per table means 200 near-identical files and soon a wish for defaults and inheritance.

**Price.** With a pattern like `dbo.*`, new tables in the source appear in the target automatically. A connector needs a second function that lists tables and keys.

**Rejected.** *One file per table*, the earlier draft.

## 10. Orders in Postgres, workers pull

> **Replaced by decision 20.** Workers still pull. There are no orders and no submitters any more.

**Decision.** A submitter writes an order into a table. Workers claim waiting runs themselves. `run` is the small case: it creates the order and works it off in the same process.

**Why.** Horizontal scaling means starting another worker. Nobody distributes tables over machines. The scheduler needs only database access and can even insert the order as SQL. A web UI can start loads. The per-source limit holds across workers and orders.

**Price.** From the second machine on, a permanently running service exists that somebody has to supervise. Two more terms: order and the status `waiting`.

**Rejected.**
- *The scheduler calls a specific machine.* The earlier draft. It does not scale without the scheduler knowing the machines.
- *Static split of tables over machines.* No coordination, but uneven load, and a failed machine leaves its share unloaded.
- *Exit code 75 for "already running".* Dropped. A duplicate order queues up instead of being rejected.

This is not a scheduler. Nothing in the program knows about time.

## 11. Count held locks instead of keeping a counter

**Decision.** The number of tables of a source that are loading is the number of its table locks in `pg_locks`. A short lock per source serialises counting and claiming.

**Why.** A counter has to be decremented, and a dead worker does not decrement. Held locks cannot be wrong. The same view detects dead runs: recorded as running, lock missing.

**Price.** The lock key carries meaning (source number, table number), and number 0 is reserved.

**Evidence.** Experiment 5.

## 12. Python, not Rust

**Decision.** The core is written in Python.

**Why.**
- The data path runs through native libraries (Arrow, ADBC, arrow-odbc, DuckDB). The core hands chunks from one to the next. There is nothing to speed up.
- A connector becomes two Python functions. For REST interfaces that is the natural language.
- Informix needs the IBM ODBC driver on the machine in any language, so "one static binary" does not hold for that source anyway.

**Price.** Python and the drivers have to be present on every worker. A Rust binary would have had a fixed memory footprint and no runtime.

**Rejected.** *Rust core*, the starting idea. Also considered: a Rust core with connectors as subprocesses that write Arrow IPC to stdout. More moving parts for no measured gain.

## 13. A connector is two functions, reachable in three ways

> **Changed by decision 27.** One function, Arrow only, and no connector file in a repo. Entry points and optional extras stay.

**Decision.** `tables(cfg)` and `read(cfg, table)`. `read` may yield Arrow batches or lists of dicts. Connectors are found through Python entry points; the shipped ones use the same mechanism. Heavy dependencies are optional extras. A file in the jobs repo works without any packaging.

**Why.** Not everybody needs every connector. Writing one must be possible in a few lines.

**Price.** As soon as outside packages build on the two functions, they can no longer be changed freely. Types inferred from dicts can flip between runs.

**Rejected.** *A separate package per shipped connector from the start.* Five packages mean five releases and version alignment. The mechanism allows it later without a change for users.

## 14. Definitions in a Git repo, delivered by `git pull`

> **Replaced by decision 22.** The definition is still kept in Git. It reaches the workers through the target, not through a checkout.

**Decision.** Source files, custom connectors, the schedule and the pinned program version live in one repository. A load host has a checkout that is updated every few minutes.

**Why.** The scheduler only has to be able to start a command. Program version and source files are in the same commit. A deployment ends no process: a worker reads the source file only when it starts a table, so a new source never interrupts a running load. Only a new program version needs a restart, and that happens between two tables.

**Price.** After a change, workers run with different states for a few minutes. Drivers are installed by hand once per machine.

**Rejected.** *A container image as the unit of delivery.* The scheduler would have to pull and start images, which is not a given.

## 15. Source secrets are stored in the target, encrypted for the workers

> **Changed by decision 26.** The encryption and the key pair stay. Named secrets, the commands that set them and the fallback to environment variables on the worker are gone.

**Decision.** A source file names a secret. The connection string is stored in `_rowvioli.secrets`, encrypted as a libsodium sealed box with a public key. Only workers hold the private key, as a file on the load host. The public key is in the jobs repo. If the store has no entry, the environment variable of that name is used.

**Why.**
- A new source reaches every worker at once, with no file to distribute and no restart. This holds for machines and containers alike. Environment variables of a container cannot change after it has started.
- Everything else is coordinated through the target already.
- Asymmetric encryption separates setting from reading. A person or a web UI can set a secret with the public key and can never read one back, so the decryption key does not spread to laptops.
- The same source file runs unchanged against test and production. Nothing secret is in Git.

**How it is made solid.**
- A standard construction through a standard library, nothing assembled by hand.
- The name is encrypted together with the value, so a ciphertext cannot be moved to another name.
- The public key comes from the jobs repo, not from the database.
- The private key is a file with mode 600, never the value of an environment variable.
- Decrypted values stay in memory and are removed from error texts before those are stored.

**Price.** Secrets are in the target database and in its backups, though encrypted. One key pair has to be managed and rotated. A compromised load host can read every secret. One more dependency (PyNaCl) and three more commands.

**Rejected.**
- *A secrets file on every load host, read at the start of each run.* The state for a few hours on 2026-11-11. It works on machines and with mounted files in containers, but the password still has to be distributed to every host by a separate path.
- *Environment variables exported at worker start.* The first version. A running worker never sees the password of a new source.
- *Symmetric encryption with one shared key* (Fernet or AES-GCM). Whoever sets a secret would need the key that also decrypts all of them.
- *Encrypting inside Postgres with pgcrypto.* The key would travel to the server in a query and could end up in its logs.

**Evidence.** Experiment 7 for the encryption. The store around it is not built.

## 16. No official Docker image

**Decision.** The project ships an example Dockerfile, no image.

**Why.** A useful image needs the ODBC drivers of Microsoft and IBM, which are under vendor licences and do not belong into an MIT project.

## 17. Schema changes: additive automatically, everything else stops

> **Changed by decision 54.** The mirror follows the source wherever a change log keeps what was: a column that goes, a type, a key and a rename are carried out by the run. What still stops is what a person must decide, and what a consumer built on.

> **Changed by decision 55.** The lock is taken on mirror, change log and history view together, without waiting and tried again for up to ten seconds, as for every change of columns, since a run that held the mirror and waited for the change log deadlocked with a consumer joining the history view with its mirror.

**Decision.** A new column in the source is added to the target. A missing column or a changed type fails the run and leaves the target unchanged.

**Why.** Adding is safe. Everything else needs a person who decides what happens to existing data.

**Price.** Adding a column takes a short exclusive lock that a long-reading consumer can block. A `lock_timeout` turns that into a failed run.

## 18. Safety limits before publishing

> **Changed by decision 42.** The limit on zero rows applies only when the mirror exists and holds rows.

**Decision.** A run aborts if the source delivers zero rows or more than `max_delete_share` (default one half) of the rows would disappear.

**Why.** "Consistent" is not enough. A broken source would empty the mirror in a perfectly consistent transaction.

## 19. A worker claims only what it can load

> **Dropped by decision 27.** A worker takes any due table. What it cannot load fails with a reason.

**Decision.** Before claiming, a worker determines the sources for which it has the source file in its checkout and a secret it can decrypt. It passes this list to the claim, which hands out only runs of those sources.

**Why.** After a new source is merged, workers pull it at different moments. Without this rule, a worker that is behind would claim a table of the new source and fail it. With it, adding a source needs no restart and no coordination: each worker starts serving the source as soon as it has both parts.

It also allows workers that reach only some sources, for example one inside a separate network zone.

**Price.** If no worker has both parts, the runs wait without any error. The status view has to show waiting runs that no running worker offers to load.

**Evidence.** None yet. The claim function in experiment 5 has no such filter.

## Second round

The first round was designed from the hardest case: several workers, a scheduler on another machine, a web UI. Every question got another concept as its answer: orders, waiting runs, a run that lists tables, a rule for duplicates, a rule for precedence. The owner stopped this: if that much has to be explained, the design is wrong, and a reader of the repo should think "so that is how it can be done".

The second round therefore looked for ideas that make rules disappear instead of adding them.

## 20. A maximum age per table instead of orders

> **Changed by decision 36.** A table may name times of day as well.
>
> **Changed by decision 55.** A table that was never tried is taken before the overdue ones.
>
> **Changed by decision 60.** A table is due one maximum age after its read began, less twice its usual run time and ten seconds, and the age counts from the read.

**Decision.** The definition says how old each table may be (`max_age`). A worker loads whatever is older than allowed, starting with the table that misses its target the most. There are no orders, no queue and no submitters. `rowvioli run` loads what is due once, `rowvioli work` does not stop.

**Why.**
- A table is either fresh enough or not. Nothing can be submitted twice, so the rule against duplicates and the question which order a run belongs to are gone.
- A table to be loaded every five minutes next to tables loaded hourly is two lines in the definition. It overtakes the others by itself, because it becomes overdue faster.
- Single execution and server are the same loop. One ends, the other does not.
- Load on the source spreads over time instead of arriving on the hour.

**Price.** This reverses the statement of decision 10 that nothing in the program knows about time. A process has to run permanently, or cron starts `rowvioli run` every minute. "Load at six" could not be said until decision 36. "Load now" needs the request of decision 23.

**Rejected.**
- *Orders with waiting runs*, decision 10. A second order for a table that already waits needed either a mapping of orders to runs, an incomplete answer or a double load.
- *Runs written one by one, with a run that lists the tables of a source.* Simpler than orders, but a table submitted every five minutes queued up behind 200 hourly ones and needed a rule for precedence.
- *A stored flag "requested" on every table.* Removed the queue but kept the external scheduler.

The idea is not new. Snowflake does the same with `TARGET_LAG` for dynamic tables.

## 21. Tables are named in the definition

**Decision.** The definition lists every table with its key. Nothing scans a source while the system runs. `rowvioli list <source>` prints the tables and keys of a source in the format of the definition. It is a helper for people.

**Why.** Explicit is better than implicit here. The table in the target holds exactly what the definition holds, every change passes a review, and nothing arrives without somebody's doing. `apply` needs no access to any source. A worker has one job: transport.

**Price.** 200 names in a file for a large ERP system. New tables of the source do not arrive by themselves. This reverses the proposal of the first round to let `include = ["dbo.*"]` pick them up.

**Rejected.**
- *A worker resolves patterns on every load.* The table list would be known only after a scan.
- *A scan on its own schedule.* A second schedule, and tables that vanished fail until the next scan.
- *The scheduler scans.* Scanning needs the connector, a route to the source and the decrypted connection. Whoever scans is a load host.

Patterns can be added later as a second job of the worker without changing the model.

## 22. The definition lives in the target, workers are stateless

> **Changed by decision 60.** The target also keeps `read_at` and `usual_run` per table, and `apply` resets them where it resets `loaded_at`. The due time is still computed from stored facts on every query.

**Decision.** `rowvioli apply <directory>` writes the definition into the target: one row per source, one row per table. A worker brings its connectors, the address of the target and the private key, and nothing else. It has no checkout and no file that describes a source.

`apply` is idempotent, never touches what the workers experienced (one exception, decision 46), treats the directory as the whole definition and runs in one transaction. What is no longer in the directory is disabled, never deleted; a disabled source's sealed connection and key id are emptied.

**Why.** All workers see the same definition at the same moment. The minutes of different states from decision 14 are gone, and so are the checkout, the `git pull` and the question how a worker notices a new program version. A new program version is an ordinary restart of the service. The pipeline that deploys the definition needs access to the target and nothing else.

**Price.** Whoever can write to the definition tables in the target can change what is loaded. Before, only a merge request could. Write access to them should be limited to the role that runs `apply`.

**Rejected.** *A checkout on every load host*, decision 14.

## 23. Facts are stored, the due time is computed

> **Changed by decision 36.** The target also stores the load times (`at`) and their time zone (`timezone`) per table, as definition like `max_age`.

**Decision.** Per table the target stores `max_age`, `loaded_at`, `attempted_at`, `attempts` and `requested_at`. When a table is due is computed from them in a view on every query. Workers and people ask the same view. A load that should not wait is requested by setting `requested_at`.

**Why.** A due time is a derived value, and the concept avoids those elsewhere too: running tables are counted from held locks, not from a counter (decision 11). A changed `max_age` or a changed retry rule takes effect at once. `apply` needs no exception for it. A crashed worker has to write nothing: the attempt was counted when the table was claimed.

`requested_at` is a point in time that nobody ever resets. The formula compares it with the start of the last run, so there is no flag that a worker could clear while somebody sets it.

**Price.** The formula is SQL, not Python. Changing it changes the schema.

**Rejected.**
- *A stored column "due from"*, set by workers after success and failure and by people for "now". It needed an exception in `apply` for a shortened `max_age`.
- *"Load now" only as the command `rowvioli run <source>`*, without a column. Whoever wants a load now would need a machine with connectors, and a button in a web UI would be impossible.

## 24. Retry with a growing pause

**Decision.** After a run that did not succeed, the next one starts after one minute, then after 2, 4, 8 minutes and so on, never later than one `max_age`. A success resets the pause. Failed checks, broken sources and crashed workers are treated alike.

**Why.** A short network failure must not postpone a nightly table until the next night. A table that is broken for good must not hammer the source.

**Price.** A table that stays broken reads the source about ten times on the first day.

**Rejected.**
- *Counting `max_age` from the last attempt.* A nightly table would be retried the next night.
- *Three attempts for dead runs, none for failed ones*, the first round. Two rules where one is enough, and a failed table waited for the next order.

## 25. One process per run

**Decision.** A worker starts a process for every table it loads.

**Why.** A Python thread cannot be ended, so a hanging run could not end itself after `max_seconds`. A crashing driver would take all tables of the worker with it. With a process per run, process, run and control connection end together.

**Price.** 0.1 to 0.2 s per table to start Python, import the libraries and reach the claim, measured in the prototype. That matters only for hundreds of tiny tables per minute on one machine.

**Rejected.** *Threads.*

## 26. The connection is a block in the definition, encrypted as a whole

> **Changed by decision 32.** `apply` percent-encodes a value that lands in the user info of a URL.

**Decision.** A source has a `connection` block in the definition. Its values may contain `$NAME` placeholders. `apply` fills them in from its environment, encrypts the whole block with the public key and stores one ciphertext per source. The connector receives the decrypted block as a dict and defines its fields. There is one key pair for all workers of a target. The public key is a file next to the definition.

**Why.**
- Nobody builds a connection string by hand in an environment variable. The secret manager holds plain values such as a token or a password.
- The address of a source is visible in the definition and its review and still encrypted in the target. Someone who can only write to the target cannot point a password at another server.
- A source that needs more than one value, such as a URL and a token, needs no special case.
- A new password is a changed variable and one `apply`. `apply` encrypts everything anew every time, so no command for re-encrypting is needed.
- The word "secret" no longer fit: the block contains the address, which is not secret.

**Price.** The place where `apply` runs holds every secret in its environment. The ciphertext changes on every `apply` although its content is the same. A wrongly built connection shows only when a table is loaded, as a failure on its row. For test and production with different addresses, the address has to be a placeholder too and is then no longer visible in the file.

**Rejected.**
- *Named secrets set with `rowvioli secret set`*, decision 15. Whoever sets them has to know the format the connector expects.
- *The address in the definition in clear, only the password encrypted.* Visible and reviewable, but a writer to the target could redirect a password.
- *Environment variables on the workers.* Every worker would have to know every password and restart for a new source.

## 27. A connector is one function and trusted code

**Decision.**

```python
def read(connection: dict, table: str, options: dict) -> Iterator[pyarrow.RecordBatch]:
```

Nothing else goes in or out. A connector may offer `tables(connection)` for `rowvioli list`. The worker process never calls it (decision 50: a person on a worker's machine does). Connectors are installed on the workers by the operator, as an optional extra of the core package or as a package of their own. A worker takes any due table. If its connector is missing or the connection cannot be decrypted, the run fails with a reason that names the worker.

**Why.**
- All data enters through one fixed interface. The connector sees no target, no lock and no other table.
- A rule that connectors must take the address from the connection only could not be enforced: a connector's code can fetch credentials from anywhere. It is therefore not a rule but a promise for the shipped connectors. Everything else is code the operator trusts.
- Lists of dicts with guessed types were a known weak spot, because guessed types can flip between two runs. With Arrow only, the connector names its schema.
- The key is in the definition, so a worker needs no second function to ask the source for it.
- Without the filter of decision 19, a run never waits silently for a worker that could load it.

**Price.** All workers on one target have to be equipped alike. A worker that reaches only some sources, for example in a separate network zone, would take runs it cannot load. When rolling out, the connector has to be installed on every worker before the source is applied. A connector that reads JSON needs two more lines to name its schema.

**Rejected.**
- *The claim filter*, decision 19.
- *A connector as a file in the repo of the definition*, `type = "python"`. The worker has no checkout. Code stored in the target would give everybody with write access to it code execution on the workers.

If network zones are needed later, `rowvioli work --sources erp,crm` is the smallest way there.

## 28. ADBC alone carries the control connection

**Decision.** The core uses the ADBC driver for PostgreSQL for everything on the control connection. There is no second Postgres driver.

**Why.** Lock, TEMP tables and transaction have to be on the same connection, so two drivers side by side are not possible: it is one or the other. Experiment 8 played a complete run through ADBC: the session lock survives COMMIT and ROLLBACK and ends with the connection, the staging table is a TEMP table on that connection, the driver streams, nothing is visible before COMMIT, and errors arrive with their SQLSTATE.

**Price.** The driver wraps every query that returns rows into `COPY`. `SHOW` fails because of that and has to be written as `current_setting(...)`. The driver decides the column types of the staging table, and the mirror inherits them. The prototype named the losses: `varchar(n)` becomes `text` and `numeric(p,s)` becomes `numeric`, so the schema check cannot see a change between such types, and an unconstrained `numeric` beyond 38 digits fails the run. Decision 49 gives `numeric(p,s)` back up to 38 digits. The driver also decides the chunk size, about 16 MB, and with it the memory of a run. These are stated, not fought.

**Rejected.**
- *psycopg 3, row by row.* Passes every row through Python objects and takes eight times as long to fill the staging table.
- *psycopg 3 with pgpq.* As fast as ADBC, but two more dependencies and a type table of our own.

**Evidence.** Experiment 8.

## 29. A total limit, counted from held locks

**Decision.** `max_running` in `_rowvioli.meta` limits the number of tables loading at the same time in a target. When claiming, Postgres counts all held table locks. If the number is reached, nobody gets another one.

**Why.** Until now nothing limited the target: every additional worker added connections. This is the mechanism of `parallel`, counted once over everything, so both limits rest on one mechanism.

**Price.** One counting lock for the whole target instead of one per source. It limits loading tables, not connections: there is one more connection per worker.

**Rejected.** *A connection limit on the database role of the workers.* No code, but a second mechanism and an error path for refused connections.

**Evidence.** The prototype: six workers never exceeded `parallel` or `max_running`, and with the counting lock replaced by `SELECT 1` the total broke in 1 of 4 runs (`docs/measurements.md`, section 9). Experiment 5 counted per source only.

## 30. The target is exactly one database

**Decision.** Mirrors and bookkeeping are in the same database. A worker brings the address of that database. The address may name several nodes of a cluster.

**Why.** Publishing writes the mirror and the bookkeeping in one transaction.

**Price.** Several target databases need their own workers and their own definition each.

**Evidence.** None for an address with several nodes through ADBC.

## 31. Smaller decisions of the second round

> **Changed by decision 34.** A worker asks whether something is claimable, not whether something is due.

> **Changed by decision 54.** A changed key no longer stops the run: the mirror is replaced as a whole under the new key and the change log keeps its history. A key taken away still stops while a change log exists.

Decided by the owner on the proposals in `docs/open-points.md`:

- **The change log is on by default.** Every table with a key gets one unless the definition says `log = false`. The first round proposed the opposite. The price: every mirror has a second table that only ever grows, and nothing prunes it.
- **A table is stopped through `apply` only.** It is loaded and retried until it is removed from the definition and `apply` disables it. Terminating a run's connection ends that run and nothing more.
- **`rowvioli apply --check`** reads and checks a definition without writing anything. It runs locally and needs no target.
- **`work` is part of the first version.** It is the loop of `run` without the end.
- **A worker asks every two seconds** whether something is due. No `LISTEN`/`NOTIFY`.
- **Tables of a source are published independently.** Decision 8 stays as it is.
- **`max_age` is required** at source level.
- **A changed key stops the run.** If the key in the definition differs from the primary key of the mirror, the run fails and says so. A person drops or renames the old mirror, and the next run builds it anew. This follows decision 17: only additions happen automatically.
- **Progress is computed, not written.** The status view finds the holder of the table lock in `pg_locks` and its rows so far in `pg_stat_progress_copy`. The row count of the last run serves as the expected number. This is the pattern of decisions 11 and 23. It covers filling the staging table, not the steps after it.
- **The program creates no database roles.** `docs/operation.md` ("The target") lists the rights each party needs. The operator sets them up.

## Changes of the second round

| Point | First round | Now |
|---|---|---|
| When a table is loaded | when somebody creates an order | when it is older than its `max_age`, or requested |
| Who decides the time | an external scheduler | nobody. The definition states the freshness. |
| Which tables | patterns, resolved by a worker for every order | named in the definition |
| Where a worker finds the definition | checkout of a jobs repo, updated by `git pull` | in the target, written by `apply` |
| Unit of work | order, then one waiting run per table | the table itself |
| Retry | dead runs up to the third attempt, failed runs not at all | every unsuccessful run, after a growing pause |
| Slot | a thread | a process |
| Secrets | named, set one by one, a table of their own | part of the connection block, filled in by `apply` |
| Connector contract | `tables` and `read`, Arrow batches or lists of dicts | `read`, Arrow batches |
| Key | primary key of the source unless overridden | named in the definition |
| A worker that cannot load a table | does not claim it | takes it and fails with a reason |
| Limits | per source, per worker | per source, per worker, per target |
| Driver of the control connection | open | ADBC alone |
| Commands | `init`, `check`, `submit`, `work`, `run`, `key new`, `secret set`, `secret rekey` | `init`, `key new`, `list`, `apply`, `work`, `run` |

## Third round: after the prototype

On 2026-11-12 a throwaway prototype tried out the model of the second round as a whole (`.scratch/prototype/findings.md`). The model held: facts in one row, everything else computed, the connection as the lock. It strained only at the edges: the driver, the boundary between a worker and its run processes, and the first screen of the README. None of it called for a new concept. Four points needed a decision, and the owner took the smaller option each time. Everything else is a correction, listed at the end of this round.

## 32. `apply` percent-encodes a secret in the user info of a URL

**Decision.** If a placeholder value lands in the user-info part of a URL (`scheme://user:pass@host`), `apply` percent-encodes it before encrypting. Removing the connection's values from error texts stays as well.

**Why.** A driver quotes not only whole values but also the part of a URL it cannot parse. With the password `p@ss%word` unencoded, libpq reported `invalid percent-encoded token: "ss%word@127.0.0.1"`: part of the password, unscrubbed, in the status, in `runs` and on stdout. Encoded, the password is never misparsed, so there is no fragment to quote. Authors keep writing plain values and never encode by hand.

**Price.** `apply` has to recognise a URL in a connection value. A value encoded by hand is encoded twice and fails to log in. Scrubbing stays best effort for other formats.

**Rejected.**
- *Sealing the raw placeholder values as well and scrubbing every part of them.* More to carry and to match, for the one case that encoding already removes.
- *Only telling authors to encode.* Leaves the leak to whoever does not read the README.

## 33. `work` stops by letting its runs finish

**Decision.** On SIGTERM (on Windows Ctrl+Break, SIGBREAK, since SIGTERM is never delivered there) `work` starts nothing new, waits for its running runs, each still bounded by `max_seconds`, and exits. Killing it hard kills its runs too. They count as `worker lost` and are retried after the pause.

**Why.** In the prototype, killing `work` left its run processes behind as orphans that nobody ended after `max_seconds`. The README promised that a new program version lets running loads finish. Waiting is the smallest way to keep that promise, and a hard kill falls back on the path that already handles every crash.

**Price.** A restart can take up to `max_seconds`. The service manager has to allow that, for example `TimeoutStopSec` with systemd, or it kills hard.

**Rejected.** *Ending the runs at once on SIGTERM.* Throws away loads that would have finished, for nothing a hard kill does not already give.

## 34. A worker asks what is claimable, not what is due

**Decision.** A worker starts a run process only if something is claimable: due, and within `parallel` and `max_running`. It asks the same view with the same two counts as the claim.

**Why.** With the limits full, every worker still started up to `--slots` processes every two seconds that found nothing to claim, about 0.18 s each. Asking the claim's question removes those processes.

**Price.** The question repeats the counts of the claim. It is not exact: between question and claim another worker can take the last place, and the process finds nothing. That is harmless.

## 35. `apply` fails when two sources share a `target_schema`

> **Replaced by decision 39.** The rule that a schema belongs to one source is gone; the definition gives no target name twice.

**Decision.** `apply` fails if two sources have the same `target_schema`, as it fails if two tables of a source get the same target table.

**Why.** The README said that a schema belongs to exactly one source, but nothing checked it, so the mirrors of two sources could collide. One check in `apply` turns the rule into a fact.

**Price.** Two sources cannot share a schema even when their table names would never collide.

## Fourth round: load times

On 2026-11-12 the owner asked for tables that are loaded at a fixed time of day (`.scratch/load-times/spec.md`).

## 36. A load time is a request the clock makes

> **Changed by decision 60.** The maximum age makes a table due early by its usual run time, so a `max_age` equal to the gap between load times reads the table once more before each load time; a `max_age` above the gap does not.

**Decision.** A table may name times of day (`at`) in a time zone (`timezone`). It is due at its next load time after the last run began, or by its maximum age, whichever comes first. The times are part of the definition. The due time is still computed from stored facts on every query.

**Why.** The owner needs tables that are loaded at a fixed time. A daily maximum age wanders, and a cron that sets `requested_at` keeps the time outside the definition and does not catch up. The rule is the request's rule with the clock as the one who asks, so it brings no new concept: no schedule, no stored next time, nothing to reset, no process that knows about time beyond the view.

**Price.** The sentence "you state the freshness, not the time" is no longer the whole truth: you may state both. The target needs to know time zones, and a wrong zone on a row breaks the view. Load on the source arrives at the named minute again for the tables that use it, which decision 20 had spread out. `parallel` and `max_running` still bound it.

**Rejected.**
- *A cron outside that sets `requested_at`.* Works today and stays the right answer for "load when the source's batch is done". For a time of day it keeps the time out of the definition and loses a missed run.
- *Aligning `max_age` to a grid* ("daily, anchored at 14:00"). A second meaning for the one setting everybody knows, and it cannot say 06:00 and 14:00.
- *Cron syntax or weekdays.* A schedule language where a list of times answers what was asked.
- *A default time zone.* 14:00 that silently means UTC is a mistake found in production.

## Fifth round: visibility

On 2026-11-12 the owner asked to see what a worker does (`.scratch/visibility/spec.md`).

## 37. A worker says what it does, and nothing keeps it

> **Changed by decision 52.** Every line carries a mark (or a space), is coloured unless that is switched off, wherever it goes, and a run's line has columns.

**Decision.** `work` writes one line per event to stderr: start, a run's start and end, a failure, an unreachable target, stopping. `run` writes the start and end lines of its runs, not the worker's start line. Each begins with local date and time, and there is no setting for them. The lines are not stored. `rowvioli status` prints the status view as a table; the target stays the truth. At a terminal `work` first shows its mascot once; when stderr is not a terminal there are only the lines.

**Why.** The target already holds everything (`status`, `runs`), but looking needed `psql`, and a worker that waits looked the same as one that hangs. The loop already hears each run's claim and answer, so the lines cost nothing new, and the log system the operator has (journald, Docker) is the right place for them. A second record would have to agree with `runs`.

**Price.** The lines are only as durable as the operator's log system, and a worker says only what it does itself; what the others do is in the status view. Run processes still say nothing, because a driver message may quote a connection value (decision 32).

**Rejected.**
- *A log table in the target.* `runs` is that.
- *Python's `logging` with levels and handlers.* Nothing to configure is the point.
- *JSON lines.* The structured data is in the target.
- *Progress lines during a run.* The status view has the progress; a worker writes nothing for it.
- *A waiting line* ("nothing due, next: ... at ..."). It needed the only extra query, and it is state of the target, not something the worker does; a line from two hours ago does not prove the worker lives, and it repeats with two workers. `rowvioli status` (column `due`) answers it for every table.

## Sixth round: connectors

On 2026-11-12 the owner asked how more connectors can be built without violating a licence (`.scratch/connectors/spec.md`).

## 38. rowvioli ships only code written for it and permissive dependencies

**Decision.** rowvioli ships only code written for it and dependencies under a permissive licence; everything under another licence is installed by the operator or lives in a separate package. Four consequences:

1. A connector's code is written from the public documentation of the source. Nothing is copied or ported from another project's connector, whatever tool does the porting.
2. A dependency of the core or of an extra is under MIT, BSD or Apache-2.0. It has a row in the dependency table of `docs/package.md`; a test fails when it has none.
3. Vendor drivers, SDKs and specification files are in no package, no repo file and no image. The operator installs them (extends decision 16 from the image to everything). Product names appear as plain words only, no logo.
4. A connector that cannot keep 1 to 3 is a separate package with its own licence, outside this repo, registered through the entry point group `rowvioli.connectors` (decision 27).

**Why.** Before this, the rule was spread over decision 16 and one table. Whoever added the fifth connector had nothing to follow and nothing that stopped a mistake. One sentence judges every later connector the same way.

**Price.** Sources whose only library is GPL or a vendor SDK are not in the core. They need a package of their own, and someone to maintain it.

**Rejected.**
- *Bundling drivers for convenience.* It redistributes the vendor's files.
- *A GPL library behind an optional extra.* Whether the MIT code stays untouched by it is disputed. A separate package ends the dispute.
- *A licence scanner as a CI service.* One small test over the table is enough. It checks that the row exists, not what the licence is: the row is written by a person who looked.
- *A contributor licence agreement.*

This is the project's rule, not legal advice. A connector for a source whose SDK is under a vendor licence is looked at by a lawyer before it is published, even as a separate package.

## Seventh round: target names and history

On 2026-11-13 the owner asked for ways to set the name and the schema of a table in the target, and for a table as it was at a moment (`.scratch/target-names-and-history/spec.md`).

## 39. A table says where it lives, and the definition gives no target name twice

**Decision.** `target_schema` stands at the source as the default and may stand at a table. `target_table` stands at a table only. A table takes three names in its schema: its own, `<name>__log` and `<name>__history`. `apply` and `list` fail when two tables of the definition, of whichever sources, take the same one, name both and name `target_table` as the way out. This replaces decision 35: the rule that a schema belongs to one source was a means, the rule that no two tables load into one mirror is the point. A target table may have 54 bytes (63 minus `__history`), a schema 63; neither may be empty, and the schema is not `_rowvioli`. No name of the definition (source name, source table, `key` column, `target_schema`, `target_table`) holds a control character (C0, DEL, C1, U+2028, U+2029): `apply` and `list` fail and show it as an escape (`\x1b`), since such a name can clear a terminal or forge a log line and is nothing a person types in SQL; a name already in a target keeps loading, and the lines write it with `?` (decision 52), until the definition is applied again, which `apply` refuses until the name is changed. Only the definition owns names: a table that left it holds no name. A changed name moves nothing, and `apply` says one line for it.

**Why.** Two tables of one source with the same last name part could not both be loaded, a source could not spread over schemas and two sources could not share one, though no mirror would have collided. Checking names instead of schemas allows all three and still stops the one real danger. A table that left the definition is disabled and holds nothing: a user who renames a table in the source expects one edit in the definition, and a name that stayed taken would have asked for a hand-deleted row in the bookkeeping, for which no command exists. If another table takes the name over, the checks before publishing decide on the first run. The line of `apply` is there because the alternative is a stale table under the old name that consumers keep reading without a failure.

**Price.** A changed name leaves the old tables where they are, and a person renames or drops them (`docs/loading.md`, "What a person does by hand"). One number, 54, now holds for every table, though only a table with a log needs the room.

**Rejected.**
- *A fixed layout* such as one `staging` schema, a prefix or a name pattern. The two settings express each of them.
- *`apply` renaming or dropping.* The program never does, as with a changed key.
- *Names that stay taken by tables the definition no longer has.* Needs a command for something the definition should say.
- *Keeping the check for schemas next to the new one.* It would forbid what the new rule allows.

## 40. A change log says when, is complete or absent, and history is a view

> **Changed by decision 54.** A change log is complete from its last change of key: replaying it from there gives the mirror. The history view has one branch per key, and a run drops it and creates it again whenever it carries out more than the adding of columns.
>
> **Changed by decision 57.** With `log_keep` a change log forgets what ended longer ago; the history holds within `log_keep`.

**Decision.** Every row of a change log carries `_loaded_at`, the `now()` of the publishing transaction, the same value as `tables.loaded_at`. A change log that exists is complete: a log that is created begins with every row of the mirror as `I`, and a run that would publish without writing to a log that exists, or build a new mirror beside it, fails and names the log. The view `<target table>__history` reads nothing but the log: `_valid_from` is a row's `_loaded_at`, `_valid_to` that of the next row with the same key, ordered by `_loaded_at`, rows with `D` left out afterwards; an open period is null. The table at a moment is one condition on the view. A run creates the view when it is missing and replaces it when the log got a column, and touches it never otherwise. No index is built.

**Why.** The time was in `_rowvioli.runs`, which is bookkeeping, may be cleaned up and needs rights on `_rowvioli`; with it in the log, the history needs nothing in `_rowvioli`. The view is a plain view, so the right to read the view is enough: the reader needs no right on the log and none in `_rowvioli`. A history that is silently wrong is worse than none: a log switched on late misses every unchanged row, one switched off shows outdated versions as current. Failing is the project's own answer, and a changed key already asks for a person. The view orders by `_loaded_at` and not by `_run` because run numbers start again when `_rowvioli` is built anew. Null for an open period is what readers of validity columns know, where drivers and BI tools disagree about `infinity`. A plain view lets a consumer read history with one right and takes no lock in an ordinary run. The measurement (section 13) shows what it costs: fast for one key with an index a person may create, as slow as the whole view for one moment, where the same moment asked of the log directly is 2.6 times faster. `docs/target.md` names both as advice.

**Price.** A table whose log is dropped or renamed needs a person to drop or rename the view with it. The view for a moment reads the whole log. A clock set back between two runs of one table would put their rows in the wrong order. A target built before this decision has no `_loaded_at`, and nothing converts it (schema version 3, nothing was published).

**Rejected.**
- *The time from `runs`.* The bookkeeping is not for readers.
- *A function `as_of(table, time)` in place of the view,* or a second view per moment. The condition is one line and works for two tables at the same moment.
- *A history table kept by the run.* Decision 4 stands: the log is a by-product of the diff.
- *`infinity` for an open period.*
- *A log that may have gaps,* with a note that it does.
- *An index built by the run.* It costs every insert, and no index helps the query for a moment.

## Eighth round: after the shakedown

## 41. Options narrow a connection and never move it

**Decision.** The connection says where a source is. An option of a table, which sits in plain text in the target, may only say where to read inside that source. A REST `path` is a path on the connection's host: it starts with `/`, and the joined address keeps scheme, host and port. A `file` table is a file inside the connection's `path`; `..` and an absolute name fail. The connector checks it at every run, `apply` repeats the `/` rule for `rest` so that the author learns it first.

**Why.** Decision 26 encrypts the connection as a whole, the address too, so that whoever can write to the target cannot point a password at another server. An option that is joined to the address undid it: `path = ".evil.com/x"` sent the token to a host of someone else's choosing, and a `file` table `../outside.csv` read any file the worker can read. The check belongs in the connector because a writer of the target does not pass `apply`.

**Price.** A REST API whose pages live on another host needs a connector of its own. A `file` source cannot read through a symbolic link that leaves its directory, also not as a match of a pattern.

**Rejected.**
- *Checking only in `apply`.* A writer of the target bypasses it.
- *Putting `path` into the encrypted connection.* Then one connection per endpoint, and the tables of a source could not differ.
- *Hiding the URL in the reason.* The reason names the option, so that no address lands in a log.

## 42. Zero rows protects a mirror

**Decision.** The limit of decision 18 on zero rows applies only when the mirror exists and holds rows. A first load, or a mirror that is empty, publishes zero rows. `max_delete_share` is untouched.

**Why.** The limit is there so that a broken source cannot empty a mirror in a consistent transaction. A mirror with nothing in it has nothing to protect, and a new source table that is still empty would otherwise wait, failed, for its first row, with a table that does not exist for the consumers who build on it.

**Price.** A source that is broken from its first run and delivers nothing looks like an empty table. Nothing was there to lose.

**Rejected.**
- *A switch per table for allowing empty loads.* A concept for a case that has a plain answer.
- *Keeping the limit for first loads.* It forbids mirroring an empty table and its columns.

## 43. `max_seconds` is the one bound of a run

**Decision.** A run is bounded by `max_seconds` and by nothing else. No connector sets a timeout of its own; the REST connector sent every request with five seconds before.

**Why.** A hidden limit in one connector is the one bound a person does not find in the definition. A slow API failed at five seconds although the table allowed an hour, and the same table loaded from a file or a database never met such a limit. One bound that is visible, per source or table, is enough, and the worker ends the run's process when it is over.

**Price.** A source that never answers holds its run until `max_seconds`, and that table's slot with it.

> **Changed by decision 58.** A run past `max_seconds` is asked to end and killed 5 seconds later, and a worker's own question to the target is given up after 60 seconds; neither is a setting.

**Rejected.**
- *A timeout option for `rest`.* A second bound beside the first.
- *A longer fixed timeout.* It moves the problem.

## 44. Names that are always the same are defaults

**Decision.** `ROWVIOLI_KEY_FILE` unset means `worker.key` in the current directory, and `apply` without a directory takes `sources`, as `list` does. `run` and `work` stop at the start when the key file does not exist: they open it, and when that fails they name its path and the reason, and for a missing file say to copy `worker.key` from where `rowvioli key new` was run (only for a new target does `key new` create it); no table is attempted. The first mirror then needs one variable, `ROWVIOLI_TARGET_URL`.

**Why.** `key new` writes `worker.key` into the current directory and the definition lives in `sources/` by convention, so the first mirror said both names twice, and the slip that mattered, a run without the key, showed only per table as a failed decryption that named no next step. The first wording sent a second machine to `key new`, which creates a pair that decrypts nothing; the message now says to copy the key, and the reason of a wrong key (`holds no private key <id>`) names both ways out.

**Price.** A worker whose working directory is not where its key is (a service, cron) must still set `ROWVIOLI_KEY_FILE` or its working directory. A relative default depends on where the command runs.

**Rejected.**
- *`apply --init` creating the key pair.* The owner refused it: a private key must not appear as a side effect where the definition is deployed. That place holds every secret of the sources already, and a second private key there that nobody asked for is a copy to lose or leak. `key new` stays a command of its own, and `apply` without `worker.pub` says that `key new` creates it.

## 45. A near miss of a built-in type fails apply

**Decision.** A source `type` that is one edit (a letter added, left out, changed, or two neighbours swapped) from `postgres`, `file`, `odbc` or `rest`, or is `postgresql`, fails `apply` and `apply --check` with `type fiel is not installed here; did you mean file?`, unless a connector of that type is installed where `apply` runs: then it passes, and the message says so. `postgis`, two edits from `postgres`, and any other type pass. `apply` still works where no connector is installed.

**Why.** Decision 22 leaves the connectors to the workers, so `apply` does not know which are installed, and a mistyped `type` showed at the first run, per table. The four built-in names are the only ones `apply` can know, and a slip on one of them is far likelier than a connector of someone else that happens to be that close. Asking the entry points of the machine that applies costs nothing and gives a connector of one's own named `jdbc` a way through.

**Price.** A connector of one's own one edit from a built-in name fails `apply` on a machine that does not have it installed, such as a pipeline runner. An installed connector is otherwise not checked: `weather` passes whether or not a worker has it.

**Rejected.**
- *Refusing every type `apply` does not know.* The deployment needs no driver (decision 22).
- *Two edits from `postgres`.* `postgis` is a name of its own, and the slip it would catch is rare.

## 46. A changed target name makes a table new again

> **Changed by decision 53.** A table that is loading under the old name no longer finishes into the old mirror: its run fails and publishes nothing.

**Decision.** `apply` resets `attempted_at`, `attempts`, `reason` and `loaded_at` of a table whose target schema or table changes. The table is `new` again: status shows no age and no old reason, it is due at the next run, and a first failure pauses one minute. `requested_at` stays. These are the only facts a worker wrote that `apply` touches. A table that is loading under the old name finishes into the old mirror, sets `loaded_at` and `attempts`, but not `attempted_at`: it stays new, and the next run loads the new name.

**Why.** Under the new name no mirror exists yet, and the table kept its age, its attempts and its reason: a table last loaded under the old name sat out its `max_age` while `run` printed `{"tables": {}}`, and status described a mirror that does not exist.

**Price.** `apply` moves a load time forward for a rename and forgets how often the table failed. The old tables stay where they are (decision 39), and the first run under the new name loads everything again, as a new table does.

**Rejected.**
- *Leaving the table alone and asking the person to request a load.* Nothing says so, and the first load under a new name is not a request but a first load.

## 47. A connector refuses an option it does not know

**Decision.** `postgres`, `odbc` and `rest` fail the run when a table has an option they do not read, with `<table>: the option <name> is not one of the <type> connector's; it knows <options>` (`it knows no option` for `postgres` and `odbc`). `file` already did, since its options are DuckDB's. A connector of one's own decides for itself; the guide says that it should do the same. The `path` of a `file` connection stays readable in reasons, since a directory is no secret and a reason without it is no use; every other value of a connection, and a password inside a URL in any value, is scrubbed as before.

**Why.** `incremental = "updated"` or `query = "select ..."` on a `postgres` table loaded the whole table without a word, and a misspelt option of `rest` was ignored. A setting that does nothing looks like one that works.

**Price.** A definition that carried a stray option runs again only without it. `apply` does not know the options of a connector (decision 22), so the failure shows at the run.

**Rejected.**
- *Refusing in `apply`.* It does not know the connectors.
- *Ignoring with a warning.* A warning on stderr of a worker is not read.

## 48. Zero rows publish where every row may be deleted

> **Changed by decision 59.** Without a key the table is no longer replaced as a whole: its copies go by their difference, and all of them go when the source is empty. It is replaced as a whole when more than half of its rows go, when a column is widened in a run that deletes a row (from 0.10.1; before, in every run that widened one), and under a changed key.

**Decision.** Refines decision 42: zero rows fail a mirror that has rows unless the table's `max_delete_share` is 1.0. Who allows every row to be deleted allows an empty table, so no setting is added. Without a key the table is replaced as a whole and has no change log; its mirror counts as empty when it has no rows, as with a key. The reason says `max_delete_share = 1.0` allows an empty table.

**Why.** A source that really was emptied could not be mirrored, short of taking the table out of the definition.

**Price.** With 1.0 a broken source that delivers nothing empties the mirror (the change log keeps the rows).

**Rejected.**
- *A setting of its own for empty loads* (see 42).

## 49. A numeric keeps its precision and scale, and the target's type counts

> **Changed by decision 54.** The program alters a mirror and its change log when a value needs a wider type, for every family and not for `numeric` alone: a value that does not fit no longer fails the run. The rule that the target's type counts while every value fits stays.
>
> **Changed by decision 55.** An unconstrained `numeric` far beyond 38 digits before the point fails the run as one just beyond does; it had arrived as another value.

**Decision.** The staging table gives an Arrow `decimal128(p,s)` with a scale from 0 to its precision the type `numeric(p,s)`, from every connector; the driver would create `numeric`. A staged column whose type differs from the mirror's or the change log's only in precision or scale (`numeric` and `numeric(10,2)`) counts as the mirror's type, when every value passes into it unchanged; a value that does not fails the run and names the column, the type, the table and the value. The program never alters a mirror or a change log. The `postgres` connector delivers `numeric(p,s)` up to 38 digits as `decimal128(p,s)`, and an unconstrained `numeric` and one beyond 38 digits as `decimal256`, which arrives as `numeric`.

**Why.** The shakedown: a source value `137.00` in `numeric(12,2)` stood in the mirror as `137` (P3), and four of eight existing target tables with `numeric(10,2)` failed their first run with a change of type nobody made, whose way out, an `ALTER TABLE`, a view on the table blocked (P16). With the staged columns counted in the target's type the comparison happens in the target type (decision 2), so a second unchanged run finds nothing, and Postgres's own cast decides whether a value fits: no type table of our own. One idea carries it: a new mirror gets the source's type, an existing one keeps its own.

**Price.** A new mirror of a `numeric(p,s)` beyond 38 digits gets `numeric`, as before. A change of precision or scale in the source is not carried: the mirror keeps its type and loads while the values fit, and the first value that does not fails the run; widening is a few statements by hand, and a consumer's view on the mirror has to be dropped and created again by its owner. A mirror made by 0.1.0 keeps `numeric`, and workers of 0.1.0 fail on a mirror with `numeric(p,s)`, so every worker is updated before new tables are applied. The staging table is created empty, as `CREATE TABLE AS` with the casts from the driver's empty table, before it is filled: one round trip more per run. Checking that values fit a target's precision and scale is one scan of the staging table; a target `numeric` without them needs none, and the staging table is never altered. A negative scale or one above the precision (Postgres 15) arrives as `numeric`, since an older target cannot hold the type. `varchar(n)` still arrives as `text`: to Postgres they are two types, not one type with a length, so an existing `varchar(n)` column stays a change of type. The driver writes a decimal without its trailing zeros, so an unconstrained `numeric` `1.10` arrives as `1.1`, an equal value.

**Rejected.**
- *The program altering the mirror to the source's type.* It fails behind a view (P16), and it changes a type that consumers build on without anyone asking.
- *A schema check that ignores precision and scale.* The insert would round `1.005` into `numeric(10,2)` without a word.
- *Creating the staging table from a type table of our own.* What decision 28 rejected in pgpq.
- *Naming an unconstrained `numeric` in the field's metadata.* A second agreement between connector and core, for what `decimal256` already says.
- *Altering the staging table after filling it.* A rewrite: 0.6 to 1.0 s per 10⁶ rows measured, against 0.03 s for altering it empty.
- *Altering it at all.* Even empty, `ALTER TABLE` of 300 columns took 3.5 s, against 5 ms for `CREATE TABLE AS` with casts (ticket 15); a 0.1.0 mirror of 300 `numeric(12,2)` columns took 32 s per unchanged run with an ALTER and a scan per column, 5 s without.

**Evidence.** `tests/test_numeric.py`; the measurement in ticket 14.

## 50. `list` reads the source from the target where there is no definition

**Decision.** `rowvioli list <source>` reads the source from the definition when `--definition <dir>` is given or `sources/` is in the current directory, and otherwise from the target: the type, the sealed connection and the key id in `_rowvioli.sources`, decrypted with the private key (`ROWVIOLI_KEY_FILE`, else `worker.key`), as a run does. Nothing else changes: the connector's `tables` is called as before, the output is the same, the connection's values are scrubbed from a driver error. A new source is applied with an empty `tables` block, listed on a worker's machine, pasted, applied again. From the target `list` stops at the start, like `run` and `work` (decision 44), when the key file cannot be opened. A source removed from the definition keeps its row (`enabled = false`) but not its connection and key id, which `apply` empties (0.6.0); `list` says that it is not in the definition any more.

**Why.** The definition lives in its own repository whose pipeline runs `apply`, and that machine has no driver and no route to the source. The workers have both but, by decision 22, no checkout. `list` could run nowhere. The target holds the one thing that joins the two, and the worker holds the key.

**Price.** The source must be applied before it can be listed, which is why the empty `tables` block is allowed. The machine that lists needs the private key, so it is a worker's machine in all but name.

**Rejected.**
- *Shipping the definition to the workers.* The checkout of decision 14, which decision 22 removed.
- *Putting the drivers where the definition is.* The machine that applies would need every vendor driver and a route to every source.
- *An explicit `--from-target` flag.* A second way to say what the directory already says: a definition here wins, and where there is none the target is the only place left.

## 51. NUL bytes in text are removed while staging

**Decision.** `stage()` removes every NUL byte (0x00) from the top-level text columns (`string`, `large_string`) of each batch before it is ingested, for every connector. Text nested in a list or a struct is not cleaned, and neither is a `\u0000` escape inside a JSON value.

**Why.** Postgres `text` cannot hold 0x00, so the load failed with `invalid byte sequence for encoding "UTF8": 0x00` and the table could never be loaded. The first report came from an Informix source read through `odbc`.

**Price.** Two source values that differ only by NUL bytes become equal; in a key column that fails the run with the existing duplicate-key reason. A NUL inside a nested text still fails the run, and so does `\u0000` in a JSON value, at the change to `jsonb`. A value of NUL bytes only becomes the empty text, not null.

**Rejected.**
- *Failing with a clearer reason.* The table would still never load.
- *An option per table.* A rule to carry for one byte.

## Ninth round: the lines

On 2026-11-23 the owner asked for the output to be coloured by default and visibly better in a container too.

## 52. The same line everywhere, coloured

**Decision.** An event line has one form wherever stderr goes, a terminal, a pipe, a file, a container log or the journal: local date and time to the second, a mark (`▶` started, `✔` ok, `✘` failed, `⚠` the target is unreachable, a space otherwise), then the text. A run's line has columns: the target table padded to the longest target table name in scope (amended 2026-11-25; it was 28 characters), `started`, `ok` or `failed`, the time since its claim (tenths of a second under a minute, `5m 12s` or `1h 3m` from there; amended 2026-11-25), and the counts as `+inserted ~updated -deleted`, each with thousands separators and right-aligned in a column of 11, or the reason. The lines are coloured by default, in a pipe and a file too: the time dim, a `✔` line green, a `✘` line red, a `⚠` line yellow. No colour when `NO_COLOR` is set and not empty, when `TERM` is `dumb`, or when stderr is the systemd journal, which `JOURNAL_STREAM` says by naming the device and inode of stderr itself. Control characters in a table name or a reason are written as `?`. Output never ends a worker: without a stderr, with a closed one, or with one that cannot encode the marks, it loads on. A line that cannot be written is lost and the next is tried again: the worker writes past Python's buffer, so a failed line is not kept to fail again when the process ends, which would make the exit code 120.

**Why.** Two forms of each line, a marked one for a terminal and a plain one for a log, were two texts to keep in step, and the container, where workers run, got the plainer one. A mark and columns read at a glance in `docker logs` as at a terminal; the words `started`, `ok` and `failed` stay in the line for whoever greps or alerts on them. `docker logs`, `kubectl logs` and a terminal show the colour, and `NO_COLOR` is the convention for turning it off. The journal is the exception because escape codes are stored there: `journalctl` strips them in its usual view, but `journalctl -o json` gives such a message as an array of bytes, and `-o verbose` as `[blob data]`, so a log shipper reading the journal gets numbers. `JOURNAL_STREAM` alone is inherited by every child, whatever its stderr is, so only the comparison with stderr's own device and inode tells the journal (systemd.exec(5)).

**Price.** The line format changed: whoever reads the lines by machine (`ok after 0.4s: 0 inserted, 3 updated, 10 deleted`) has to adapt. Escape codes reach files and log collectors that do not render them, unless `NO_COLOR=1`. The legacy Windows console prints the escape codes as text; `NO_COLOR=1` is the way out. A stderr that cannot encode the marks shows them as `\u2714`. A line that fails is lost, not kept for later: a full disk loses the lines until it has room, a stderr set non-blocking that is full loses the line or the rest of it, and a pipe with no reader loses every line while the worker loads on.

**Rejected.**
- *Two forms, marked and coloured at a terminal, plain in a log* (the first build of this round). Two texts per line, and the container kept the plain one.
- *Colour only with `FORCE_COLOR`.* An opt-in that nearly nobody sets; the default is what people see, and `NO_COLOR` is there for those who need none.
- *A dashboard with a library (`rich`, `curses`).* A dependency and a second interface for what one line says; `rowvioli status` is the full view.
- *A status line that moves under the lines at a terminal* (built in this round and removed before the release). It shows only at a terminal in the foreground, where few workers run. It needed the terminal's width, a foreground check, a wipe on every way out and a writer thread so that a terminal that stops reading does not freeze the worker. `rowvioli status` shows what runs.

## Tenth round: after the shakedown of 0.4.0

## 53. A run publishes only under the target name its table has now

> **Changed by decision 54.** A run that has locked its mirror to change its columns waits for the table's row no longer than 50 ms: while an `apply` holds it, the run lets go of everything and tries its publishing again, for up to ten seconds, and publishes once the `apply` has committed; only a row held longer makes it fail with the reason that something it needed was in use, and the next run publishes.

**Decision.** The publishing transaction ends by setting `loaded_at` only where the table is still enabled and still has the run's target schema and table. If it is not, the run fails and nothing is published, with the reason `the target name changed to raw_erp.clients while this run loaded raw_erp.customers; nothing was published, the next run loads raw_erp.clients`, or `the table left the definition while this run loaded raw_erp.customers; nothing was published`. A renamed table is new (decision 46), so its next run starts at once and loads the new name. The check is the last statement before COMMIT, and its row lock makes an `apply` that comes in between wait until the COMMIT; an `apply` that came first is seen.

**Why.** The table lock guards a table, and a run read its target name once, at its claim. An `apply` that gave the name to another table, by swapping two names or by replacing a table with another of the same name, made the other table new and due while the first was still loading, under a lock of its own: two runs on one target table, and the first published its rows into the other's mirror with status `ok`. Only the definition owns names (decision 39), so a run may publish only into a name its table still owns. A rename with no new owner fails the same way: publishing into a name nobody owns any more updates tables `apply` has just said are left behind, and the rule stays one sentence. Last in the transaction, so the run holds the row lock only for its last statements: `apply` never waits for a long publish.

**Price.** A run that loses its name meanwhile reads its source for nothing, and its first run under the new name reads it again. The check comes after the mirror is written, so a run whose writes fail first on the other table's mirror (a mirror created meanwhile, a key that now collides) fails with that error instead of the reason above, and a run that lost its name may fail a check before publishing on the other table's mirror. Nothing is published in either case. A first run that loses its name may leave its schema created and empty. The rule holds once every worker runs the version that has it: a worker of 0.4.0 still publishes under a name it lost.

**Rejected.**
- *Checking at the start of the publishing transaction with the row locked.* It would give the reason above in every case, but `apply` writes every table's row, so it would wait for every publish in progress.
- *Letting a renamed table finish into the old mirror when nobody else took the name* (decision 46 before). A second rule, for a write nobody asked for.
- *A table lock by name.* It would hold off the new owner's run, but not stop the old run from publishing afterwards.

## Eleventh round: schema changes

## 54. The mirror follows the source wherever a change log keeps what was

**Decision.** A run changes a mirror by itself wherever its change log keeps what was, and stops only where a person must decide or somebody built on what would change.

- **A column goes.** A column the source no longer has leaves the mirror and stays in the change log. The change log gets a `U` for every row that had a value in it, so replaying it still gives the mirror, and the history ends the version that had the value at the moment the column went. Rows that differ only in that column are not rewritten in the mirror. A column a person dropped from the mirror gets the same `U` rows, for each row whose latest version in the change log differs from the mirror after the run, once, where the columns table recorded it in the mirror, whether the source dropped it too or keeps it; what the source delivers then comes back as a column that comes back (ticket 17: without them the history kept its last values as current for good; ticket 18: a source that kept the column was compared against an empty one, so a value it had set to null stayed current in the change log, also after the way out of a type changed by hand). A table without a record (last loaded before version 4) has every column of the change log looked at on its first run, one pass over the change log; a column that went before has no value left to close, and a value that differs from the mirror's is one 0.4.1 left current, where a person dropped a column the source kept, 0.4.1 added it again and a row's value had become null (review of ticket 18). Closing writes rows alone, so it takes no lock of a change of columns and is not stopped by a consumer's view on the history view. A column that comes back in the family of its old type continues its log column, with a gap in `columns__history`; one that comes back in another family begins a new column, and the old values stay under `<name>__<run>` (a retired column).
- **Families.** The exact numbers (`smallint`, `integer`, `bigint`, `numeric`), the floats (`real`, `double precision`), `date` with `timestamp`; every other type is a family of its own, and so is an array of each element type (ticket 17: Postgres has no comparison of an `integer[]` with a `bigint[]`, so an array kept in its family would need a cast in the fit test, the comparison and the proof of a rename; `integer[]` to `bigint[]` goes and comes). A column of the family of the mirror's keeps the mirror's type while every staged value passes into it unchanged (cast to the type and back gives the same value), whatever wider type the source declares. When one does not, mirror and change log are altered to the type that holds both. A narrowed source changes nothing. A column of another family goes and comes back in one run.
- **A key.** Compared with the mirror's primary key as a set, after renames. A first key or another key replaces the mirror as a whole under the new primary key; the change log gets a `D` for every old row and an `I` for every new one at the moment of the run. The keys of a change log are its comment on the column `_op`, and the history view has one branch per key, each over its own stretch of the log, cut by `_loaded_at` and `_op`. A primary key that a person changed by hand is put back.
- **A rename.** One column gone and one come in the same run, of one family, is a rename in mirror and change log with no row written, when the data prove it (equal values in at least 20 rows, at least 5 of them different, one candidate each way) or the table says `renamed = { new = "old" }`. A run that claimed the table before `renamed` was applied and would add its new column publishes nothing, also for a file, whose old column it fills empty (ticket 15), as for a new target name (decision 53), since after it the rename could act no more (ticket 14). A consumer's view on the column keeps working under its own column name. A small table, a flag and two candidates are never proven, nor anything for a table without a key or a change log or for a source without a catalog (file, REST): `renamed` states them. Two columns that swap names, or a name reused in the run its column was renamed, are seen by no loader, and every row of the two is a `U`.
- **Where it stops.** A table without a change log gets only additions, widening, a changed key and a stated rename; a column that is gone or of another family stops as before, and the reason says to drop it. A column of the mirror that the change log does not have is not known to be from the source and is never dropped or written. A table or view under the name of the change log or the history view that is not the program's (a change log is a table with `_run`, `_op` and `_loaded_at`, a history view a view with `_valid_from` and `_valid_to`) stops the run before anything else, and is never written, dropped or taken for the program's (ticket 17); the history view's name only for a table with a key and a change log, which alone has one, since 0.4.1 loaded beside a person's object of that name (review of ticket 17). A key column of another family or dropped from the mirror by hand (ticket 18), a key taken away while a change log exists, a key that no longer identifies a row, a comment on `_op` that is lost or names another key last than the one the change log is written under (ticket 15), a name that the change log keeps for a retired column, and a stated rename across two families stop with a reason that says the way out. What Postgres refuses because an object of a consumer depends on it (a view, a foreign key) stops the run and names the object, and so does a publication of the mirror's updates and deletes for a change of key, for which the primary key is its replica identity, with the way out `ALTER TABLE ... REPLICA IDENTITY FULL` (ticket 15); nothing is published. The stop names every object in the way of every change of the run, through the layers of views on views, so that one round of work clears it (ticket 12): Postgres's detail of a drop lists them all, and where it names one object for a changed type (a view, a rule, a trigger, a policy, a publication, a generated column) the catalogue gives the rest. A drop that would wait for a consumer's object in use is stopped instead, since the consumer may be waiting for the run (story 43), and the catalogue, which takes no lock, names what depends on the change. Every object is named with its schema, also one on the search path, as the other reasons name tables (ticket 13). A delivered column name longer than 63 bytes, which Postgres would cut, stops before anything is written and is named: the definition cannot give a delivered column another name, so the way out is in the source, a view or a file's header (a Postgres source cuts such a name itself, so a run never sees it there).
- **The flow.** The check makes a plan of all of this before anything is written, and every stop that follows from a rule happens there. Publishing is one transaction: it locks mirror, change log and history view in one statement with `NOWAIT`, tried again for up to ten seconds (since 0.11.0 with a wait for `SHARE UPDATE EXCLUSIVE` between two tries, holding nothing, which makes an autovacuum give way), and from then on waits for no other lock longer than 50 ms, far below the second after which Postgres looks for a deadlock, so that a reader of the mirror never waits long behind the run (one rule for every wait: a column a consumer's object is in the way of, a column added, a consumer's table with a foreign key to the mirror, the table's row while an `apply` holds it; a run that meets one lets go of everything and tries its publishing again, as it tries the lock, for up to ten seconds from its first try, and then fails, publishes nothing and says what may have been in use; failing at once, 2 of 265 such runs failed while `apply` ran in a loop, ticket 15; trying again, 0 of 281, and no reader of the mirror waited longer than 0.32 s, measurement 17), drops the history view, carries out the plan, applies the diff, creates the view and gives its grants again and puts back what else a person put on it (its comment and its columns', its columns' defaults, its options, its triggers and rules with their comments, its owner: carried over rather than stopped for, since a stop would leave a person no way to keep them, and nothing a person owns is dropped in silence; a rule or trigger that names a column the run renames, retires or drops stops the run instead, since created again from its text it would name another column or none, and so does an owner the run cannot keep, ticket 15), writes the columns table, notifies on `rowvioli_schema` and checks the target name last (decision 53). A run that is ended after `max_seconds` in a step that may outlast it says so and names the step: a widening with its column, the rows of the change log for a column that goes, the mirror replaced under another key, the proof of a rename, the read of a change log under two keys on the first run after the upgrade (ticket 14, measurement 16); the next run makes the same step again, so the reason says to raise `max_seconds` once. A grant on the history view comes back from the role that gave it: one a grantee passed on with its grant option is given as that grantee (`SET ROLE`), since Postgres 14 to 17 refuse `GRANTED BY` any role but the current one (ticket 13); where the worker's role may not act as the grantee, being neither a superuser nor a member of it that may `SET ROLE` to it, the grantee has lost `USAGE` on the view's schema, or it no longer holds the grant option (a column's grant it passed on outlives the table's option it was given under), the worker's role gives the grant itself, and a `REVOKE ... CASCADE` from the grantee no longer takes it.
- **The record.** `_rowvioli.columns` holds one row per column of a mirror and of its change log; `columns__log` and `columns__history` are its change log and history (the view with `_run` and `_op` of each version, and the run that ended it with that run's `by` and `note`, so that it alone tells a column closed by hand), written only by the publishing transaction, with the `_loaded_at` of the rows published in it. `by` says what caused a change: `source`, `definition`, `reader` (the version of the program or of the driver differs from that of the table's last successful run), `hand` (found by the run in the mirror or the change log) or `found` (the first fill, for what the run found and did not change; what the first run after the upgrade changes has its cause). A mirror renamed by hand appears under its new name, the old one closed. A renamed column keeps its old name in the columns table for the moments before the rename, where the history view of the mirror already shows the new one; `was` is the bridge. The columns table, like a change log, holds no proof against a person who may write it. Version 4 of `_rowvioli` adds these objects and the version of the program and of the driver to `runs`; `rowvioli init` brings a version 3 target to 4 and prints the grants a worker's role needs on them, and a worker of 0.4.1 refuses version 4.
- **What the sources deliver.** A column missing from one file, one page or one run of a file or REST table is empty and never goes, when the change log says it is the source's. The driver's version is an optional entry of the connector contract, `driver_version`, and the shipped connectors report the package they read with. So is a source without a catalog of its own, `catalog`: `"data"` for the file connector, whose columns are what one run's data hold, `"definition"` for REST, whose columns are those under `columns`; a connector of one's own may say either and gets the same rules, and one that says nothing has the rules of a database source (ticket 13).

**Decided by the owner during the build** (ticket 08, 2026-11-24), where it differs from the design:

1. A file or REST table without a change log stops again when a mirror column is missing from the data, with the old reason and its way out. The design emptied the column on every run, and a person's own column would have been emptied in silence.
2. `init`, bringing a target from version 3 to 4, prints the `GRANT` statements a worker's role needs on the new objects. The program grants nothing.
3. Every shipped connector says its driver's version, so that a changed driver is seen as `by = reader`.
4. Where the definition names the columns it is the catalog. A type named under `columns` that changes to another family goes and comes back like any column (a first type given to a CSV column that was loaded as `text` too), recorded `by = definition`; a column taken out of a REST table's `columns` leaves the mirror as one a database drops. The design stopped with the hint to pin it. A field named in `columns` and missing from the data is still empty and never goes. A type that a file brings itself (Parquet) in another family still stops with the hint to pin it under `columns`. Without a change log all of it stops, with the drop as the way out.
5. A type that a person changed in the mirror to another family keeps stopping, and the reason names the way out that works: drop the column from the mirror, and the next run brings it again.

**Decided after the review of ticket 08** (ticket 09, 2026-11-24):

6. A column of the mirror that the change log does not have stops the run also when the source brings its name in its family, where the design would have written the source's values over a person's. The way out the reason gives is the drop, after copying the values with the key into a table of one's own, also while the source lacks the name (ticket 10: adding the column to the change log took its values out of the mirror); a rename is none, since the renamed column stops the same. A column dropped from the change log by hand cannot be told from a person's and stops the same.
7. A pin taken out of the `columns` of a CSV, Excel or JSON table is a change of type by the definition: the column goes back to `text` or `jsonb` and comes back by the rules of item 4. A Parquet column still stops with the hint to pin it, and with the drop as the way out where a pin was taken out: the run keeps no memory of an earlier pin, and Parquet's own types can change.
8. A reason never shows a value of the source (the owner's word). A reason is read in the status view and in a worker's log by people who may not read the data. A value a type under `columns` does not take names the table, the column and the type; a `numeric` no decimal holds names its column. A database's message, of the source or the target, through ADBC or ODBC, reaches a reason by one rule, the SQLSTATE the driver gives, never its words: it is shown where the code is one whose message names objects, users or limits and never a value, and which an operator needs: a lost or refused connection, a refused login, a read-only transaction, a dependent object, a deadlock, a missing right (also SQL Server's, 42000 with native error 229 or 230, and Informix's, 42000 with native error -272, told by the driver's native error since 42000 is their catch-all), a full disk and other resources, an object in use, a cancel or a shutdown (an allowlist of SQLSTATE codes, 08000, 08001, 08003, 08004, 08006, 08P01, 08S01, 28000, 28P01, 25006, 2BP01, 40001, 40P01, 42501, 53000, 53100, 53200, 53300, 53400, 55006, 55P03, 57014 and 57P01 to 57P05; a code comes in only with the reason why its message holds no value, ticket 15), whatever its SQLSTATE where an ODBC driver failed to connect (`SQLDriverConnect`, before any row: the driver manager's `Can't open lib` is a 01000), and as Postgres's own message of a violated check, unique, foreign key, not-null or exclusion constraint, which names the constraint and shows no value, of SQLSTATE class 23 and not under a consumer's function, whose code may copy its words (ticket 15). Every other is withheld: a value's (class 22, whatever the driver's words: Postgres's `date field value out of range: 2000-13-01`, psqlODBC's after Postgres's message, SQL Server's in single quotes), every other code, also of a class whose other codes are shown, since a cast of a row's value or a function given one writes it into the message (`relation "Anna" does not exist` of `::regclass` in a view or a check constraint, `syntax error in tsquery: "…"` of `to_tsquery`, `invalid configuration parameter name "…"` of `set_config`, `could not open file "…"` of `pg_read_file`, `cross-database references are not implemented: …`; before ticket 15 whole classes were shown), a class the program does not know, a driver's `HY000` for everything or no SQLSTATE in its record, and every message raised under a consumer's code, a trigger on the target, a function a constraint, a column or a source view calls, whatever raised it, the code (`raise exception 'bad row %', NEW`) or Postgres inside it (`relation "Anna" does not exist` of an `EXECUTE`), in whatever language, also in C, which names no frame. The reason names what the program knows: the function where the context the driver gives names its frame (`PL/pgSQL function guard() line 3 at RAISE`, `SQL function "f" statement 1`, `PL/Python function "guard"`), the SQLSTATE, the source table, and the server log that has the message, of a source its server log or a trace, since SQL Server keeps no failed statement in its log by default (ticket 17) (`function guard() raised an error (SQLSTATE P0001) in the target; its message may hold a row's values, so it is left out here: the target's server log has it`, `a statement raised an error (SQLSTATE 22P02) in the source, reading public.orders; ...`). A message without a SQLSTATE, the program's own, a connector's, libpq's before a server answered, is shown, with a value that it quotes as Postgres does written `"***"`, but one whose type says that Python or Arrow built its words from the value they could not take, which no list of their forms can know: a `ValueError`, `ArithmeticError` or a library's `LookupError` and their kin, Arrow's `ArrowInvalid` and `ArrowTypeError` among them, also as a traceback ADBC relays, or one whose type ADBC cut away. It is withheld whole, as a database's message of a value is, and the reason names its type, the step and the table, and gives the two ways out: a value in the source its column's type cannot take, or, in a connector of one's own, its own exception where no value is at fault (`ValueError while reading the source (public.orders): Python or Arrow write its message from a value they could not take, …`); no log keeps its text, since a run process's stderr is discarded so that no driver writes a connection's secret there. A shipped connector says its own words for what is no value's fault (`rest`: a port out of range in its url). A plain `KeyError` or `IndexError` is shown, since in a connector it is mostly a field's name, `row["city"]`, and one the connection or the table's options raised for a key they lack reads as that missing value, one a row's dict raised as itself; a connector's own exception is its author's words, every other type too (`StopIteration`, `AssertionError`), also a `RuntimeError(f"… {e}")` that wraps a data error and so shows its value (the connector guide says which types are withheld, as the contract) (0.10.1; in 0.10.0 Arrow's forms were hidden by a list, which missed some and hid names) (tickets 12 to 14; before ticket 14 a value of the source was shown that way, and while publishing alone the target's message was told by its class). The price: a person finds the row and the message in the server's log, not in the reason, also a syntax error; that an object the statement reading the source table names does not exist (42P01, 42703, 42704, 42883, a schema's 3F000, ODBC's 42S02 and 42S22) the program says in its own words, which hold no value, with `rowvioli list` for the tables and the way to keep mirror and history when the table was renamed in the source (ticket 17); not covered, since a rule broad enough would hide names, are the message of a connector of one's own that holds a value and a message without a SQLSTATE that holds one unquoted (only the program's, a connector's and libpq's before a server answered are such), and a consumer's function that raises in a class that holds names (`permission denied` inside a function in C, an Informix routine's `RAISE EXCEPTION -272` with a text of its own) is shown, as the database's would be. Tried with Postgres through ADBC and psqlODBC; SQL Server's, MySQL's and Informix's drivers by their documented SQLSTATEs and native errors only (`tests/test_reason.py`), Informix's -272 under 42000 as the owner read it from a real source, since none of them is on the machine of the tests. So a reason shows no value as far as the program can tell one.

**Decided by the owner for 0.10.0** (2026-12-16, `.scratch/arrays/spec.md`):

9. A `text` or `text[]` column of the mirror whose source, one with a catalog of its own, now delivers a type of another family takes that type in place, as a widening, where the type, without `[]`, is one whose text reads the same under any setting of the target, `numeric` with or without precision and scale, `inet`, `cidr`, `macaddr`, `macaddr8`, `bit varying`, `time with time zone`, `tsvector`, `tsquery`, `pg_lsn`, `xid8`, `int4range`, `int8range`, `numrange` and their multiranges, and `daterange`, `tsrange`, `tstzrange` and their multiranges where every moment in the text is ISO, which every `DateStyle` reads alike, a `timestamptz` with its offset, which `TimeZone` does not read (ticket arrays/01: 0.9.1 to 0.9.3 wrote them so, a mirror of before 0.9.1 holds the source role's `DateStyle`, whose `'[03/04/2020,05/04/2020)'` the target would have read as March, without an error), and where every value of mirror and change log casts to it unchanged: a value a `numeric(p,s)` would round does not, nor, in a key column or one a consumer's unique index holds unique by itself (one column, no expression, no condition), two values that become one (`'10.0.0.1'` and `'10.0.0.1/32'` as `inet`; for the index, ticket arrays/02: Postgres refused to build it again in every run). So does a mirror's `integer[]` where the source delivers `bigint[]`, which is how 0.9.3 loaded an `oid[]`, and up to 0.10.0 a `regproc[]`. Mirror and change log are altered under the plan's lock, a consumer's object in the way stops the run and is named (a view, and an index on an expression, with a condition or an operator class of text, a check, exclusion or foreign key constraint whose function or operator the new type lacks, and a unique index or constraint on an expression, over several columns or with a condition, or an exclusion constraint, that values the new type makes one break; every one in one stop, whichever Postgres refuses first, 0.10.1), the history view is created again, the columns table records the type; also in the key, and without a change log. 0.9.3 delivered `numeric[]`, `money[]`, `inet`, the ranges and others as text, so every table without a change log would have stopped at its first run after the upgrade, and every other would have retired the column. The text is what the type once wrote, so the values stay; an array that arrived flattened gets its `U`. Not a date, a time, a timestamp, an interval or a range over them in another form, whose text the target reads by its own `DateStyle` and `TimeZone` (`'03/04/2020'` became another day in the change log), nor any other type, whose cast may read a text otherwise than it was meant (`'007'` as `7`, `'yes'` as `true`; the final review before 0.10.0): these, and a value that does not cast unchanged, keep the rule of another family (where a consumer's unique index holds the column, that rule stops and names it since 0.10.1, item 12), and a file's and REST's types, which the definition gives or the data guess, keep items 4 and 7. The schema becomes version 7 with no other change, so that a worker of 0.9.3 or before refuses the target: left running beside one of 0.10.0 it would deliver these columns as text again, and each would go and come at every run of either (the shakedown of 0.10.0).

**Decided after the shakedown of 0.10.0** (0.10.1):

10. A table under the target name that no run has published, none loaded under that name, without a change log and unknown to the record of the columns, is taken over only as it is: a run never drops, adds, renames or retypes a column of it nor changes its primary key, and stops naming every difference, both ways, with the way out to make its columns the source's or to give the table another `target_table`. Before, it got the stop of a mirror, `so a person drops them: ALTER TABLE ... DROP COLUMN ...`, and a column only the source had, a text the source now types, a narrower type or a missing primary key were changed in place: a `target_table` that named a consumer's table by mistake, followed literally, destroyed its data (with `pg_catalog.pg_class` as the target it proposed dropping 33 columns). A taken-over table whose columns are the source's still gets the source's rows in its first run, by item 11.

11. A run changes the rows of a table it has not published only where a change log keeps them: the change log begins with the table as the run found it, and without one the first run stops before it deletes or overwrites a row, until `max_delete_share = 1.0` lets one run through. The found rows are the change log's first `I` rows, at the moment of the claim, which the source's rows are of, so that they come before the run's own `D`, `U` and `I` rows, at its publish, in every reader: the history view shows the table as found until the publish, replaying the change log gives the mirror, and the columns table notes it on the record of the first column where the run deleted or changed a row. A table found as the source has it gets the change log of any first run. The stop names how many of the table's rows the source lacks and how many differ from the source's; a run that only adds rows loads. Before, the first run brought the found rows to the source's and began the change log with the rows left, and said it only in its counts: a table taken by mistake, a mistyped `target_table`, lost its rows in a run that ended `ok`, and `max_delete_share = 0` never showed the rows it overwrote (the shakedown of 0.10.1).

12. A column that leaves the mirror, one that goes or one that goes and comes, stops the run where a consumer's unique index or constraint, check, exclusion or foreign key constraint is on it, also one over several columns, and the reason names each once, in the one stop, with the way out of a view in the way; the mirror's primary key, the run's own, is no consumer's. Postgres drops such a guarantee with the column without a word, and the columns table noted it only afterwards: a unique index over a text column whose values would become one in the source's type went with the column it held unique (the review of 0.10.1). An index, a statistics object, a comment or a column grant still goes with the column and is named in the note.

Smaller departures of the build: the notification is not sent for a first fill that changed nothing; a type widened by hand in the mirror is followed in the change log by the plan, under its lock; the `file` connector marks the columns whose type a Parquet file brings itself, and only those stop at another family; a stated rename is stored with the table's options and never reaches the connector; the plan reads the key the columns table recorded for the table, so that a primary key that differs from the definition's is put back where the record has the definition's key, and, without such a record (the first run after the upgrade), as a person's where the definition is the one the table's last successful run loaded under, and otherwise by the key the change log can have been written under; where neither tells, the run stops and asks for the comment on `_op` (ticket 11 of schema changes: `runs.definition` hashes the whole definition and cannot say which table's key changed, and taking every such key for another one gave a wrong history); without a record, where the primary key is the definition's and the definition is not that of the last successful run, the change log must fit that key, and where it does not the run stops and asks for the comment on `_op` with the key it was written under, after which it changes the key as the definition would, and so where the change log fits neither the definition's key nor the primary key (ticket 19: a primary key changed by hand to the definition's new key before the first run of this version made nothing fire, and the history was read under a key that was not unique then; one changed to a third key got two comments, both false); a primary key that is the definition's where the record has another is one a person changed to the definition's new key before a run did, and the run changes the key as the definition would, from the recorded key, as it does where a person changed it to a third key meanwhile (ticket 18: the stop gave the comment there already, or one naming a key the change log was never written under); without a record under the target name (a mirror renamed by hand) the stop stays and gives the statement that puts the old primary key back, and a comment beside it only where the columns log noted the keys (ticket 19: without a note the comment was built from the definition's new key, and following it gave a wrong history); a retired column is known by the change log's comment on it, `{"retired": "<name>"}`, as the keys are by the comment on `_op`, and never by its name (ticket 13: a source column `x__2024` that went and came back stopped); the text to put back a lost comment on `_op` is the latest note in the columns log that holds it and is no older than the change log's first row, under whatever target name, this one's first (ticket 17: a change log created again, or one of an earlier target name, had other stretches, and scoping by the target name would lose a mirror renamed by hand; ticket 18: back under an earlier target name, the other's note was newer), and that of a retired column its note in the columns table, an old target name's only for a column the target name has not recorded otherwise (ticket 18: a source column named like it).

**Why.** Before, a table whose source dropped a column failed with every run until a person ran statements by hand, which left no record and deleted the column's values from the change log. A changed key cost the whole history. Two hundred tables give such stops at night for changes that needed no decision, and nobody could say afterwards when a column went or what its type had been. One idea carries it: the change log keeps what was, so the mirror may follow the source, and every change is a change of rows and recorded like one. A run needs a person only where somebody built on what would change, and Postgres knows that: a consumer who wants to be asked builds a view on the column. A mirror keeps its type while it holds every value, so a view on it does not stop a table that loads fine. A rename is recognised only where the data prove it, because a false proof points a consumer's view at another column.

**Price.** A dropped column and a column of another family cost one change log row per row, a changed key two and a rewrite of the mirror. "What changed yesterday" on such a change log lists every row (40 changes of a table of 100,000 rows gave 4.2 million log rows, 383 MB). Widening, a column that goes and a change of key rewrite or write mirror and change log under an exclusive lock, and a reader of the mirror waits meanwhile: on 500,000 rows a dropped column took 3.2 s with readers locked out 1.4 s, a widened `numeric` 4.7 s and 2.4 s, both together 6.8 s and 3.4 s (measurement 17); a worker ends a run at `max_seconds`, so the first widening of a large table may need it raised once. A view on a history view stops changes to any column of it, since the history view is dropped and created again. An upgrade that delivers a type in another family writes a row per row on every affected table once. A statement prepared on a mirror fails after its columns change, until it is prepared again. A change by hand is dated when a run that publishes notices it, and not at all while its table fails. A declared length of the source is not recorded: Arrow carries none, so `varchar(20)` and `varchar(200)` are both `text` and a change of a length leaves no trace; nor are the source's constraints, defaults and comments, which a mirror does not have. A source table dropped and created anew with other columns looks like rows that go: the run stops with the share of rows that would be deleted, and the reason says that the table may have been replaced or emptied and that `max_delete_share = 1.0` lets one run through, since the program cannot tell a replaced table from a broken source. The mirror's rows are the program's: a consumer's trigger on the mirror that changes a value the run writes, on insert and update, makes every run write the row again (one on insert alone until the next run, which updates the row, ticket 17), and its change log then holds the source's value where the mirror holds the trigger's; no check tells such a trigger from a source that changes without reading every row once more, so it is said in `docs/target.md` and not stopped (ticket 15). A row a person deletes from the mirror while a run compares (the run's lock is taken after the comparison, and only for a change of columns) comes back with its `U`, as 0.4.1's delete and insert brought it, so that the change log stays the mirror's; one deleted by hand after the run is back with the next run (ticket 18). A first run that creates the target schema and then fails leaves the schema, empty: it is created in a transaction of its own under a lock on its name, since two first runs of one source race on `IF NOT EXISTS`, and the next run uses it (ticket 15). The numbers of the proof, 20 rows and 5 values, are strict on purpose and are constants in one place. All workers of a target must run the same drivers, or the types of a table change with the reader.

**Rejected.**
- *A switch for the old behaviour, policy modes, contract files.* One flow (decision 3).
- *A stop when the reader changed, and a command that lifts it.* The change is recorded with `by = reader` and both versions, and nothing stops.
- *A rename assumed for a flag, a small table or two candidates.* A false rename is worse than a column that goes and one that comes.
- *Ending a change log by the program.* `log = false` and a key taken away still stop while a change log exists.

**Evidence.** `tests/test_columns.py`, `test_columns_go_and_come.py`, `test_types.py`, `test_keys.py`, `test_renames.py`, `test_init.py`, `test_file.py`, `test_checks.py`.

## 55. What the shakedown of schema changes found older than the branch

**Decision.** The owner had all of it fixed (ticket 12 of schema changes, 2026-11-24). Where it changes an earlier decision, that decision says so.

- **A numeric is never stored as another value** (decision 49). An unconstrained `numeric` with more digits before the point than a decimal holds fails the run and names the column, with the reason of more than 38 digits; Arrow's cast had wrapped such a value without an error, and `1.5e400` arrived as `0` with the run `ok`.
- **A table that inherits from a mirror keeps its rows** (decision 2). Every statement that reads, counts or deletes the rows of a mirror, and the first fill of a change log, names the mirror with `ONLY`, and the history view reads its change log with `ONLY`. A consumer's child table was read as part of the mirror: its rows became `D` rows, were deleted and counted towards `max_delete_share`. What alters the mirror's columns (a column that goes, a rename, a widening, a new column) still reaches the child, since Postgres keeps a child's columns those of its parent.
- **A new table goes first** (decision 20). A worker claims the tables that were never tried (status `new`) before the others, and among the others the most overdue, measured in its own `max_age`, as before. A new table is due the moment it comes, so it counted as overdue by nothing and waited behind every table that stayed overdue: 34 of 50 new tables were still `new` after four minutes with `max_age = "1s"` and `parallel = 8` (H4). When a table is due, `max_age` and `at` are untouched; only the order among due tables changes, and the order among new tables is as it was, none before another. A table whose runs failed takes its turn among the others by how overdue it is, also one that never loaded: otherwise tables that always fail, due again after each pause, would take every slot before the tables that load (review of ticket 12).
- **A pooler in transaction mode is refused, idle or busy** (decision 7). Every command reads `pg_backend_pid()` on its connection, on a second connection and on its connection again, once at its start; a run process leaves it to its worker. The second connection with the first one's server process, a connection that changed it, or a statement the driver loses (`SQLSTATE 26000`, `08P01`) is a pooler in transaction mode (a second connection the server or the pooler refuses, for want of a free one, is not asked), and the command stops with `a connection pooler in transaction mode is in front of the target; use session mode or connect directly` before it claims anything. Before, an idle pooler passed the two reads on one connection, and `run` and `work` failed with the driver's messages and left tables `loading` until the pooler restarted (H1). Tried with PgBouncer and PgCat, each in one version and one pool size, idle and with up to 16 busy neighbours, and PgBouncer idle handing five waiting server connections round-robin (measurement 14): none missed. Odyssey and Supavisor were not tried; a pooler that hands a server connection at random to the next client passes the check by chance, as often as it gives the control connection's own back to it. So session mode is the requirement, and the check a net.
- **A run that adds a column never waits while it holds a lock** (decision 17, story 43). It locks mirror, change log and history view in one statement without waiting, as for every change of columns; before, it added the column to the mirror and then waited for the change log, and a consumer that joined the history view with its mirror meanwhile had its query ended by Postgres as a deadlock (in 0.4.1 too). Found in the review of ticket 12.
- **A row the source changes is updated in place** (ticket 17). An update was a delete and an insert of the row, so a consumer's foreign key onto the mirror refused every run that changed a row it refers to, and one with `ON DELETE CASCADE` or `SET NULL` deleted or emptied the consumer's rows in silence (in 0.4.1 too). A row the source deletes still goes, and a foreign key that refuses it stops the run with the way out (delete the referring rows, or let the constraint do it). Deferring the constraint, which the shakedown tried, was rejected as the way out: it helps only where the row is still there after the run, cannot help a cascade, and needs a change of a consumer's object for what the program can do right itself. The price: a consumer's trigger sees an `UPDATE` where it saw a `DELETE` and an `INSERT`, and a consumer's unique index on a column that is not the key, which Postgres checks for each row an update writes, refuses values that two rows swap within one run (a chain too), which the delete and insert let through; the run stops naming the index with the way out, a constraint `UNIQUE ... DEFERRABLE` in its place, which Postgres checks at the end of the statement (review of ticket 17). No order of the updates avoids a swap, and falling back to a delete and an insert would bring back the cascade. This holds with a key only: without one (decision 59) a row of which any column changed is deleted and inserted, delete first, so a foreign key onto such a mirror refuses the run or, with `ON DELETE CASCADE`, deletes the referring rows, and a consumer's row trigger fires for the changed rows; rows that do not change are left alone, and naming a key keeps the referring rows.

- **A value never becomes another without a word** (decision 49, ticket 16). Where the program can tell, it reads the value right or fails the run naming the column and the type: every float through `odbc` is read as a double, since psqlODBC describes a `float8` so that the reader took it for a single; a Postgres timestamp of `infinity`, which the driver cannot write; a value the target's type refuses in staging, by the column Postgres names; an Excel date named under `columns`; a Parquet struct or map, as `jsonb`; text of a database that is not UTF8; a `uint64`, as `numeric(20,0)`; a Parquet decimal of more than 38 digits, a time finer than a microsecond and `uhugeint` under `columns`, and a date the driver gives as no date, read through `odbc` as its text, as psqlODBC gives a date's `infinity` (ticket 17; as a date it was the day of the run), which fail naming the column. Where only the driver knows (psqlODBC's booleans, time zone, infinite timestamps and BC dates), docs/connectors.md names the loss and the driver's setting that avoids it, where there is one, and nothing mends it.

**Why.** Each was a fault of a promise already made: the value as the source has it, and a run that never ends a consumer's query.

**Evidence.** `tests/test_run_mistakes.py`, `test_checks.py`, `test_pause_requests.py`; measurement 14.

## 56. A `file` source may lie in object storage, and DuckDB's `httpfs` is fetched, not shipped

**Decision.** `path` of a `file` connection may be an `s3://bucket/prefix` address, for S3 and what speaks its protocol (MinIO, R2, Google's interface). `key_id`, `secret`, `region` and `endpoint` are further values of the connection, sealed like every connection; without a key DuckDB's credential chain is used (the machine's role or environment). They reach DuckDB as a temporary secret in the run's process, never as a persistent one. With an `endpoint` the connector sets path-style addressing, and the endpoint is written with its scheme (`http://127.0.0.1:9000`). The checks of a directory hold by other means: a table with an empty part, `.` or `..` is refused and every listed object must start with `path` + `/`; the kind is the extension; an empty object is found by its size; a pattern is listed by DuckDB with every `?` read as `*` (its S3 listing has no `?`) and cut here, so each object is checked, and `rowvioli list` lists the prefix.

DuckDB fetches its `httpfs` extension at the first read of an `s3://` address, from its own repository into the user's home. Beside decision 38: it is no dependency of the package and no file of the repository, so nothing is shipped. A worker without internet access gets it brought along (`docs/package.md`).

**Deviation from the spec.** `region` and `endpoint` stay readable in reasons beside `path` (decision 47); `key_id` and `secret` are scrubbed. Neither is secret, and scrubbing `region` would also cut it out of DuckDB's own words (R2's region `auto` turns `auto_detect` into `***_detect`). Decided by assumption; the owner was asked and has not objected.

**Price.** A pattern over many objects is a listing and a size per object, and one request per object for its shape before the read. A refused bucket is DuckDB's `HTTP 403 Forbidden` naming the bucket, not a reason of the connector's own. Tried: MinIO only.

**Evidence.** `tests/test_file_s3.py`; `.scratch/after-0.5.2/issues/17-object-storage-checks.md`.

## 57. A change log may forget what ended longer ago than `log_keep`

**Decision.** `log_keep`, a duration in the notation of `max_age` on a source or a table, absent by default, which means forever. With it a run removes from the change log every row whose version ended more than `log_keep` ago, and every `D` row older than that. "Ended" is the row's `_valid_to` as the history view's branch for its stretch computes it: within each stretch of one key that the comment on `_op` names, by that stretch's key, before the `D` rows are left out. So every key keeps its newest row unless that is an old `D`, a version that is current or ended within `log_keep` stays however old its beginning, the history view needs no change and answers for every moment within `log_keep` as before, and the newest row of every key still gives the mirror. Complete now means that: replaying the change log from its last change of key gives the mirror, and the history holds within `log_keep`. This replaces "nothing is ever removed" of decisions 40 and 54. The pruning is part of the publishing transaction, after the change log got the run's rows, when the table's last pruning (`pruned_at` in `_rowvioli.tables`) is older than a day. A pruning that fails fails the run like any statement of the publish; for a missing `DELETE` on a change log somebody else owns the reason names the log and the right, and nothing is published. `apply` refuses `log_keep` on a table without a key or with `log = false`. The comment on `_op` is left alone, also when a stretch is emptied, and no column is dropped, so a retired column stays, also a retired key column the comment names. `_rowvioli.runs` and `_rowvioli.columns__log` are never pruned. A shorter `log_keep` acts at the next pruning, a longer one keeps from then on; what was pruned does not come back.

**Why.** A change log of a table that changes much grows without end, and the `DELETE` a person writes for it breaks it: rows removed by their `_loaded_at` cut the beginning off versions that are still current, and the history then says the row was not there. The rule in the words of the history keeps every answer within `log_keep`. Within each stretch, since over the whole log under the last key the rows of an older stretch may lack the new key's columns, fall into one partition and lose a version still within `log_keep` (cases J10 of `.scratch/schema-changes/cases.md`). Once a day and in the run: no second process, no schedule, no setting for it.

**Price.** A moment before `log_keep` is answered no more. The disk stops growing, but shrinks only by `VACUUM FULL` of the change log, which locks it. A pruning reads the whole change log, inside the publishing transaction and within `max_seconds`: the first pruning of a long change log can outlast it, and then every run fails alike, the pruning rolled back with the publish, until `max_seconds` is raised once. It is a named step (decision 54), so the reason says `while pruning the change log ...`. "Older than a day" counts from the last pruning, so a table loaded at the same time each day may be pruned every second day.

**Evidence.** `tests/test_history.py`, `tests/test_keys.py`, `tests/test_apply_mistakes.py`; cases J of `.scratch/schema-changes/cases.md`, tried in `.scratch/schema-changes/log-keep.sql`.

## 58. A run is asked before it is killed, and a worker's question to the target waits a minute at most

**Decision.** Where the worker ends a run (past `max_seconds`, or with its target connection lost) it asks first: SIGINT, which the run's driver turns into a cancel of what it waits for, the read of its source too, and a kill only if the run has not ended 5 seconds later; then it reads the run's row and writes its reason, unless the row says `ok`. A run whose worker died asks itself the same way and records `worker lost`. On Windows, which cannot send SIGINT to a process, a run is killed at once as before. The worker asks each of its own questions to the target in a thread of its own and gives it up after 60 seconds, the minute after which the keepalive frees a dead connection: a target that has not answered by then is unreachable as a refusing one is, and Ctrl+C and SIGTERM are heard while it waits. From 0.10.1 `status`, `apply` and `list` from the target give up their questions after 60 seconds too, with the same words; `init` waits, as it may wait for another `init`. A publish notifies `rowvioli_published` with schema, table, run and counts from its transaction, beside `rowvioli_schema` of decision 54.

**Why.** A worker whose target stopped answering, behind a paused host or a firewall that drops packets, could not be stopped: none of its questions had a bound, and a signal was seen only once the target answered. A run killed outright left a `postgres` source's read computing on for nobody. Both bounds are fixed, so `max_seconds` stays the one bound a person sets.

**Price.** A run ends up to 5 seconds after its `max_seconds`, and one that cannot be interrupted is killed after them (docs/open-points.md). A question of the worker that takes longer than a minute, such as a claim behind a long lock, counts as an unreachable target. A question given up leaves its thread and its connection to the driver until the connection's own timeouts end them.

**Rejected.**
- *A `statement_timeout` from `max_seconds`.* The server keeps it, so it cannot end a wait for a target that does not answer, and it would be a second bound beside `max_seconds` (the sixth shakedown left this choice open; the spec of 0.6.0 decided it).
- *The bound as a setting.* A second bound beside `max_seconds`, for what the keepalive already decides.

**Evidence.** `tests/test_work.py`, `tests/test_crashes.py`; `experiments/10_interrupt.py` and its findings in `.scratch/after-0.5.2/issues/01-experiment-interrupting-a-run.md`.

## 59. Without a key, the whole row is the key, and a row may occur more than once

**Decision.** A table without a key takes the path of every table with a key: staged, compared before the transaction, changed by its difference. The comparison groups staging table and mirror by every column and counts the copies on each side; publishing deletes the surplus copies, each by its place in the mirror checked against its values, and inserts the missing ones. Duplicates and NULLs need no rule of their own: copies are counted and NULLs count as equal. The counts of a run are the copies added as inserted and the copies taken away as deleted, none updated. A run fails and publishes nothing when a row it was about to delete was moved (`VACUUM FULL`) or removed from the mirror in between, and the next run compares again; another row deleted by hand goes through unseen, and the next run puts it back. When the diff takes away more than half of the mirror's rows, or a column of the source is widened in the mirror in a run that deletes a row (from 0.10.1; before, in every run that widened one), the transaction deletes all rows and inserts the staging table again, as every run did before, and reports the counts of that. `max_delete_share` still counts the shrinkage, the rows of the mirror minus the rows read. There is no new setting and no new object in the target. This replaces the price of decision 3 for tables without a key (its "deleted and re-inserted on every run"); decision 4's price, no change log, still holds; decision 54's replace of the mirror under a changed key stays.

**Why.** Deleting and inserting the whole table on every run left the mirror at twice its data when vacuum ran between two runs, and at every run's whole size while a long query, an open transaction or a standby held vacuum back; it wrote the whole table to WAL whether anything changed or not, and kept the publishing transaction as long as the delete and the insert. Users load large tables without a key often. With the whole row as the key, decision 3's one flow holds for every table.

**Price.** Values that Postgres counts as equal are not carried (`interval '1 month'` against `'30 days'`, `0` against `-0`), as for the columns of a table with a key, where 0.6.0 wrote the new value. A comparison of every column that the replace did not make: at 10⁷ rows with 1 % changed about twice the CPU time (26.2 s against 13.3 s for deleting all rows and inserting them again) and 30.4 s a run against 26.7 s with its vacuum; the keyed diff alone takes 18.7 s of CPU time (25.6 s of wall time). A table whose rows all change on every run pays the comparison and then the delete and insert of all rows, and takes up twice its size when vacuum runs between two runs and its whole size more per run while it does not (a mirror of 164 MB went to 983 MB in five runs under a held snapshot): no way of loading it keeps every reader's view and leaves no dead rows. Whoever has such a table names a key where one exists, or sets `autovacuum_vacuum_cost_delay = 0` on the mirror; the program sets no storage parameter and runs no `VACUUM`. A table without a key still has no change log and no history.

**Rejected.**
- *`TRUNCATE`, a swap by rename or by partitions.* Each shows an older snapshot an empty table, or breaks what consumers put on the mirror (decision 55).
- *A word in the definition that skips the comparison for a table that changes entirely.* Its cost is accepted until a user has such a table at a size that hurts.

**Evidence.** Experiment 18 of `docs/measurements.md`, at 10⁷ rows with 1 % changed: a fifth of the WAL (0.8 GB against 3.9 GB), 4.2 GB written against 10.3 GB, a transaction of 2.6 s against 16.3 s, a mirror of 1.65 GB that keeps its size against 3.29 GB; nothing changed writes nothing to the mirror. Five runs under a held snapshot took a mirror of 164 MB to 983 MB. `.scratch/keyless-bloat/research.md`.

## 60. The age counts from the read, a run begins early, and a table that cannot keep its `max_age` says so

> **Changed by decision 63.** Of a maximum age below 20 seconds, half of it counts instead of the ten seconds, at least three.

**Decision.** `age > max_age` means the promise is broken, and nothing else does. Three steps make it true. The age of a mirror is the time since the run that published it began: the target keeps that moment as `read_at` beside `loaded_at`, which stays the moment of publishing. A table is due when a run twice as long as its usual run time, plus ten seconds for a worker to take it, would still publish before the mirror reaches its maximum age: `read_at + max_age - (2 x usual_run + 10 s)`. The usual run time is the mean of this run's time (claim to publish) and the value before, so each older run counts half as much; only successful runs count. Both facts are written in the publishing transaction and computed into the due time on every query, so a changed `max_age` takes effect at once. The status view has a column `late` (the age above `max_age`, empty when kept, whatever the status) and a column `warning`, apart from `reason`: when twice the usual run time and ten seconds, the lead of the due rule, no longer fit into the `max_age` it says that the mirror gets older than its `max_age` before the next run can publish, since the table is then late in every cycle; when a table is late, due, not loading and not failed it says that it waits for a free slot of its source, if as many of the source's tables are loading as `parallel` allows, and else that no worker is free to take it. `rowvioli status --check` breaks on a late table too, with no grace time. The freshness view counts a mirror as late from `max_age` after the read of a publish began until the next publish, so a table that keeps its promise reads 100 %. The schema is version 6. There is no setting; the constants are in the view and the publishing statement. Version 8 (0.10.1) words the last warning `no worker took it: none is running (start rowvioli work), every slot is busy, or a worker's output says why`, since a worker that cannot start its run processes claims nothing either and says so only in its output (the shakedown of 0.10.0).

**Why.** A mirror was older than `status` said: `loaded_at` is the end of the run, the rows are as the source had them when it began. A run of 3 minutes on a table of `5m` left rows of 11 minutes just before a publish, with an age shown of 8. Nothing said that a run took too long, `status` showed `due now` whether by two seconds or two hours, and "older than `max_age`" was no alarm, because every table is older than it in every cycle. With the age from the read and the start early by the run, a mirror is never older than its `max_age` while a worker is free and twice the usual run time and ten seconds fit into it, and anything else is one condition a monitoring system asks.

**Price.** Every table is read a little more often: every `max_age` minus the lead. A table whose runs take a third of its `max_age` or more is read without a break. After one very slow run (a first load of two hours on an hourly table) the table is read without a break for some runs, until the estimate has halved its way down. A `max_age` under about twenty seconds cannot be kept and warns once its runs are known. The read moment is the claim, before the first row is read, so the age errs on the old side. A table that cannot keep its `max_age` breaks `--check` in every cycle until `max_age` is raised or the read is made faster. A table loaded at times of day whose `max_age` equals the gap between its load times (`at = ["02:00"]`, `max_age = "1d"`) is read twice per gap, early by the lead for its `max_age` and again at the load time: both promises are kept, and a `max_age` above the gap reads it once. Every worker is updated with schema version 6, and so is every machine that runs `status --check`.

**Rejected.**
- *Only the words changed* ("due after `max_age`", the run comes on top). Honest, and leaves no condition that means "promise broken".
- *The age from the read, the due time unchanged.* The age is honest, and every table is late in every cycle by its run.
- *The last run alone as the estimate.* One first load or one rewrite decides the next start.
- *Due at half the maximum age, no estimate.* Needs no stored run time and doubles the reads of every source.
- *The lead measured from due to published* (the wait for a worker included). Busy workers would make every table due earlier, which makes them busier.
- *A new status `late`.* Lateness comes with every status, so it is a column.
- *A setting for the lead, the weighting or the ten seconds.* One more thing to get wrong for no case that asks for it.

**Evidence.** `tests/test_status.py`, `tests/test_status_command.py`, `tests/test_upgrade.py`; `.scratch/freshness/spec.md`.

## 61. A table with `changed_at` reads what changed, unless somebody asked for it

**Decision.** A table may name the column of its source that says when a row last changed. A table that got old then reads the rows from the newest such time of its mirror, less one hour, and those without one; a table somebody asked for since the last published whole read began, by a request or a load time, is read whole. The first run, a failed whole read's next try, a run that would change columns or key, and the first run after `apply` changed how the table is read, read the whole too. A read of what changed deletes nothing. The target keeps one new fact, `whole_at`, and each run records from when it read (`read_from`).

**Why.** Every run read the whole table: 10⁶ rows of which 200 changed took 10 to 12 s, now 0.1 to 0.24 s (measurement 22). It was the most frequent gap in the shakedown of 2026-11-17 and the owner's first choice of a next step. What it gives up, deletions, comes back by what the definition already has: `at` says when the whole is read, so no setting had to be added for it.

**Price.** A deletion shows only after the next whole read, and a row the source changes without its time, or commits more than an hour after it, too. A table without `at` is read whole only when asked. The rows of the last hour are read again each time, and those of about the last half day where the column says no zone: a moment counts as the newest only if it is older than the last read in every zone, which the shakedown asked for (a row some hours ahead, or a server moved to UTC, made every later run miss every change, with the status `ok`). The newest time costs a read of the mirror, unless it has an index on the column.

**Rejected.**
- *A mode* (`incremental = true`). There is one flow (decision 3); the setting is a fact of the source, and staging, comparison and publishing stay as they are.
- *Storing the newest time.* The mirror has it, and a stored one could disagree with the mirror after a restore or a change by hand.
- *The newest time as it stands, or bounded by the zone furthest east.* Both lose changes without a word behind one row ahead of its time.
- *A setting for the hour or for how often the whole is read.* `at` says the second, and nobody has asked for the first.
- *Judging a read of what changed by `max_delete_share`.* It deletes nothing, and zero rows are its usual result.
- *Letting a connector without `read_changes` read the whole.* A setting without effect looks like one that works (decision 47), so the run fails and says so, and `apply` refuses it for `file` and `rest`.

**Evidence.** `tests/test_changed_at.py`, `tests/test_odbc.py`, `tests/test_upgrade.py`; `.scratch/release-0.11.0/spec.md`; measurement 22.

## 62. A statement is one round trip

**Decision.** The program sends each of its statements as text, its parameters written in as typed literals, and without the `COPY` the ADBC driver wraps a query in. `apply` alone keeps bound parameters, for the definition with its sealed connections. The rows still travel by `COPY`.

**Why.** The driver takes three round trips for a statement without a parameter and two for one with. Every benchmark had worker and target on one machine, where that costs nothing; with 10 ms between them a run of 100 rows took 3.3 s, now 2.0 s (measurement 23).

**Price.** The program writes its literals itself. The one place that does so (`target.execute`) knows a parameter from a string, a quoted name and a comment, and takes the statement out of the driver's error, which quotes it. A server that logs statements logs the values with them: names, counts and reasons, never a row's.

**Rejected.**
- *Several statements in one, or a pipeline.* The driver offers no pipeline, and a failed statement among several no longer says which it was.
- *One large catalogue query for a run.* It would save about ten more round trips and tie together questions asked at different steps.

**Evidence.** `tests/test_round_trips.py`, which counts the round trips instead of the time; measurement 23.

## 63. A short `max_age` and a long life need no care

**Decision.** Four rules for tables that load all the time, and one file.
- Of the lead of the due rule (decision 60) the ten seconds for a worker are at most half of `max_age` and at least three seconds. From `20s` on nothing changes.
- The pause after a failure begins with `max_age` where that is below a minute, and doubles up to a minute. From `1m` on nothing changes.
- A run deletes the runs of its table older than `runs_keep`, 90 days by default, at most a hundred, after its answer; the ones the freshness view reads stay. Without the right to `DELETE` they stay as well.
- A run that waits for its lock makes an autovacuum give way (decision 54) only while nothing else holds the table, and for a table that keeps failing only at its first, second, fourth, eighth try and so on.

What holds for the target as a whole has a file of its own, `rowvioli.toml` in the directory of the definition: `max_running`, which only SQL could set until now, and `runs_keep`. `apply` writes them and says each change; without the file it leaves them alone.

**Why.** The ten seconds ate a `max_age` of `10s` up: the table loaded without a break, seven runs a second for five tables, and `status` warned though the mirror was never older than a second. With `1s` a table that fails was tried again every second, for good. `_rowvioli.runs` grew by 140 MB a day in that set-up, and nothing but a statement in the documents took a row away. And a reader who holds a table for hours, or a consumer's constraint that fails every run, would have had its autovacuum cancelled at every try.

**Price.** A run of more than 90 days ago is gone, also for who never asked. A source file that was called `rowvioli.toml` keeps its sources, which is one exception to know; and the last setting taken out of the file stays in the target. A table with `changed_at` whose last whole read is older than `runs_keep` shows its next one without the number of rows to expect. A worker's role gets one more right with the upgrade. A `max_age` of `3s` and less still loads without a break, and `status` warns that it is not promised.

**Rejected.**
- *Defaults for all sources in the file, or the lead and the pause as settings.* The first is a third level to look at before a table's `max_age` is known; the others can only be set wrong.
- *A smallest `max_age`.* A definition that works would be refused; `status` says what cannot be kept.
- *A schedule for the deleting, or a command.* One more thing that has to run. A hundred per run is more than a run adds.
- *Deleting inside the claim or the publishing transaction.* The first holds the lock every claim shares, the second would fail a load for the sake of its log, and never comes for a table that only fails.

**Evidence.** `tests/test_status.py`, `tests/test_old_runs.py`, `tests/test_project_settings.py`, `tests/test_columns_go_and_come.py`. One worker, five tables of 2,000 rows, 55 s: with `5s`, `10s` and `20s` the oldest mirror was 3.2, 7.2 and 13.8 s old, in 20, 9 and 5 runs; with `1s` and `3s` below a second, in 192 and 161.

## 64. `changed_at` says when the whole table is read

**Decision.** `apply` refuses a table with `changed_at` where neither the table nor its source says `at`. A load time is one answer, `at = []` the other: the source deletes no rows, or somebody asks for the whole read.

**Why.** Only a whole read finds a row the source deleted (decision 61). Without a load time the mirror kept such rows for good, with the status `ok`, and nothing but the documents said so. The shakedown's beginner fell for it: the test by hand, `rowvioli run erp`, is a whole read, so the deletions seemed to arrive.

**Price.** One more word for a table that only grows. A definition of 0.11.0 with `changed_at` and no `at` is refused at its next `apply`; what is in the target already loads on.

**Rejected.**
- *A load time for every such table.* A table that only grows would be read whole every night for nothing, and one whose whole read another system asks for would be read twice.
- *A load time by default.* It needs a time zone, which nobody may guess (decision 36), and a large read that nobody ordered.
- *A warning.* `apply` runs in a pipeline, whose green output nobody reads.

**Evidence.** `tests/test_changed_at.py`; `.scratch/shakedown/eighteenth-run.md`, host C.

## 65. What a connector's author does not know, the program does

**Decision.** Four things, each where the mistake was made:

- `rowvioli.contract.batch(rows, schema, left_out=())` makes a batch of dicts and raises where one does not fit, naming the column and the row. `rest` uses the same code, and the documents show no other way.
- A run fails when a connector delivers a batch with the keys of the one before.
- `rowvioli read <source> [<table>]` reads as a run reads, without a target, and holds the rows against the contract and the key.
- The package brings a skill (`.agents/skills/rowvioli-connector/SKILL.md`), one page with a whole example. Tests run its code, and that of `docs/connectors.md`, against an API that misbehaves.

**Why.** It was measured, with coding agents that wrote connectors for SQLite and four HTTP APIs from the documents alone, and with a source that was then made to fail in ways the agent did not know. Asked to be careful, all nine wrote a connector that stopped every time. Asked in passing, three of six did not: two published nulls for a field the source had renamed and `12` for `12.5`, two read the same page without end. Both came from the documents' own example, `RecordBatch.from_pylist`. More rules in the documents would have asked the reader to know what the example got wrong. With the four things, asked in passing, all eight were clean; for an API no text of ours resembles it was none of three before and one of three after, and three of three once the skill said to count the rows against the source's `total`. With that, and nothing changed for it, a GraphQL API came next: none of three before, three of three after.

**Price.** `rowvioli.contract` is an interface now: a connector may import `batch` from it. `batch` handles every value in Python, as `from_pylist` does not; a connector whose library delivers Arrow does without it. A page that repeats is found only where it follows itself, not without a key, where equal rows are allowed, and not in a `RecordBatchReader`, which a driver makes.

**Rejected.**
- *An MCP server.* Every agent of the measurement had a shell, and the command line answered what it asked. A server would be a second interface to the same commands, with its own version and its own rights.
- *Lists of dicts from `read`* (decision 27 dropped them): the types would be guessed again, or named in a second place.
- *Options of `rest` for headers, cursors, nested fields and waits.* A small language in TOML, where thirty lines of Python say the same and can be tested.
- *A catalogue of ready definitions per API.* It would age without a test.

**Evidence.** `tests/test_connector_examples.py`, `tests/test_read.py`; `.scratch/connector-agents/measurement.md`.

## 66. A row says what it was made from, and proves it

**Decision.** `rowvioli why <relation> column=value` names the rows of the base tables a row was made from, its *makers*, and with `--since` the runs that changed it, with the rows that did. `rowvioli touches <table> column=value` goes the other way. Both are functions of `rowvioli.lineage` that take a connection and return a dict; the commands only print it. The code is in the package behind the extra `lineage`, whose one dependency is sqlglot (MIT).

- **Computed when asked, never recorded.** The views in the catalog and the compiled SQL in dbt's `manifest.json` are put together to one query from the base tables to the row, and that query is rewritten so that it returns the makers.
- **The answer proves itself.** The same SQL is run over the makers alone and must give the same row. What does not is shown as not proven.
- **The past is the change logs'.** The query runs over the base tables as they were after each publish, and a publish that moved the row is named with its run.
- **One read-only transaction**, no object in the database, no right beyond reading.

**Why.** Lineage tools draw which table feeds which. Whoever stands before a wrong number knows that already; they need the row and the change. rowvioli is the one place that has both: every row of the source and every change of it with the run that brought it, in the same database as the SQL above it. The theory is old (Cui and Widom 2000; Perm and ProvSQL built it into Postgres), but as an extension or a changed server, which nobody may install in a managed database, and without the time.

Rewriting SQL has many cases, and a wrong lineage is worse than none. The proof turns a mistake of ours into a visible one. While this was built it found joins in parentheses, nulls in a comparison, the same table used twice. It cannot find everything: SQL that we misread, such as `ONLY`, proves itself, so the answer is compared with the relation as well; and that nothing needed is left out where the row comes out all the same was tested by deleting rows, not shown to the user.

**Price.** It costs what the query costs, several times. It follows the SQL of today, also into the past. sqlglot changes fast: the range is bounded, and the tests run the shapes against real Postgres.

**Rejected.**
- *A user interface, a server, a catalogue.* The answer is a dict; what shows it is another product.
- *Recording lineage while dbt runs.* It would need a hook in every project, and know nothing of the runs before it.
- *An extension of Postgres* (ProvSQL): not in managed databases.
- *A package of its own.* It would have rowvioli's change log as an interface between two versions. `makers` knows nothing of rowvioli, so the split stays possible.
- *Lineage of columns.* Other tools have it, and it does not explain a value. A graph for them is ticket 02 of `.scratch/lineage/`.
- *Reading any table as of a moment.* The past is used only to explain a row.

**Evidence.** `tests/test_lineage.py` runs some seventy shapes of queries and checks for each by brute force that a row's makers give it again and that no row outside them is needed; `docs/measurements.md` has TPC-H, TPC-DS and the times.

## Corrections after the prototype

| Point | Before | Now |
|---|---|---|
| Decision 25, price | about half a second per table | 0.1 to 0.2 s per table |
| Decision 28, price | the driver decides the column types | the losses are named: `varchar(n)` to `text`, `numeric(p,s)` to `numeric`, no unconstrained `numeric` beyond 38 digits, chunks of about 16 MB |
| Decision 29, evidence | none | the prototype, with and without the counting lock |
| First screen of the README | `apply` and `work` | also `init`, `key new` and the two environment variables |
| Status view | one column `status` with `loading (worker etl-02)` and `failed: <reason>`, a column `table` | `status` and `reason` separate, `source_table`, no worker |
| `dead` | a stored run status | computed: a `running` row without its lock. Its table shows as `failed` with the reason `worker lost` |
| Answer of `run` | `"step": "check"` for a failed table | `status` and `reason`. The reason already says what failed |
| `run <source> <table>` with an unknown or disabled name | not covered | fails |
| `apply` on a target without `init` | not covered | says: run `rowvioli init` first |
| A missing `ROWVIOLI_TARGET_URL` or `ROWVIOLI_KEY_FILE` | not covered | `run` and `work` name it at start |
| Request while loading, and the run fails | not covered | one more run at once, then the pause |
| Share of deletions | checked in step 4 | checked after the diff, still before publishing |
| Chunk | a few thousand rows | the size the connector delivers, about 16 MB with ADBC |
| One file per source | a rule | a convention |

## Not examined

- **Ready-made tools.** Whether Sling or ingestr already cover most of this was never checked.
- **DuckDB as the engine.** DuckDB reads Postgres, CSV, Excel and JSON and can write to Postgres. The program would then be little more than SQL with a thin shell for lock and publishing. Whether it attaches MSSQL and Informix usefully is unknown. In this concept DuckDB is only the `file` connector.

## Corrections made while writing this up

The write-up reviewed the sketches from the discussion. These points differ from the pages linked in the README:

| Point | Before | Now |
|---|---|---|
| Staging table | unlogged table with a name per run, cleaned up after dead runs | TEMP table on the control connection (decision 6) |
| Connections per run | control connection plus a data connection | one |
| Source setting | `connection_env` | `connection_secret` |
| Row comparison | `ROW(s.*) IS DISTINCT FROM ROW(m.*)` | columns named explicitly; `*` compares by position and breaks after a column is added (experiment 6) |
| `run` | claims any waiting run | claims only runs of its own source and ends with its order |
| Types | "follow from the Arrow schema" | still true, but each connector has real mapping work, for example `numeric` through ADBC |
| Counting query | filtered on source only | also on the current database |
| Exit codes | 0, 1, 75 | 0 and 1 |
| Change log for tables without a key | not stated | none |
| Secrets | exported into the worker's environment at start | encrypted in the target, decrypted at the start of every run (decisions 15 and 19) |
| Names | `etl`, `_etl`, German column names | `rowvioli`, `_rowvioli`, English column names |
