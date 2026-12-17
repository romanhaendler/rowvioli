# The review before 0.10.0

Status: resolved (in 0.10.0; what is left stands in issues/)

Six reviewers read the whole program on 2026-12-16 (their reports: `reports/`). This file says what of it is
taken into 0.10.0, what is the owner's and what is left, so that the work can be picked up where it stopped.
A letter and number name a finding of a report (`B3`: report B, finding 3).

## Who implements

Sonnet for the move of the reasons into a module of their own and for the commands' fixes, which are specified;
Opus for the worker, the run, the plan and the reasons, which need judgement; Opus reviews the whole at the end.
Every fix begins with a test that fails without it. Packages are cut by file, so that they can run side by side.

## Decided by the owner (2026-12-16)

- A postgres source takes a URL only (E6).
- A `numeric[]` stays `text[]`; the docs say so (E3).
- At the end: version 0.10.0, the changelog, the whole suite and the ODBC tests, a small shakedown, a pushed
  branch and a pull request. No merge.
- One rule for both kinds of table: a statement goes to the mirror or the change log only when it has rows (C6).
  A table without a key does so already; a table with a key follows. In a commit of its own, under "Changed".
- Merged in the morning if nothing speaks against it: the whole suite and the ODBC tests pass, CI passes on the
  pull request, the final review leaves no defect open, the shakedown finds nothing that blocks.
- Not in 0.10.0, as tickets: a `numeric[]` delivered as `numeric[]` with a way over for the mirrors that hold
  `text[]`; a multi-dimensional array that fails the run instead of arriving flattened under `ok`.

## Taken

Package 0, the move (Sonnet): the reasons into `reason.py` with one `plain`/`unseen` (F2), two unused imports.

Package 1, the worker (`work.py`, docs/operation.md; Opus):
- A1 a run process that answered is ended five seconds later.
- A3 a line the worker does not understand is skipped.
- A4 a cause before the claim that comes back is said again.
- A5 a process or thread that cannot start is a crash with its text.
- A2 the sentence of docs/operation.md about a stalled stderr; the deploy table for a program upgraded in place.
- F3 `work.run` goes.

Package 2, the commands (`definition.py`, `cli.py`, `apply.py`, `seal.py`, `target.py`; Sonnet):
- B1 a `max_age` or `log_keep` of more than 6 digits is refused.
- B2 the definition is read as UTF-8; a file that is not is a message.
- B3 a folder or file that cannot be read stops `apply`.
- B4 `list` says a connector's error by the one rule (`reason_line`).
- B5 `status` reads `kept` for the tables in scope, and only when it prints a table.
- B6 `unquoted` does not try again after a refused login or a timeout.
- B7 `key new` where it cannot write is a message. B8 a date in `connection`. B9 the refusal of `apply` in one line.
- C3 a key that names a column twice is refused.
- The type of a source is checked for format characters (F's defect).
- F3 the `needs` dict of `cli.command`.

Package 3, the run and the plan (`load.py`; Opus):
- C1 the history view is touched only where the table keeps a change log.
- C2 the probe for a row deleted meanwhile as a branch of its own.
- C4 a new change log copies no NOT NULL.
- C5 the delete limit under a primary key changed by hand counts the diff's deletes.
- C6 a statement only when it has rows, also with a key. C7 two dead SET LOCAL. C8 the mirror's size from the diff, no count(*).
- D1 `noted()` reads no D row. D2 `wider()` outside the exact numbers. D3 braces in a target name.
- D5 the dead search path of `alter()`.
- A6 the program's version is read before the counting lock.
- E1 a reason that cannot be made does not lose the run (`main`).
- B's lead: `usual_run` is never negative.
- Then the simplifications: F1, F4, F5, F6, F7, F9, F10, F11, F8 (comments).

Package 4, the connectors and the reasons (`reason.py`, `connectors/`, docs/connectors.md; Opus):
- E1 `details` only of the driver's error. E2 a reason's line is cut before VALUE. E7 a missing connection value.
- E8 one `?` pass at the end of `reason_line`. E9 `FATAL:`.
- E4 a numeric written with more than 76 digits. E5 one HTTP client per read. E6 a URL only.
- E3 the sentence about `numeric[]`, and one about an array whose lower bound is not 1, which fails the run
  with the driver's words (found on 2026-12-16 by loading arrays of twenty types).

## Left, with the reason

- A7 (a reason's text as a flag of the protocol): a change of the protocol between a worker and its runs for no
  failure seen.
- A8 (`long` by hand in `publish`): sixty lines of indentation for a wording at a rare moment.
- B10 (`check_address` and a password whose first part is digits): no secret shown, the driver's own message.
- D4 (one ALTER for all columns that go): more than 64 columns going in one run; it would change the wording of
  the stops every test pins.
- D6 (a retired column's grant on the history view follows the name): the intent is not clear from the source.
- D7 (cutting `check` in parts), F12 (the three ways of writing rows as a function): no part comes out with few
  inputs but the three small ones, and the order of the stops is the function.
- E10 (Excel serials below 61), E11 (a table name with a dot inside a part): rare, each a sentence of the docs
  at most.
- The lead of C: a CSV column named like a system column.
