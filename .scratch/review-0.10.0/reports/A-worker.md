# Review A: the worker and its processes (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Reproduced by the reviewer on Postgres 16 with Python 3.13 unless said; leads
until the coordinating session verifies them. A misbehaving library was simulated with a `sitecustomize.py` the
run processes inherit.

## Findings

1. **A run process that answered but does not exit holds its slot for good, and `run` hangs** (defect).
   `work.listen` 300 sets the deadline to infinity at the answer; the process counts in `runs` until its output
   ends. A connector's library that leaves a non-daemon thread, or a C library whose exit handler blocks, keeps
   it alive: `work --slots N` loses a slot per such run, `run` never ends. The table lock is free (the connection
   is closed before the answer). Way out: five seconds after the answer, then killed.
2. **A stderr whose reader stalls freezes the whole worker**, where docs/operation.md 78 says the line is lost.
   `work.out` writes blocking in the main thread: no signal handling, no `max_seconds`, no new run until the pipe
   is read. At least the sentence in the docs is wrong.
3. **A line the worker does not understand ends `work` with a traceback and orphans its runs** (stability).
   `listen` 286 `json.loads(line)`: anything a library prints on fd 1 before `main` redirects it; a new message
   kind of a program upgraded in place under a running worker (the run processes run the new code at once,
   against operation.md 165). Way out: skip such a line; a run whose answer is lost goes to `ended`, where
   `record()` reads its row.
4. **A cause before the claim that comes back is never said again in the worker's life** (defect). `said_crash`
   is never reset: the second episode of a read-only target gave no line at all while run processes failed
   every two seconds. Way out: reset it once a run process claims.
5. **A failed process or thread start ends `work` with a traceback** (stability). `Popen` and the thread starts
   at 220, 230, 69: EAGAIN under a pids limit, EMFILE, ENOMEM. Way out: as a crash with its text.
6. `importlib.metadata.version` is looked up under the counting lock (`claim` 67): 4 ms of an 18 ms claim.
7. A reason's text doubles as a flag of the protocol: `"connection to the target lost"` at `load.py` 1822 and
   `work.py` 294; `main` gives it for every exception of `fail()`.
8. `publish` says `long` by hand (872, 931) where `load` uses the context manager: a failure between the two
   never says its end.

Leads: every `adbc.Error` in `work` reads as "the target is unreachable" and reconnects every two seconds;
zombies where `work` is PID 1 and a connector of one's own starts processes; a grandchild that inherits a run's
stdout holds the slot.

## Held up

`ask` piles up neither threads nor connections; the order of a run's lines and the races at its end; a claim is
answered or goes to `ended`, never both; `record()` is safe to repeat and waits for a publish still committing;
`aside` joins its thread on every path; signals and exit codes; `orphaned`; no file descriptor leaks per run;
CLAIMABLE_AND_BUSY takes 15 ms at 5,000 tables.

## Not covered

Windows, Python other than 3.13, Postgres other than 16, a silent target (the `Silent` paths from the source
only).
