# What the final review of 0.10.0 left

Status: needs-triage (what 0.10.1 took is marked; the rest is open)

- A reason's cut at 1,000 characters hides a value whose closing quote it took by counting quotes: a value with
  quotes of its own inside the part kept can break the count (`reason.reason_line`).
- A line of a run process with a library's text glued before it is read from its first brace: text that holds a
  brace itself still loses the line, and with a claim lost the run goes unsupervised (`work.listen`).
- A line with a key the worker knows and without a field it reads (a later format) raises `KeyError` in `listen`.
- `key new` that wrote `worker.key` and fails at `worker.pub` leaves the key behind; the next call says it exists.
- The statement rule of a publish has three exceptions, named in docs/target.md: a run in which a column went
  sends the mirror an UPDATE and an INSERT of no rows, `log_keep` sends its daily DELETE, a mirror replaced as a
  whole gets its DELETE.
- The `closed` pass reads the change log twice in the run that closes a column (a probe, then the INSERT).
- A blocked cast in place scans mirror and change log in every run until the object in the way is gone.
- Not tested: a start of the pump thread that fails, a real process limit, Windows; Postgres other than 16
  outside CI.

From the shakedown of 2026-12-17 (hosts H2, U1, H4, persona P20):

- A stop for a column of another family names one column per run: a table without a change log with two ranges of
  dates needed three runs. Name every such column with its `DROP COLUMN` in the one reason.
- A single `regproc`, `regclass`, `xid`, `cid` or `tid` arrives as the driver reads it (a number, or text);
  docs/connectors.md names only `regproc[]`.
- A run of 0.9.3 between its check of the schema version and its claim, the next step, can still claim a table
  after `init` brought the target to 7 and a whole run of 0.10.0 went through: it would turn a column back once.
- A trigger function of a consumer that names a table without its schema fails the run with a withheld reason;
  the reason does not say that the session's search_path is pg_catalog.
- Under a limit that fails only some starts, `a run process could not start` is said after nearly every claim, since
  each claim lets it be said again (37 lines in 70 s under a limit of open files with 31 tables and 6 slots).
- `run` under that limit ends with exit 1 and its cause; the tables it never tried are in neither its lines nor its JSON.
- A worker that cannot start a run process claims nothing, so the status view says `no worker is free to take it`.
- `apply` takes a postgres `url` written as keywords and values; the connector refuses it at the first run and at `list`.
- A definition file that is not UTF-8 gives Python's sentence, not "save it as UTF-8".

Taken in 0.10.1: the line behind a library's brace and the missing field in `listen`, `key new`, the stop that
names every column, the single `regproc` and its like in the docs, the failed start said once per spell, the
tables `run` never tried, `apply` and a url of keywords and values, the file that is not UTF-8, the hint on
search_path. Open: the quote count of a reason's cut, the `closed` pass that reads the change log twice, the scan
of a blocked cast in every run, the run of 0.9.3 between its check and its claim (no way from a later version),
the wording of `no worker is free to take it` (it lives in the status view: a change of the target's schema), a
single `regproc` above 2^31, and what is not tested.
