# 04: `rowvioli run` tries each table once and ends

Status: ready-for-agent
Model: Opus
Blocked by: 01

Found while building ticket 01. Spec: `../spec.md`.

## Problem

`run` loads until nothing in scope is due or loading. Under the new due rule a table whose lead (twice the usual
run plus ten seconds) reaches its `max_age` is due again the moment it publishes, so `run` never returns: any
`max_age` under ten seconds, and any table whose runs take about a third of its `max_age` or more. Before, that
took runs as long as the `max_age` itself. `run` under cron or CI would hang.

## What to build

`run` loads what is due once (decision 20 says so): within one `run`, a table that this `run` or anybody else
has tried since the `run` began is not taken again and does not keep the `run` waiting (the `run` waits for its own
runs; a table that was already loading when the `run` began keeps it waiting until that run ends). `work` is
unchanged. A request (`requested_at`) that comes after the `run` began is the worker's or the next `run`'s.

## Acceptance

- A `run` on a table that is always due (its lead at least its `max_age`) loads it once and exits 0.
- `tests/test_work.py::test_two_workers_and_a_run_on_a_table_whose_shape_changes_publish_each_change_once` holds
  again with the `max_age` it had before ticket 01, or the reason it cannot is in the report.
- What `run` did before for tables due once is unchanged; the suite is green.
- `docs/commands.md` or wherever `run` is described says "each table at most once", and the changelog entry of
  0.8.0 has a line for it if a working set-up can notice.
