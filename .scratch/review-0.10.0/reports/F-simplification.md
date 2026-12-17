# Review F: simplification (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Leads until the coordinating session verifies them. vulture finds nothing dead;
ruff finds two unused imports.

## Defect met on the way

- **A stored reason can keep a raw format character (U+202E).** `load.reason_line` cleans only a plain `Exception`
  raised inside the package (`type(e) is Exception`). `contract.connector` raises `SystemExit` for a connector
  that is not installed, and in a run that becomes the reason. `definition.clean(where, "type", ...)` runs without
  `invisible=True`, so a type such as `my\u202econnector` passes `apply`. Reproduced at function level. Way out:
  `clean` the type with `invisible=True`, or treat `SystemExit` as the program's own in `reason_line`.

## Proposals, by gain against risk

1. `check()`: after the stop at line 199 a change log implies key, `log` and mirror, so every later
   `t["key"] and t["log"] and log_columns` is `log_columns` (lines 211, 222, 237, 255, 264). One comment, five
   shorter conditions.
2. Move the reason part of `load.py` (1501 to 1738) into `reason.py`, with one `plain`/`unseen` (`work.plain` and
   `load.unseen` cover the same characters). `work`, `cli` and `apply` then no longer import `load` or `work` for
   it. No import cycle; no test has to change (`test_reason.py` and `test_settings_load.py` import `reason_line`
   and `lost` from `rowvioli.load`, cleaner from `rowvioli.reason`). `connection_values(value, type)` can look up
   `READABLE` itself.
3. Dead code: `import re` in `work.py`, `import adbc_driver_postgresql.dbapi` in `connectors/postgres.py`;
   `work.run` only forwards; the `needs` dict in `cli.command` maps four commands to one variable; defaults no
   caller relies on (`write_log(closed=None)`, `withheld(name=None)`, `print_status(grace=None)`); two nested
   `if`s in `carry_out` 1102.
4. `check()`: lines 265 and 296 read the same rows of `_rowvioli.columns`; one query. Line 304's set is
   `set(was)`.
5. `t["blocked"]` is reset in `load()` but filled only in `carry_out` and `alter`: reset it in `carry_out`.
6. `carry_out` hands the history view's grants, kept statements and options to `write_log` through `t`; both are
   called from `publish` only, so a return value is plainer.
7. `record_columns`: `sql()` instead of a raw cursor; the ten field names are written three times.
8. Comments that misfit: the module docstring of `load.py` lacks the fourth argument `since`; `write_log` calls
   the result of `add_columns` `widened`; `stream`/`odd` take the type's name as `connector`. Lines far past 120:
   `load.py` 160, 757, 919, 1506, 1785; `work.py` 131, 260, 316; `file.py` 9; `odbc.py` 1; `postgres.py` 1, 101.
9. Constants away from their first use in `load.py`: `JSONB`, `INTEGERS`, `KEYS_NOTE`, `RETIRED_NOTE`, `CHANNEL`;
   `odbc.DATE`.
10. `load()`: `t["long"]` as `if`/`elif` instead of a chained conditional expression.
11. `diff` and `publish` build the same column lists two and three times.
12. `publish`: the three ways rows are written as a function of their own (lowest gain for its risk).

## Looked at and not recommended

Helpers for `renamed_to`, `getattr(e, "sqlstate", None)`, `to_regclass(...) IS NOT NULL`, the counts dict,
`", ".join(quote(c) ...)`; a key for `<name>__log`; a module for the terminal output (tests patch `work.colour`
and `work.WIDTH`); any further cut of `load.py` (the plan and the run share `family`, `wider`, `stretches`,
`comments`, `long`, `say`: two files that import each other); splitting `check()` into stops and plan (they are
interleaved on purpose, the order of the messages matters); reading the comments once in `check()`; merging the
local and s3 loops of `file.read`; merging `whole` and `without_nul`.

Lead, not settled: `carry_out` maps the view's grants through `renamed_to` but its comments and defaults through
`plan["moved"]`, which also covers retired columns.
