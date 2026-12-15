# After 0.5.2: what the shakedowns left, and the promise measured, announced and widened

Status: resolved (in 0.6.0 on branch `after-0.5.2`; groups, part 8, left out by the owner)

Written 2026-12-02 from a read of the whole project at 0.5.2 and the owner's choice of that day: every correction the
shakedowns left open, change logs that may forget (optional), and five extensions: the promise measured, a signal at
publishing, a check for monitoring, groups of tables published together, files from object storage.

Cut into the tickets under `issues/`: 01 to 09 are release 0.5.3, 10 to 23 release 0.6.0, and `Blocked by` gives the
order. "Order" at the end proposes the two releases.

**Decided by the owner on 2026-12-02, after the spec was written:** everything is one release, 0.6.0, and **groups (part 8, stories 61 to 78, testing decision 14) are left out**: only a `postgres` source can give one moment, every other group would promise no more than one `_loaded_at`, and the risk that a user reads more into `group` is too high. Schema version 5 carries no column for a group. Tickets 20 to 23 are `wontfix`; ticket 19 keeps what the prototype found.

## Problem Statement

**What the shakedowns left.** Twelve shakedowns found things that were marked "left" or "open" and never closed:

- A worker whose target stops answering (a paused host, a firewall that drops packets) cannot be stopped: no query of
  the worker has a bound, and Ctrl+C and SIGTERM are seen only when the target answers.
- `rowvioli run` under cron or CI ends on SIGTERM without a line; only `work` handles it.
- A key file that holds something other than a key answers `Incorrect padding`, with no path and no way out.
- A run ended after `max_seconds`, with its target lost or with its worker killed, leaves its query computing in the
  source, and every retry adds one.
- When the acknowledgement of the COMMIT is lost, or the kill after `max_seconds` lands during it, `run` says
  `failed` for a table that is published.
- `key new` in the definition's repository puts the private key where it gets committed. A source that left the
  definition keeps its sealed connection in the target. Control characters pass in connector option names and in
  `type`; invisible and bidirectional characters pass in names and can show a name reversed. A non-ASCII digit in
  `max_age` gets a message that contradicts what the person sees.
- `docs/open-points.md` still says "at the release of 0.2.0", has an empty section, and calls the migration of the
  schema unbuilt, which 0.5.0 built. Eight files under `.scratch/` carry `needs-triage` for work that is done.
  CI tests Python 3.11 to 3.13 only.

**Change logs only grow.** They are on by default and nothing prunes them (open points, "Known limits"). A table of a
million rows loaded every five minutes for a year keeps every version it ever had.

**Nobody can say whether the promise was kept.** The one sentence of the project is that a mirror is as fresh as its
maximum age. `status` shows this moment; nothing answers "was it so last month", nothing tells a consumer that new
rows are there, and nothing lets a monitoring system ask without parsing a table.

**Complete ends at the table.** A consumer always sees a complete table, but `orders` and `order_lines` are read and
published at different moments (decision 8 names this as its price and reserves "an explicit group of a few tables").

**Files have to be local.** The daily export lies in a bucket more often than on the worker's disk.

## Solution

One sentence per part.

1. **A worker can always be stopped, and what it says about a run is what the target says.** Its questions to the
   target are bounded; `run` answers SIGTERM as it answers Ctrl+C; a run that is ended is asked to stop before it is
   killed, so that its read in the source stops with it; and for a run it did not hear finish, the worker reads the
   run's row before it calls it failed.
2. **Messages name the cause and the way out**, for the key file, the private key next to the definition, digits and
   names; a source that leaves the definition leaves no connection behind.
3. **The pages say what is true at this release.**
4. **A change log may forget what ended long ago**: `log_keep = "365d"` on a source or table. Without it nothing
   changes. With it the history is unchanged for every moment within that time.
5. **The promise is measured**: `_rowvioli.freshness` says for each table which share of the last 30 days it was
   within its maximum age, and `rowvioli status` shows it in a column `kept`.
6. **A publish says so**: `NOTIFY rowvioli_published` with the table and its counts.
7. **`rowvioli status --check` is the check**: it prints the tables that break the promise and exits 1, or prints
   nothing and exits 0.
8. **A group of tables is published together**: `group = "sales"` on the tables of one source. They load as one,
   publish in one transaction and carry the same `_loaded_at`; from a Postgres source they are read at one moment.
9. **A `file` source may lie in object storage**: `path = "s3://bucket/exports"`.

```toml
[erp]
type     = "postgres"
max_age  = "1h"
log_keep = "365d"

[erp.tables]
"public.orders"      = { key = ["order_no"], group = "sales", max_age = "5m" }
"public.order_lines" = { key = ["order_no", "line"], group = "sales", max_age = "5m" }

[exports]
type    = "file"
max_age = "1d"

[exports.connection]
path   = "s3://acme-exports/daily"
key_id = "$S3_KEY_ID"
secret = "$S3_SECRET"
region = "eu-central-1"
```

```
$ rowvioli status
source  table               target                  max_age  age  due     kept    status  reason
erp     public.orders       raw_erp.orders          5m       2m   in 3m   99.1 %  ok
erp     public.order_lines  raw_erp.order_lines     5m       2m   in 3m   99.1 %  ok
crm     contacts            raw_crm.contacts        1d       3h   in 50s  71.4 %  failed  62 % of the rows would be deleted, ...

$ rowvioli status --check; echo $?
source  table     target            max_age  age  due     kept    status  reason
crm     contacts  raw_crm.contacts  1d       3h   in 50s  71.4 %  failed  62 % of the rows would be deleted, ...
1
```

## User Stories

### A worker can always be stopped

1. As an operator, I want Ctrl+C to end `work` and `run` within seconds also while the target does not answer, so that I never need `kill -9` for my own tool.
2. As an operator, I want SIGTERM to do the same for `work`, so that a service manager's stop does not run into its kill timeout.
3. As an operator, I want a target that has not answered a worker's question for a minute to count as unreachable, with the line the worker already writes and the reconnecting it already does, so that a silent target and a refusing one look alike.
4. As an operator, I want the line `the target is reachable again` after such an outage as after any other, so that the log closes what it opened.
5. As an operator with cron or CI, I want SIGTERM to end `rowvioli run` with one line that names the signal and the number of runs it ended, so that a cancelled pipeline leaves a trace.
6. As a pipeline author, I want `run` ended by SIGTERM to exit with 143, as it exits with 130 after Ctrl+C, so that the exit code says what happened.
7. As a reader of `docs/operation.md`, I want SIGTERM described for `run` as it is for `work`, so that I know that its tables close as `worker lost` and load at the next start.

### A run that is ended stops reading

8. As the administrator of a source database, I want a run ended after `max_seconds` to cancel its query in my database, so that retries do not pile up queries that nobody reads.
9. As the administrator of a source database, I want the same when the run's target connection is lost and when its worker is killed, so that every way a run ends without publishing ends its read.
10. As an operator, I want a run that does not stop when asked to be killed a few seconds later, as today, so that `max_seconds` stays the one bound of a run (decision 43).
11. As a reader of the open points, I want the limit that remains written down (a run process killed with `kill -9` itself, a machine that fails, a connector that cannot be interrupted), so that I know where a source still computes for nobody.

### What a worker says is what the target says

12. As a pipeline author, I want `run` to answer `ok` with the counts for a table whose publish committed although the acknowledgement was lost, so that I do not rerun or alarm on a table that is fresh.
13. As an operator, I want the worker's line for a run it ended to read `ok` when the run's row says `ok`, so that the log and `_rowvioli.runs` never disagree.
14. As an operator, I want the reason `ended after max_seconds` not to replace an `ok` on a run or its table, so that a kill that came a moment too late leaves no false failure.

### Messages and names

15. As an operator, I want a key file that holds no key to be named with its path, what is wrong with it and where the right one comes from, at the start of `run`, `work` and `list`, so that I do not search for "padding".
16. As a person who runs `key new` beside the definition, I want the answer to say that `worker.key` must not be committed, so that the private key does not land in the repository.
17. As a reader of the README, I want the same sentence where `key new` is introduced, with the line for `.gitignore`.
18. As a security officer, I want a source that leaves the definition to lose its sealed connection in the target at that `apply`, so that an old password is not kept for whoever holds the key.
19. As an operator, I want a source that comes back to be sealed anew by the `apply` that brings it back, so that leaving and returning needs no extra step.
20. As a security officer, I want `apply` to refuse a control character in a connector option's name and in `type`, as it does in the names of sources and tables, so that nothing the definition names can forge a line.
21. As a security officer, I want `apply` to refuse an invisible or bidirectional character (zero width, U+202E, U+FEFF) in a source name, `target_schema` and `target_table`, with the character shown as an escape, so that no target name reads other than it is.
22. As an operator, I want every line and every cell the program prints to show such a character as `?`, so that a name that comes from a source (a CSV header) cannot show reversed either.
23. As a person who typed `max_age = "1٣h"`, I want the message to say that it takes the digits 0 to 9, so that it does not tell me a number is no number.
24. As an author of a `file` source, I want an option value that is a control character (`sep = "\t"`) to keep working, so that the check does not break a working definition.

### The pages

25. As a reader of `docs/open-points.md`, I want its first line to name the release it describes, no empty section, and the migration described as it is built (one step per version from 3 on), so that the page can be trusted.
26. As a reader of the same page, I want the index for finding a dead run no longer listed as blocked, once the step that adds it exists.
27. As an agent picking up work, I want every file under `.scratch/` whose work is done to say `resolved` and where it went, so that `needs-triage` means what it says.
28. As a user on a current Python, I want CI to test every released CPython for which the dependencies ship wheels, and the classifiers to name them, so that "it installs" is tested.

### A change log may forget

29. As an operator, I want `log_keep = "365d"` on a source or a table, so that a change log stops growing without my writing a `DELETE` that breaks it.
30. As an operator, I want nothing to change for a table without `log_keep`, so that the setting is a choice and no migration of behaviour.
31. As an auditor, I want the history view to show for every moment within `log_keep` exactly what it showed before pruning, so that a pruned log is still a true one.
32. As an auditor, I want a version that is current, or ended within `log_keep`, never to be removed however old its beginning is, so that "since when is this value so" keeps its answer.
33. As a consumer who replays a change log, I want the newest row of every key to give the mirror after pruning as before, so that the log stays complete in the sense that matters.
34. As an operator, I want a row deleted from the source to disappear from the log `log_keep` after its deletion, so that the log is bounded for tables that lose rows too.
35. As an operator, I want pruning to happen in the run, at most once a day per table, so that there is no second process, no schedule and no setting for it.
36. As an operator, I want a pruning that fails (a right that is missing on a log somebody else owns) to fail the run with a reason that names the log and the right, with nothing published, so that there is no state "published but not pruned".
37. As an operator, I want `apply` to refuse `log_keep` on a table with `log = false` or without a key, so that a setting without effect is a mistake I see.
38. As an operator, I want a shorter `log_keep` to take effect at the next pruning and a longer one to keep from then on, and the page to say that what was pruned does not come back.
39. As a reader of `docs/target.md`, I want one paragraph that says what a pruned log still answers and what it does not (a moment before `log_keep`), and that the disk stops growing but shrinks only by `VACUUM FULL`.
40. As a reader of the glossary, I want "Nothing is ever removed from it" replaced by the rule, so that the vocabulary stays true.
41. As an auditor, I want `_rowvioli.columns__log` left alone by `log_keep`, so that what the tables looked like is never pruned by a table's setting.

### The promise measured

42. As an operator, I want a view that says for each table which share of the last 30 days its mirror was within its maximum age, so that I can answer "was it as fresh as promised".
43. As an operator, I want the worst age in that time beside the share, so that one long outage is not hidden in a good percentage.
44. As an operator, I want the measure to begin with a table's first publish when that is later than 30 days ago, and to say since when it measures, so that a new table does not start at zero.
45. As an operator, I want `rowvioli status` to show the share in a column `kept`, so that I see it where I already look.
46. As an operator with a role that may read only the status view, I want `kept` empty and no error, as progress is today.
47. As a reader of `docs/operation.md`, I want it said that the measure uses the maximum age of today for the whole time, that load times (`at`) are not part of it, and that it reads `_rowvioli.runs`, so that I know what a pruned or rebuilt bookkeeping does to it.
48. As a reader of `docs/definition.md`, I want "never older than five minutes" replaced by what the program does (due at five minutes, published after the wait for a worker and the run), so that the page promises what the measure will show.

### A publish says so

49. As a consumer, I want a notification on a channel `rowvioli_published` whenever a run publishes, with schema, table, run and the rows inserted, updated and deleted, so that my job starts when the data is there and not on a timer.
50. As a consumer, I want it sent by the publishing transaction, so that I never hear of a publish I cannot see, and never miss one that committed while I listened.
51. As a consumer of a group, I want one notification per table of the group, all at the same commit.
52. As a consumer, I want a publish that changed no row to notify too, with zeros, so that I can tell "nothing new" from "no worker".
53. As a reader of `docs/target.md`, I want the channel beside `rowvioli_schema`, with a `LISTEN` example and the sentence that every role of the database can listen and so sees table names and counts.

### The check

54. As an operator, I want `rowvioli status --check` to exit 1 when a table in scope is `failed`, so that cron, a monitoring agent or a Kubernetes probe can ask one command.
55. As an operator, I want it to exit 1 as well when a table has been due for longer than a grace time without loading, so that a fleet with no worker alive is noticed although nothing failed.
56. As an operator, I want the grace time to be five minutes unless `--grace 30m` says otherwise, so that the moment between due and claimed does not alarm.
57. As an operator, I want it to print only the tables that break the check, in the form of `status`, and nothing when none does, so that cron mails me exactly when there is something to read.
58. As an operator, I want `--check` to take a source and a table as `status` does, so that I can check what matters to one consumer.
59. As an operator, I want an unreachable target to exit 1 with the message on stderr as every command does, so that "cannot ask" is no green light.
60. As an operator, I want `status` without `--check` to keep exiting 0 whatever the state, so that nothing that calls it today breaks.

### Groups

61. As a consumer, I want `orders` and `order_lines` published in one transaction, so that no query of mine sees lines without their order.
62. As a consumer, I want the tables of a group to carry the same `_loaded_at` for one publish, so that their histories at one moment fit together.
63. As a consumer of a Postgres source, I want the tables of a group read at one moment of the source, so that they fit together and not only arrive together.
64. As an author of a definition, I want to say it with `group = "sales"` on each table, so that there is no new block and no new file.
65. As an author, I want `apply` to refuse a group that spans two sources, so that "one moment" stays something a source can give.
66. As an author, I want `apply` to refuse a group whose tables differ in `max_age`, `at`, `timezone` or `max_seconds`, naming the two tables and the setting, so that "loads as one" needs no rule of precedence.
67. As an author, I want `apply` to refuse a group with more tables than the source's `parallel`, naming the way out, so that a group that could never be claimed is found at `apply`.
68. As an author, I want a group of one table to be allowed and to behave as a table without a group, so that I can build a group table by table.
69. As an operator, I want a request for one table of a group (`rowvioli run erp public.orders`, `requested_at`) to load the group, so that asking for a part cannot break the whole.
70. As an operator, I want a group to take one slot of a worker and to count with all its tables against `parallel` and the total limit, so that the limits keep meaning what they count: held table locks.
71. As an operator, I want one failing table to keep the whole group from publishing, its own reason on its row and on the others a reason that names the group and the table that failed, so that I see at once which one to fix.
72. As an operator, I want the safety limits checked per table as today, so that a group does not weaken them.
73. As an operator, I want `max_seconds` to bound the group's run as a whole, so that there is still one bound.
74. As an operator, I want the worker's lines and `status` to show every table of a group with its own counts, and `runs` to keep one row per table, so that nothing I read today changes its shape.
75. As an operator, I want a table that joins or leaves a group to do so at the `apply` that says it, with a run in flight finishing as it was claimed.
76. As an author of a `file`, `rest` or `odbc` source, I want a group to publish together although its tables are read one after the other, and the page to say that only a connector that can gives one moment.
77. As an author of a connector, I want the addition to the contract to be optional, so that my connector keeps working unchanged.
78. As a reader of the decisions, I want a new decision that takes up what decision 8 reserved, with its price: one broken table holds its group, and a group is as slow as the sum of its tables.

### Files from object storage

79. As an author of a `file` source, I want `path = "s3://bucket/prefix"` to read the same kinds of file with the same options as a directory, so that moving the files changes one line.
80. As an author, I want the access key and secret as values of the connection, filled from the environment at `apply` and sealed like every connection, so that there is no second way for secrets.
81. As an operator on a cloud machine, I want a connection without a key to use what the machine offers (its role, its environment), so that no key has to exist.
82. As an author, I want `endpoint` and `region` in the connection, so that MinIO, R2 and Google's S3 interface work.
83. As an author, I want a pattern (`orders_*.csv`) and `rowvioli list` to work under a bucket prefix as in a directory.
84. As an operator, I want the reasons I know (no such file, no file matches, the file is empty, files of two kinds) in the same words, and a refused or unreachable bucket in one line that names the bucket and no secret.
85. As a security officer, I want a table to stay inside its `path`, in a bucket as in a directory.
86. As an operator of workers without internet access, I want the page to say what DuckDB fetches at the first read from a bucket and how to bring it along, so that the first run does not fail in production.
87. As a reader of `docs/connectors.md`, I want the limits said: which stores are tried, what a pattern over many objects costs.

## Implementation Decisions

### Corrections

- **The worker's questions to the target do not hold its main thread.** Signals are handled between Python
  instructions, and the driver waits inside C; so a pending statement must be waited for in a way that stays
  interruptible, with a bound of 60 seconds (the keepalive already frees a dead connection after about that, measured
  on Linux only). Past the bound the connection is given up and the loop takes the path it has for an unreachable
  target. This is for the worker's own connection; the control connection of a run is bounded by `max_seconds`.
- **`run` handles SIGTERM as the loop handles SIGINT**: the run processes are killed, one line, exit code 143. Nothing
  is recorded, the tables close as `worker lost` (decision 7). `work` keeps decision 33: SIGTERM lets its runs finish.
- **A run is asked before it is killed.** Where the worker kills a run today (after `max_seconds`, with its target
  connection lost) it interrupts it first and kills it when it has not ended after a short grace (5 seconds). An
  interrupted run cancels what it waits for and ends; a run whose worker died (`orphaned`) does the same for itself
  before it exits. The ADBC driver cancels its pending statement on an interrupt, which the worker's own comment on
  the process group relies on; **the first ticket tries this in an experiment** (what the `postgres` connector's
  source sees, what `arrow-odbc` and `httpx` do, what an interrupt during COMMIT does) before anything is changed.
  The order "kill first, write the reason afterwards" of `docs/target.md` becomes "ask, kill, then write". No
  connector gets a timeout of its own and no `statement_timeout` is set: decision 43 stands.
- **For a run it did not hear finish, the worker reads the run's row.** Before it says or records `failed` for a run
  it ended, lost or saw die, it looks at `_rowvioli.runs`: a row that says `ok` gives an `ok` line and answer with
  the row's counts. The publishing transaction records the success, so the row is the truth.
- **The key file is read at the start**, where it is opened today: each line must be a private key in the form
  `key new` writes. The message names the path and says where the right file comes from.
- **`key new` says more, writes nothing more.** Its answer names that `worker.key` is not to be committed. It does
  not write a `.gitignore`.
- **`apply` empties the connection and key id of a source it disables.** A run that claimed before reads what it
  read. `list` from the target and `run` already say that such a source is not in the definition any more.
- **Names.** The check for control characters covers connector option names and `type`. Unicode format characters
  (category Cf) are refused in source names, `target_schema` and `target_table`, and written as `?` wherever the
  program prints. Option values and names that come from a source are stored as they are.
- **Pages and housekeeping** are changes of text: `docs/open-points.md`, the status lines under `.scratch/`
  (the shakedown runs three to eight and `source-data.md`, `schema-changes/cases.md`, `out-of-the-box/spec.md` and its
  tickets 05 and 16, `migration/spec.md`: its mechanism is built, its first step is still "Not built"), the CI
  matrix and the classifiers.

### Schema version 5

One step, 4 to 5, by the mechanism of decision 54. It adds:

- on `_rowvioli.tables`: the time a change log is kept, the moment it was last pruned, the name of the group;
- an index on `_rowvioli.runs` by table and run (bounds the search for a dead run, open points, and serves the
  freshness view);
- the view `_rowvioli.freshness`.

`init` prints the grants the step needs as it does for version 4. A release with this step says in its changelog
that every worker is updated with it (the rule of `.scratch/migration/spec.md`: the versions are equal or the
program refuses).

### A change log may forget

- **The setting** is `log_keep`, a duration in the notation of `max_age`, on a source or a table. Absent means
  forever. `apply` refuses it where no change log is kept.
- **The rule, in the words of the history**: a row of the change log is removed when the version it began ended more
  than `log_keep` ago, and a `D` row when it is older than `log_keep`. So every key keeps its newest row (unless that
  is an old `D`), the history view needs no change, and its answer for any moment within `log_keep` is the same.
- **Where**: in the publishing transaction, after the diff is written, when the last pruning of this table is older
  than a day. A failure fails the run like any statement of the publish.
- **Changes of key** (decision 54) need care: the history view has a branch per key and the log is complete from its
  last change of key. The rule is applied within each stretch of one key; the first ticket states this as cases
  beside the existing ones of schema changes before it is built.
- **A new decision** replaces "nothing is ever removed" (decisions 40 and 54, glossary "Change log"): complete means
  that the newest row of every key gives the mirror and that the history holds within `log_keep`.
- Not pruned: `_rowvioli.runs`, `_rowvioli.columns__log`, retired columns.

### The promise measured

- **`_rowvioli.freshness`**: one row per enabled table with the start of the measure (30 days ago, or the table's
  first successful run if later), the share of that time in which the mirror's age was within `max_age`, and the
  worst age. Computed from the successful runs of `_rowvioli.runs`: a mirror is late from one `max_age` after a
  publish until the next publish. Nothing is stored.
- **It is strict.** A table is due at its maximum age and published after the wait for a worker and the run, so
  every cycle is late by that much and no table reads 100 %. That is what happened; the pages that say "never older
  than" are corrected. Whether a table should become due earlier by the length of its usual run is a question for the
  owner (see "Further Notes"), not part of this spec.
- **`rowvioli status` gets the column `kept`** between `due` and `status`, one decimal, empty where there is no
  measure or the role cannot read the view.

### A publish says so

- `pg_notify('rowvioli_published', ...)` in the publishing transaction, for every publish, with a JSON payload of
  schema, table, run, inserted, updated, deleted. Same form as `rowvioli_schema`, which stays.

### The check

- `--check` and `--grace <duration>` on `status`. A table breaks the check when its status is `failed`, or when it is
  not loading and has been due for longer than the grace time (default `5m`). Both come from the status view; the
  command computes nothing but the comparison with the grace time.
- Exit codes: 0 nothing breaks it, 1 something does or the target could not be asked.

### Groups

- **`group`** is a setting of a table, a name. Glossary: **Group**, the tables of one source that are loaded by one
  run process and published in one transaction.
- **`apply` checks** one source per group, equal `max_age`, `at`, `timezone` and `max_seconds`, and no more tables
  than `parallel`.
- **Claim**: a group is claimable when one of its tables is due and all its table locks are free and within the
  limits; the claim takes them all under the counting lock. A request for one table is a request for the group.
- **Run**: one process, one control connection, a staging table and a diff per table, every check per table, then
  one publishing transaction that carries out each table's plan, log, mirror and record. One row in `runs` per table.
  When one table fails, nothing is published; its row carries its reason, the others
  `group sales was not published: public.order_lines failed`.
- **One moment of the source** is an optional addition to the connector contract; the `postgres` connector gets it
  (one transaction with one snapshot for the group's reads). Its shape is found by a prototype in the first ticket of
  this part. Without it the tables are read one after the other.
- **A new decision** takes up decision 8's reserved exit and names what stays: every table without a group is on its
  own.
- This part is the largest and touches the claim, the run and the publish. It is built last and can be left out of
  the release without touching another part. If its tickets seem to need more than Opus, they are cut smaller first.

### Files from object storage

- **`path`** of a `file` connection may be an `s3://` address. `key_id`, `secret`, `region` and `endpoint` are
  further values of the connection; without a key DuckDB's credential chain is used. The values reach DuckDB as a
  secret that lives in the run's process only.
- **The same checks** as for a directory, by other means: a table inside its `path`, the kind by extension, empty
  files, patterns expanded by the connector so that each object is checked, `tables` for `list`.
- **DuckDB's `httpfs` extension** is not a dependency of the package: DuckDB fetches it at first use. A new decision
  says so beside decision 38, and `docs/package.md` and `docs/connectors.md` say how a worker without internet
  access gets it.
- `path` stays readable in reasons (decision 47); every other value of the connection is scrubbed as today.
- Tried: S3 itself is not; an S3-compatible store in a container is.

### Who implements

| Work | Model |
|---|---|
| The experiment on interrupting a run, the bounded questions of the worker, "ask, kill, then write", the row as the truth | Opus |
| SIGTERM for `run`, the key file, `key new`, the emptied connection, names, digits | Sonnet |
| Pages, status lines under `.scratch/`, CI matrix | Sonnet |
| The step to schema version 5 with its fixture | Sonnet (the mechanism exists) |
| `log_keep`: the cases with changes of key, then the rule | Opus |
| The freshness view and the column `kept` | Opus for the view's query, Sonnet for the column |
| The notification, `status --check` | Sonnet |
| Groups: the prototype of the contract and the claim, then run and publish | Opus, in at least three tickets |
| Object storage | Sonnet, after one Opus look at how the checks carry over |
| Review of each release at the end | Opus |

## Testing Decisions

- **The existing seam, nothing new.** Tests start the program as a real process against real PostgreSQL in Docker
  through the `rv` fixture and look only at what a person or a consumer sees: stdout, stderr, exit codes, the
  target's tables and views. No test imports the program.
- **A good test** states one sentence of this spec and would pass if the part were rewritten. It matches what
  carries meaning (a table, `ok`, a count, a reason), not a whole line.
- **No simulated clock.** Facts with fixed dates are written into `_rowvioli.tables`, `_rowvioli.runs` and a change
  log, and the output is read (prior art: `tests/test_status.py`, `tests/test_history.py`).

What is tested, with its prior art:

1. A worker whose target stops answering ends on SIGINT and on SIGTERM within seconds, and says the target is
   unreachable after the bound. The target's container is shared by all tests, so the test puts a forwarding socket
   of its own between the worker and the target and stops forwarding. (`tests/test_work.py`)
2. `run` on SIGTERM: the line, exit code 143, no run process left. (`tests/test_work.py`, the SIGTERM test of `work`)
3. A run ended after `max_seconds` on a source query that computes long (`pg_sleep` in a view): the query is gone
   from the source's `pg_stat_activity` within seconds. The same with the worker killed. (`tests/test_crashes.py`)
4. A run whose row says `ok` while the worker lost it: `run` answers `ok` with the counts and exits 0. The row is
   set up by the test. (`tests/test_crashes.py`)
5. A key file of garbage, of a wrong length, empty: the message with the path, for `run`, `work`, `list`.
   (`tests/test_key.py`, `tests/test_run_mistakes.py`)
6. A source removed from the definition has no connection in the target after `apply`; applied again it loads.
   (`tests/test_apply.py`, `tests/test_secrets.py`)
7. Control and format characters in the places named, each refused with its escape; `sep = "\t"` passes.
   (`tests/test_names.py`, `tests/test_apply_mistakes.py`)
8. `init` brings a target of version 4 to 5: `status` before and after shows the same tables, a run loads, a second
   `init` changes nothing; the released 0.5.2 is the fixture. (`tests/test_upgrade.py`, `tests/test_init.py`)
9. `log_keep`: with a log written by the test over fixed dates, the history view at moments within `log_keep` is
   equal before and after the pruning run; the newest row per key equals the mirror; a current version of any age
   stays; an old `D` goes; no second pruning within a day; a table without `log_keep` loses nothing; after a change
   of key the same holds. (`tests/test_history.py`, `tests/test_keys.py`)
10. `log_keep` with `log = false` or without a key fails `apply`. (`tests/test_apply_mistakes.py`)
11. `_rowvioli.freshness` over runs with fixed dates: the share and the worst age for a table always in time, one
    with a long gap, one younger than 30 days, one never published. `status` shows `kept`; a role with the status
    view alone gets an empty cell. (`tests/test_status.py`, `tests/test_status_command.py`)
12. A listener on `rowvioli_published` receives one message per publish with the counts of `runs`, also for a run
    that changed nothing, and none for a run that failed. (the test of `rowvioli_schema` in `tests/test_columns.py`)
13. `status --check`: exit 0 and no output when all is well; exit 1 and exactly the offending rows for a failed
    table and for one due longer than the grace time; `--grace` moves the line; a loading table does not break it;
    plain `status` exits 0 on the same target. (`tests/test_status_command.py`)
14. Groups: a reader that polls two tables of a group during many runs never sees one without the other's matching
    rows (the source changes both in one transaction each time); both carry one `_loaded_at`; a failing table keeps
    both mirrors and both logs as they were and both reasons read as specified; a request for one loads both; every
    refusal of `apply`; the limits are never exceeded. (`tests/test_run.py`, `tests/test_pause_requests.py`,
    the reader loop of the sixth shakedown)
15. Object storage: the tests of `tests/test_file.py` that carry over (a CSV, a Parquet file, a pattern, `list`, an
    empty object, no match, a table outside `path`, a wrong secret scrubbed) against an S3-compatible store in a
    container, started by the harness only for these tests and skipped with its reason where the image is missing,
    as the pooler's tests are.

Not tested: real S3, GCS or R2; a group across a connector that cannot give one moment beyond "published together";
Windows; pruning a log of real size (a measurement for `bench/`, run when the owner asks).

Disk space: the object store adds one image and one container to a session. The harness's rule stands: containers
and volumes are removed after the session, and free disk and Docker's usage are looked at before a full run.

## Out of Scope

- Reading only rows from a timestamp on, the command `request`, `apply --diff`, a time of the last load readable
  without `_rowvioli`: named in the same review, not chosen.
- A preview of what a stopped run would delete: proposed, not chosen.
- Pruning `_rowvioli.runs` and `_rowvioli.columns__log`.
- A table becoming due before its maximum age so that it is published within it.
- Alerts sent by the program, metrics endpoints (Prometheus, StatsD). `status --check` and the notification are
  what other tools attach to.
- Groups across sources, groups whose tables have different maximum ages, a common moment for a whole source.
- Azure Blob Storage (another extension and another way to authenticate), `https://` addresses, moving or deleting
  a processed object.
- Windows, a real machine failure, ODBC against SQL Server and Informix: still not verified, still in the open points.
- The owner's local branches that are merged (`run-lines-0.5.1`, `schema-changes`, `missing-right-0.5.2`): not
  repository work.

## Further Notes

- **Order.** Two releases. **0.5.3**: stories 1 to 28, no change of the schema. **0.6.0**: schema version 5, then
  `log_keep`, the freshness view with `kept`, the notification and the check, object storage, and groups last.
  Each release gets its shakedown narrowed to what it changes (`docs/agents/shakedown/README.md`).
- **Decided here by assumption**, because the owner chose the parts and not their details; each is one sentence to
  overturn:
  - A run is interrupted before the kill; no `statement_timeout` from `max_seconds` (the sixth shakedown left this
    choice to the owner).
  - `apply` gives no warning for a password written plainly in a source file, and a duplicate-key reason shows no
    value (both left as they are; a value in a reason is source data in logs).
  - Pruning removes rows inside the publishing transaction, once a day, and fails the run when it fails.
  - The freshness measure is strict, over 30 days, with today's maximum age.
  - A publish that changed nothing notifies too.
  - The check's grace time is five minutes; `failed` breaks it at the first failure.
  - A group's tables must agree in `max_age`, `at`, `timezone` and `max_seconds`.
  - Object storage means S3 and what speaks its protocol.
- **A finding of this review for the owner:** `docs/definition.md` says a table is "never older than five minutes".
  By the model (decision 20, `loaded_at + max_age`) it is due at five minutes and older than that until its run has
  published. The freshness view will show it for every table. Either the pages say it (this spec), or a table
  becomes due earlier (a change of decision 23, out of scope here).
- **Simplicity.** The owner's rule holds: one carrying idea, no pile of rules. Parts 5 to 7 add no setting to the
  definition; `log_keep` and `group` are one word each and absent by default. If a part needs a second setting while
  it is built, that is the sign to stop and ask.
- The five extensions were proposed on 2026-12-02 and checked against the pages and the code that day: none existed.

## Comments

- 2026-12-15: The owner answered the question left open under "The promise measured": a table becomes due earlier
  by its usual run time, and the age counts from the read. See `.scratch/freshness/spec.md`, "What this changes in
  what 0.6.0 built".
