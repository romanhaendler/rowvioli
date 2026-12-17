# Shakedown 2026-12-17, before 0.10.0: the types of a Postgres source, and a review of the code

Status: resolved (every finding is in 0.10.0 or in a ticket named below)

One wave of four Sonnet agents against the wheel `0.10.0` built from `review-0.10.0`, each narrowed to what 0.10.0
changes (`.scratch/arrays/spec.md`, `.scratch/review-0.10.0/spec.md`): H2 hostile source data (the types of a
Postgres source only), U1 upgrade from the released 0.9.3, H4 operation (the worker), P20 the consumer (statement
triggers, the columns that change their type). Beside them two Opus reviews of the branch. Not run: H1, P1, P3, P4,
P16, P18, P22 and the reviewers. Not covered by those that ran: the `file` and `rest` sources, a limit of processes
(a limit of open files stood in), a network cut, a clock set forward or back, a fleet over days, Postgres other than
16 by U1, H4 and P20 (H2 ran 14 into 19 and 19 into 14), a worker's role that is not the owner, table names with a
quote. ✓ = reproduced by the coordinating session or by the agent that fixed it.

| From | Finding | Where it went |
|---|---|---|
| U1 ✓ | A worker of 0.9.3 left running beside 0.10.0 delivered the columns that now arrive with their type as text again: with a change log they went and came back at every turn, a retired column each time, the history under the column's name NULL for the versions before; without one the old worker's reason said to drop the column the new one had made | fixed: the target's schema is version 7, which changes no object and which a program of before refuses; test with a worker of 0.9.3 left running |
| H2 ✓ | A column of a composite type, single or as an array, failed the run with the driver's words, `Can't map Arrow type 'struct' to Postgres type`, in 0.9.3 as well | fixed: read as its text |
| U1, H2 | A stop for a column of another family names one column per run: a table without a change log with two ranges of dates needed three runs | `.scratch/review-0.10.0/issues/01` |
| U1 | The history of a `daterange` and a `tstzrange` of before the upgrade stands under a retired column's name | as the changelog says; `.scratch/arrays/issues/01` |
| H4 | Under a limit that fails only some starts, `a run process could not start` is said after nearly every claim: 37 lines in 70 s | `.scratch/review-0.10.0/issues/01` |
| H4 | `run` under that limit ends with exit 1 and its cause, and names the tables it never tried nowhere | `.scratch/review-0.10.0/issues/01` |
| H4 | A worker that cannot start a run process leaves the status view saying `no worker is free to take it` | `.scratch/review-0.10.0/issues/01` |
| H4 | `apply` takes a postgres `url` written as keywords and values, which every run and `list` then refuse | `.scratch/review-0.10.0/issues/01` |
| H4 | A definition file that is not UTF-8 gives Python's sentence and not "save it as UTF-8" | `.scratch/review-0.10.0/issues/01` |
| P20 | A consumer's trigger function that names a table without its schema fails the run with a withheld reason that does not say why | `.scratch/review-0.10.0/issues/01` |

What held up: no mirror whose value or type differed from the source without a failed run, with arrays of 36 types
(nulls, the text NULL, quotes, braces, several dimensions, lower bounds), numeric with NaN, Infinity and 300 digits,
money under five `lc_monetary`, infinity single, in an array, as a key and without a key, the new types as keys,
opposed settings of source and target, Postgres 14 into 19 and back, 300 columns, a view as the source; every table
run twice, the second run without a change. The upgrade of 13 tables from 0.9.3: twelve types altered in place in
the three kinds of table, every reason's way out followed literally, the change log replayed gives the mirror,
grants, triggers, a check and a foreign key of a consumer kept, a view and an expression index named. A consumer's
statement triggers fired for a change alone and for the three exceptions docs/target.md names; 136 reads during
publishes of 50,000 changed rows saw no half state. The worker: a run process ended five seconds after its answer,
a library's lines skipped, a target restarted, a cause said once per spell, no password or part of one in any
output, the status view, a dump of the target or the server's log.
