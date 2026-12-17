# Review B: the commands and everything before a run (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Reproduced by the reviewer on Postgres 16 unless said; leads until the
coordinating session verifies them.

## Findings

1. **A `max_age` in days that is too large breaks the status view for every table** (defect).
   `definition.interval` has no upper bound; `max_age = "200000000d"` passes `apply`, and once the table is loaded
   `read_at + max_age` overflows: every query of `_rowvioli.status` fails with 22008, so `status`, `run` and every
   worker's claim stop for the whole target, with a withheld message. A huge `log_keep` would fail its table's
   prune (inferred). Way out: cap the digits as `--grace` does (6).
2. **Definition files are read in the platform's encoding** (defect). `definition.py:61`
   `tomllib.loads(path.read_text())`: under `LC_ALL=de_DE.ISO8859-1` (and Windows) `public.künde` was applied as
   `public.kÃ¼nde` and the old table disabled; a file that is not UTF-8 gives a traceback. Way out:
   `tomllib.load(path.open("rb"))`, `UnicodeDecodeError` as a message. The SQL files are ASCII.
3. **An unreadable subfolder is skipped silently, and `apply` disables its sources** (defect). `rglob` swallows a
   `PermissionError`: with `sources/team/` at mode 000, `apply --check` says valid and `apply` disables the
   source and empties its connection, exit 0. Tracebacks: an unreadable `*.toml`, a directory named `x.toml`, a
   dangling symlink (`.#erp.toml`). Way out: `os.walk(onerror=...)`, `OSError` as a message.
4. **`rowvioli list` prints a password that libpq quotes** (defect, secret). `cli.print_tables` uses
   `load.scrub`, a run uses `reason_line` with VALUE: for `postgresql://postgres@host/db?password=$PW` with
   `PW='ab%zzsecret'`, `list` prints `invalid percent-encoded token: "ab%zzsecret"`, a run stores `"***"`. Way
   out: `print_tables` through `reason_line`.
5. **`status` computes `kept` for every table** (performance). `cli.py:145` reads the whole freshness view before
   the rows are known: 100 tables with a run every 5 minutes for 30 days, 1.7 s for the view against 15 ms
   filtered to one table; `status --check` printing nothing took 1.7 s. Way out: `WHERE SCOPE`, and only when
   there are lines to print.
6. **`target.unquoted` retries on any connection error** (stability): a wrong password counts twice against a
   lockout, a connect timeout is waited out twice (6.2 s for `connect_timeout=3`). Way out: retry only when the
   error is about the option.
7. **`key new` in a directory it cannot write gives a traceback** (stability). `seal.new_key`.
8. **A TOML date or time inside `connection` gives a traceback in `apply`** (stability). `seal.seal`,
   `json.dumps` without `default=str`.
9. **`apply`'s refusal is the raw driver text over two lines** (cosmetic). `apply.py:51`.
10. **`check_address` lets through a password whose part before `/` or `?` is all digits** (partly a lead).

## Leads

- A clock stepped back between claim and publish makes `usual_run` negative (`load.py:938`).
- `cli.py:79-85` repeats what `target.connect` checks.

## Held up

Wrong kinds in nested places of the definition, time zones, typo detection against the shipped options, `fill`,
odd target URLs (IPv6, several hosts, `options=`), `at` across daylight saving, the views' arithmetic for a table
never loaded, the SQL files (ASCII, no comment line ending in `;`), the migrations, the advisory lock of `init`,
connections closed by the driver's finalizer.

## Not covered

Two `apply` at once, a `meta` table with no row, Windows (CRLF would break `transaction`'s split), Postgres other
than 16, most of the listed test files.
