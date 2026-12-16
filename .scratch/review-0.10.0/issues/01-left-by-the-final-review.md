# What the final review of 0.10.0 left

Status: needs-triage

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
