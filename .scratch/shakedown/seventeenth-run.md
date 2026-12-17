# Shakedown 2026-12-17, before 0.10.1: three waves, each against the fixes of the one before

Status: resolved (every finding is in 0.10.1, in the docs, or named below as left)

Three waves of Sonnet agents against wheels of `0.10.1` built from `after-review-0.10.0`, and beside each wave two
Opus reviews of the diff, one of the run and the connectors, one of the worker, the reasons, the docs and the
changelog sentence by sentence. Each wave ran against the state that held the fixes of the wave before.

- Wave 1 (14 agents, in three groups of at most six): H1 install and target, H2 hostile source data with `file` and
  `rest`, H4 operation in a Linux container with real limits, U1 upgrade of three fleets of 23 tables, P1, P3, P4,
  P16, P18, P20, P22, and the reviewers P23, P24 (107 mutations by hand), P27.
- Wave 2 (6 agents): H5 targets of Postgres 14, 15, 16, 17, 18 and 19, U2 the upgrade under load over three paths
  (0.9.3 to 0.10.1, over 0.10.0, 0.10.0 to 0.10.1) with `init` during a run of 75 s, P16 and P20 again on the two
  decisions of this release, P18 again, H6 limits in a container (pids, open files, memory, a paused target, a cut
  network, another role's objects), H7 hostile data again and `odbc` with real drivers (psqlODBC, MariaDB,
  sqliteodbc).
- Wave 3 (1 agent): every red of wave 2 again, and the fixes attacked with healthy set-ups of a consumer.

Not covered by any wave: Windows, TLS with real certificates, SQL Server and MySQL's own ODBC driver, a fleet over
days, a clock set back on a real host (a test stands in), `init` waiting for a long lock, a hard kill of the worker
itself in a container, a stop and start of the target (a pause, a cut network and a restart of wave 1 stood in), a
full tablespace that Postgres reports (a full volume that makes it PANIC was run). ✓ = reproduced by a second agent,
by the agent that fixed it before it changed anything, or by the coordinating session.

| From | Finding | Where it went |
|---|---|---|
| P16 ✓ | Taking over a table another tool made deleted and overwrote its rows in a run that ended `ok`; the change log began after the diff, so the rows were nowhere | fixed, decision 54 item 11: the change log begins with the table as found; without one the first run stops before it loses a row |
| P18, P16 ✓ | A table rowvioli has not published got columns added, types changed, a primary key set, or a `DROP COLUMN` proposed | fixed, decision 54 item 10: never altered, the stop names each difference with the source's type |
| P20 ✓ | A column that goes, or goes and comes, dropped a consumer's unique index, check, exclusion or foreign key in a run that ended `ok`; with the cast to `inet` two equal values stayed | fixed, decision 54 item 12: the run stops and names each |
| P16b, R2 ✓ | A consumer's `BEFORE` trigger returning `NULL` or a rule `DO INSTEAD` on the mirror: `ok -1`, the row stays, the change log says it went (before 0.10.0 as well) | fixed: the rows each statement changed are compared with the rows meant; an instead rule stops the run by name |
| R3 ✓ | That comparison stopped a healthy mirror with a value-changing trigger once the source dropped a column | fixed before release: a row the run wrote is never "kept"; a property test over a consumer's triggers and rules |
| P16b, R2 ✓ | A partitioned or inherited table at the mirror's name was loaded into: rows in the mirror and in no change log, every later run failing | fixed: what is no ordinary table stops by its kind; a table found with a child is not taken over; a partition loads |
| H7 ✓ | Through `odbc`: an unsigned `bigint` of MariaDB as -1, a negative `time` as `00:00:00`, sqliteodbc's largest integer as -1 and its fraction of a second dropped, a `tinyint` of 200 as -56, each in a run that ended `ok` | fixed: integers are read one size wider and fail where they do not fit, times are read as text; a MariaDB `time(n)` with a fraction now fails with the cast to run (the library cannot tell a negative time otherwise) |
| H7 | psqlODBC gives a `uuid` in capitals, sqliteodbc a `real` of 15 digits | docs/connectors.md: the driver does it |
| U2 ✓ | A table without a key was rewritten as a whole when a column took its type in place (`+31 -31`), in 0.10.0 as well | fixed: only where that run also deletes a row |
| P18 ✓ | A statement a reason proposes named another column for a name with a line break, a quote and a backslash | fixed: `reason.pasted`; 200 random names dropped by the statement as printed |
| P18, R2, R3 ✓ | A row's value in a reason: behind a cut with quotes of its own, with a line break, before `\r\n`, in Python's and Arrow's messages | fixed: Postgres's quoted value by `VALUE`; a message whose type says it is built from data is withheld whole, any other shown whole (decision 54 item 8) |
| P18, H2, H5 ✓ | A row's value, or `integer out of range` at every run, in the target's server log from the run's own checks | fixed from Postgres 16 (`pg_input_is_valid`, a range test); 14 and 15 documented in docs/target.md |
| P18b, W3 ✓ | A password in a url without `@host` quoted by the driver as a port | fixed: `apply` refuses it, and the scrub covers a stored one |
| P18 | The query string of a `rest` address in a reason; a key file others can read | fixed: cut from reasons; a warning at each start |
| P18b | A worker with its documented rights can point one table's row in `_rowvioli.tables` at another mirror | left: the worker may write every mirror anyway; no right is gained |
| H4, H6, R2 ✓ | A limit of processes said at every round under one of its faces (a failed start, a thread, SIGABRT) | fixed: one set of causes per spell; the limit named with its way out, also for open files |
| H6 ✓ | A run process the system killed after its claim showed as `worker lost` | fixed: the worker names the signal, with memory for SIGKILL |
| H6 ✓ | `status`, `apply` and `list` hung on a target that takes the connection and never answers | fixed: the bound of `run`, 60 s; the sentence names a lock as well |
| H4 ✓ | `run` printed no JSON when it lost its target; a run process that may start no thread died without a cause | fixed |
| H1, H6 | Missing rights named no statement; a mirror of another role failed in the target's words | fixed: the `GRANT` and the `ALTER … OWNER TO` to paste, with the real role |
| P1, H1 | The status warning named no command; help texts; a newer target's refusal named no way out | fixed: schema version 8 for the warning; `install it here too` |
| P4 ✓ | A connector's `rowvioli:infinity` of `True` ignored without a word; a type without an equality failed in the target's words | fixed: the contract refuses both and quotes the text |
| P16 | Rows another writer put under the key's values failed every run in the target's words | fixed: the reason gives the `DELETE` |
| H2 | Objects in the way named one per run; a failed cast blamed on the source; `WARNING: there is no transaction in progress` | fixed |
| P18b | A source table with a dot in its name could not be loaded | fixed: `list` writes it quoted |
| R2 | After the bookkeeping is rebuilt a mirror without a change log counts as not published | documented in the changelog and docs/operation.md: the program cannot tell it from another's table |
| P3 | No way back after `init` in the docs; `hugeint`, `varchar(n)`, `char(n)` wrong in the docs | docs, the way back run with 0.9.3 |
| P23, P24 ✓ | Tests: a type could be deleted from the in-place list unnoticed; 32 of 107 mutations survived; upgrade tests skipped without their tags, two of four in CI; roles with fixed names | fixed: every in-place type tested single and as an array; a test for each surviving mutation that is not equivalent; CI fetches every tag and fails without one |
| P27 | Doc text told twice; two tests that proved nothing | fixed |
| H5 | A Postgres 19 target writes a `pg_lsn` with a leading zero | docs/connectors.md |
| H4 | A source that holds its connection takes every slot | documented, unchanged |
| P4, H7 | `rest`: a 404 after the last page fails the run | left: a wish; paging ends at an empty page |
| H7 | A changed Parquet file stops one column per run | left |
| P1 | A key that names a missing column fails only at the run; the wheel carries no docs | left |

What held up: on targets of Postgres 14 to 19 the same types, values, stops and words; the upgrade from 0.9.3 and
from 0.10.0 with `init` during a run, old workers left running, the way back from a backup, and a history view that
answers for moments before the upgrade as it did (over 0.10.0 the ranges of dates go and come back once, straight to
0.10.1 they do not); the two decisions against every unique index, check, exclusion and foreign key tried (several
columns, partial, over an expression, deferrable, not valid) and against a take-over of twelve tables in every
disorder; a Postgres source under opposed settings with domains, ranges, arrays of every shape and a chain of forty
type changes; statements a reason proposes pasted as printed under twenty kinds of hostile names; no secret of 1 to
12 characters in any output under any failure of a connection; thirty healthy set-ups of a consumer's triggers,
rules, children, row security without `FORCE` and materialized views that stop no run; a worker that recovers without a restart
when a limit is raised, a target comes back or a network returns.

Compared with the sixteenth run: that run found a worker of the older version undoing the new types; this one found
no defect in what 0.10.0 changed about types beyond the keyless rewrite, and found instead what no earlier run had
looked at: a table that is not the program's, a consumer's guarantees, a consumer's triggers and rules, and `odbc`
with drivers other than Postgres's. Each wave still found defects in the fixes of the wave before (the false alarm
of the row comparison, the patterns that hid too little and too much), which is why the last state was reviewed
once more before the release.

## The last look, at the state that is released

Two more hosts and three reviews went over the final state, after the three waves.

| Who | What it found | Where it went |
|---|---|---|
| F2 (52 tables with a consumer's objects on mirror and change log) | Row level security with `FORCE` and a policy that hides rows: a keyless table ended `ok` at every run while the mirror grew, a keyed one failed with a duplicate key, in 0.10.0 as well | fixed: the run stops before it reads, naming the ways out; a policy that lets every row through stops too, which the changelog says |
| F2 | A role that is no superuser wrote `permission denied to set parameter "lc_messages"` into the target's server log at every connection, in 0.10.0 as well | fixed: the program asks first whether the role may |
| F2 | A mirror that is a partition: the statement a reason gave for a column that left failed pasted; a column that came failed with a withheld message | fixed: the run stops naming the parent and the `DETACH PARTITION` |
| F2 | The stop of a trigger that keeps rows named only the table | fixed: it names the trigger and gives the `DISABLE TRIGGER` |
| F2 (a connector's author) | A `KeyError` was read as a value the connection lacks whatever was looked up; the guide contradicted itself on Arrow's errors | fixed: only the connection and the options raise that reason |
| F2 | A consumer's own `RAISE` is withheld with the function named; columns a consumer added to a mirror with a change log leave one per run | left |
| The review of the whole diff | The staged values of a `postgres` source were read twice on Postgres 16 and later; leftovers of the rounds | fixed: the pre-check is for the other connectors |
| The review of the words | The changelog as a list of rounds; eight places of the docs behind the program; Ctrl+C in `status` ended in a traceback | fixed |
| The review of that last patch | The partition stop counted work on the change log alone, so that a parent a consumer widened stopped every run; the row security stop offered `DISABLE ROW LEVEL SECURITY` to a worker that is not the owner; on Postgres 14 a trigger of a partition's parent was not named | fixed |
| The review of the patch after that | The row security stop offered `OWNER TO` the worker's role, which only a superuser can run and which takes the former owner's rights; a key change on a mirror that is a partition stopped; an innocent `BEFORE INSERT` trigger was named beside the one that kept an update | fixed: `BYPASSRLS` is the only way offered where another role owns the table |
| G1 (a target that writes German to a worker that is no superuser; Postgres 14 and 18) | A right the worker's role lacks read only as SQLSTATE 42501, without the `GRANT`; the server's German words for a view and a column stand in an English reason | the first fixed, the second left |
| F1 (a beginner by the README; the upgrade from 0.10.0 beside a 0.10.0 left running as the control) | nothing | |

What held up in it: every harmful object on the 52 tables stopped its run and no healthy one did; nine tables of
four connectors equal to their sources after every step of the ordinary path; the output of `run`, `status` and
`work` and of 25 commands with ordinary mistakes the same as 0.10.0's; a person who deletes or changes rows of the
mirror while a run compares stops no run but where the row is put back.
