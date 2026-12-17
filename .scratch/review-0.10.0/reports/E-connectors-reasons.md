# Review E: the connectors and the reason of a failed run (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Reproduced by the reviewer on Postgres 16 unless said; leads until the
coordinating session verifies them. `odbc.py` and the s3 branch of `file.py` were read only.

## Findings

1. **`reason_line` can raise, and the run is recorded as `worker lost`** (stability). `withheld` takes any
   attribute `details` for ADBC's list of byte pairs and calls `str(e)` unguarded: grpc's `RpcError.details` is a
   method, google.api_core's a list of objects, a `__str__` may raise. In `main` the exception escapes, `fail()`
   never runs, the worker reads `worker lost`. Only a connector of one's own triggers it. Way out: `details`
   only from the driver's error, and a fallback reason in `main`.
2. **VALUE takes quadratic time and a reason has no length limit** (stability). A one-line message of 146 kB
   (an API's error body in compact JSON) took `reason_line` 4.3 s, 3.0 s of it VALUE; the whole body is then
   stored. Way out: scrub the first line, cut it to about 1,000 characters, then VALUE.
3. **A `numeric[]` arrives as `text[]`, with NaN written `nan`**, where docs/connectors.md 136 says arrays of
   numbers keep their type. Delivering `list<decimal>` would move existing mirrors to another family: a decision.
   The smallest: a sentence in the docs, as for `money[]`.
4. **A `numeric(p > 76, s)`, or a numeric written with more than 76 digits, fails although the value fits**, with
   a reason that is wrong for it. Postgres writes every value of `numeric(100,50)` with 50 decimals. Way out:
   for the fallback `decimal256(76,38)` strip the trailing zeros of the fraction before the cast; the target has
   the same value (`trim_scale`).
5. **`rest` opens a new client and connection for every page** (performance): 201 pages, 1.14 s through
   `httpx.get`, 0.17 s through one `httpx.Client`, locally without TLS. Cookies then live within one read.
6. **A postgres source written as a keyword/value string can leak part of its password** (secret).
   `url = "host=... password=$PW"` passes apply and connects; a password with a space misparses and libpq quotes
   the fragment. Way out: the connector refuses a `url` that is no URL; the keyword/value branch of
   `target.unquoted` goes.
7. **A missing connection value gives a run the reason `'url'`** (small). `list` already says "the connection of
   source X has no url".
8. **Control characters of a driver's message stay in the stored reason** (lead, from the source): only the
   withheld and the program's own messages get the `?`.
9. WRAPPER keeps `FATAL:  ` of a source terminated mid-read (cosmetic).
10. Excel date serials below 61 arrive one day early (Excel's 1900-02-29). From the source.
11. A postgres table name with a dot inside a part cannot be read, and `list` offers it.

## Held up

postgres: domains, negative scale, the typmod arithmetic, infinity in arrays, the digit check. file: path checks
(links, `..`, patterns), glob escaping, options as bound parameters, TYPE, conversion errors without values.
rest: the token reaches the connection's host only; types; `fromisoformat` alike on 3.12 to 3.14 but for
`T24:00:00`. The reason against real driver messages: constraint, COPY, division by zero, cancel, timeout, a
trigger's RAISE, a bad password, a lost target; FRAME, CONSTRAINT, ODBC_STATE, ODBC_PASSWORD and `scrub` linear
on adversarial input.

## Not covered

`odbc.py` and s3 at run time, Excel files, Python 3.11, Postgres other than 16.
