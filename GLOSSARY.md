# Glossary

The binding vocabulary of the concept. If a term changes, it changes here, in `README.md` and in the pages under `docs/`.

| Term | Meaning |
|---|---|
| **Source** | A source system with a connection and a list of tables. By convention one file `sources/<name>.toml` in the definition. |
| **Source table** | A table, file or endpoint of the source that a connector delivers as rows. |
| **Target** | The one PostgreSQL database that holds the mirrors and the bookkeeping. The word is used for nothing else. |
| **Target name** | Schema and table together (`raw_erp.customers`). The definition gives no target name twice, counting `<table>__log` and `<table>__history`. |
| **Target table** | The table in the target that exactly one source table is loaded into. A table says where it lives: `target_schema` (default `raw_<source>`) and `target_table` (default the last part of the source table's name in lower case, `dbo.Customers` → `customers`; a file's name loses its extension, `customers.csv` → `customers`). The definition gives no target name twice, counting `<name>__log` and `<name>__history`. |
| **Mirror** | The content of the target table: what the source table looked like at the last successful run. It follows the source: a new column joins it, a type widens when a value needs it, and where a change log keeps what was, a column the source drops leaves it. |
| **Change log** | Second table `<target table>__log`, kept for every table with a key unless switched off. Every run appends what was inserted (`I`), updated (`U`) or deleted (`D`) and the moment it published (`_loaded_at`). It is complete or absent: replaying it from the last change of key (from its first row, where the key never changed) gives the mirror. With `log_keep` a run removes a row once the version it began ended longer ago than that, and a `D` row once it is older, so the newest row of every key stays and the history holds within `log_keep`; without it nothing is removed. The values of a column that left the mirror stay in it as long as their versions do (decision 57). |
| **History** | The view `<target table>__history` over the change log: every version of a row with `_valid_from` and `_valid_to`; `_valid_to` is empty while the version is current. The table as it was at a moment is one condition on it. |
| **Base table** | A table no SQL that rowvioli can read makes: a mirror, or any other table that is neither a view nor a dbt model. Where lineage ends. |
| **Maker** | A row of a base table that a row of a view or model was made from (decision 66). |
| **Proven** | Said of a row whose makers, alone in their tables, give the same row again under the same SQL. |
| **Key** | The columns that identify a row. Named in the definition. |
| **Columns table** | `_rowvioli.columns`: one row per column of a mirror or of its change log, with its type, its place in the key, whether the mirror has it and what caused its last change (`by`: `source`, `definition`, `reader`, `hand` or `found`). It has its own change log `_rowvioli.columns__log` and history view `_rowvioli.columns__history`, written by the publishing transaction only, so what a table looked like at a moment is asked as for rows. |
| **Family** | A group of types whose values pass into each other without a change: the exact numbers (`smallint`, `integer`, `bigint`, `numeric`), the floats (`real`, `double precision`), and `date` with `timestamp`. Every other type is a family of its own, `text` and `timestamptz` too. The list is fixed in the code. A type of the same family is kept or widened; one of another family is a column that goes and comes back. |
| **Retired column** | A column of a change log that keeps the old values of a column that came back in another family. It is renamed `<name>__<run>`, the run that retired it, and is no longer in the mirror. |
| **Plan** | What a run will do to the columns of mirror and change log besides adding new ones: renames, columns that go, columns to retire, types to widen, the key. Made in the check, before anything is written. |
| **Definition** | The directory of source files plus the public key. It names every table. `apply` writes it into the target. |
| **Connection** | Everything a connector needs to reach its source: address, user, password or token. A block in the definition, stored in the target as one ciphertext per source. |
| **Secret** | A single value that must not be in the definition, such as a password or a token. It comes from the environment when `apply` runs and replaces a `$NAME` placeholder in a connection. |
| **Worker key** | The key pair for connections. The public key is a file next to the definition and encrypts. The private key is a file on each worker and decrypts. |
| **Maximum age** | `max_age`: how old a mirror may get, counted from the moment the read of its rows began. Set per source or per table. |
| **Load time** | `at`: a time of day at which a table is due, in the table's time zone (`timezone`). Set per source or per table. A request the clock makes. |
| **Changed at** | `changed_at`: the column of the source that says when a row last changed. A table that has one reads what changed when it got old, and is read whole when somebody asked for it. |
| **Whole read** | A run that reads every row of the source table, as every run of a table without `changed_at` does. Only it finds deletions. |
| **Age** | The time since the run that published a table began: the age of its rows, not of its publishing. |
| **Promise** | That a mirror is never older than its maximum age, as long as a worker is free and twice its usual run time and ten seconds fit into it. `age > max_age` means the promise is broken, and nothing else does. A table breaks it for `rowvioli status --check` when it is late or `failed`, or due for longer than the grace time without loading. |
| **Late** | A table is late when its age is above its maximum age: the promise is broken. The status view shows the excess in the column `late`, empty when the promise is kept, whatever the status. |
| **Usual run time** | The average time of a table's successful runs, claim to publish, in which each older run counts half as much as the one after it; of a table with `changed_at`, of its reads of what changed. Kept per table in the target. |
| **Kept** | The share of the last 30 days (or of the time since a table's first publish, if later) in which its mirror was within its maximum age, from the view `_rowvioli.freshness`. `rowvioli status` shows it in percent. |
| **Due** | A table is due when the time computed from its facts has come: at once if never attempted, at the request if one came after the last run began, after the last success, early enough to publish in time: one maximum age after its read began, less twice the usual run time and ten seconds (half the maximum age if that is less, at least three seconds); or one pause after the last unsuccessful run. Or at the next load time after the last run began, if that is earlier. Computed on every query, never stored. |
| **Pause** | The wait after a run that did not succeed: one minute, then doubling, never longer than the maximum age. A maximum age below a minute is the first pause, doubling up to a minute. |
| **Request** | Asking for a load now by setting `requested_at` on a table. |
| **Run** | Loading one table once, in a process of its own. One row in `_rowvioli.runs`. |
| **Run status** | `running`, `ok` or `failed`, as stored in `_rowvioli.runs`. `dead` is never stored: it is computed. |
| **Table status** | `new`, `loading`, `ok` or `failed`. Computed in the view `_rowvioli.status`. |
| **Attempts** | Counter on a table: runs since the last success. |
| **Worker** | A process that looks for claimable tables (due, and within `parallel` and `max_running`) and starts a run for each. It is stateless and brings only its connectors, the address of the target and the private key. |
| **Slot** | One table a worker can load at a time. The number of slots per worker is `--slots`. |
| **Control connection** | The one connection to the target on which a run does everything: hold the lock, fill the staging table, check, compare, publish. |
| **Table lock** | A session-level advisory lock in Postgres per target table, held on the control connection. It ends with the connection. |
| **Counting lock** | A short lock that makes sure only one worker at a time counts and claims. |
| **Claim** | The step in which a run counts the running tables, takes the table lock of the most overdue table and counts the attempt. |
| **Staging table** | TEMP table of a run holding the current content of the source table. Visible only on the run's connection. |
| **Diff** | TEMP table of a run holding the rows that differ between staging table and mirror, each marked `I`, `U` or `D`. Without a key the whole row is the key: the diff holds the rows whose number of copies differs, each with how many to add or take away. |
| **Publish** | The one transaction that carries out the plan, writes the diff to the change log, applies it to the mirror and records the columns and the success. |
| **Dead** | A run that is recorded as `running` while nobody holds its table lock. Its table shows as `failed` with the reason `worker lost`. |
| **Connector** | One function, `read`, that attaches one kind of source, and optionally `read_changes`, which reads what changed. Installed on the workers by the operator. |
| **Chunk** | A portion of rows, as large as the connector makes it (about 16 MB with ADBC), that a connector delivers as an Arrow batch and that is written to the staging table as a whole. |

## Terms deliberately avoided

| Not | But | Reason |
|---|---|---|
| Job | source, table or run | "Job" meant all three at different points in the discussion. |
| Order, queue, waiting | due | Nothing waits in a queue. A table is due or it is not. |
| Schedule, scheduler | maximum age, load time | The definition says how old, and at which times of day. No next time is stored. |
| Scan, pattern | list of tables | Tables are named. Nothing is discovered while the system runs. |
| Secret store | connection | There is no table of secrets. A source has one encrypted connection. |
| Destination | address of the source | "Target" means the Postgres database only. |
| Mode, load strategy | (none) | There is only one flow. |
| Hash | (none) | Rows are compared column by column in the target. |
| Heartbeat, lease, fencing | table lock | The connection itself is the sign of life. |
| Landing | staging table | One term is enough. |
