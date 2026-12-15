# 01: The two facts, the due rule, `late` and `warning`, the freshness view, schema version 6

Status: ready-for-agent
Model: Opus

Spec: `../spec.md`. Stories 1 to 19, 21 to 23, 25, 26, 29 to 32a.

## What to build

Everything of the spec that is SQL or the publishing statement, end to end:

- `read_at` and `usual_run` on `_rowvioli.tables`, written by the statement that sets `loaded_at` at publishing.
- The step 5 to 6 (`MIGRATIONS`, `SCHEMA_VERSION`): the columns, their fill from `_rowvioli.runs`, the status view
  and the freshness view replaced in place.
- The status view: `age` from `read_at`, `late`, the due rule after a success, `warning`, `read_at`, `usual_run`.
- The freshness view: late from `started_at + max_age` of a publish until the next `finished_at`; `worst_age` from
  the read.
- `apply` resets the two facts where it resets `loaded_at`.

Not here: `src/rowvioli/cli.py` (ticket 02) and every page, the glossary and the changelog (ticket 03). Where a
test of a page or of the status command fails only because of the new rule, say so in the report and leave it to
its ticket, unless the fix is the number 5 becoming 6.

## Acceptance

- The tests named under seams 1, 2 and 4 of the spec's "Testing Decisions", plus the freshness view reading 100 for
  a table that keeps its promise.
- The whole suite is green, except tests that tickets 02 and 03 own, each named in the report.
