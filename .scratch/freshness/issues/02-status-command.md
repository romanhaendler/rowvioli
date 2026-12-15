# 02: `rowvioli status` shows `late` and the warning, `--check` breaks on a late table

Status: ready-for-agent
Model: Sonnet
Blocked by: 01

Spec: `../spec.md`. Stories 20, 24, 27, 28, 32b.

## What to build

In the status command only; it computes nothing the view does not:

- the column `late` after `age`, in the form of the other durations, empty when null;
- the last column: the reason of a failure, else the progress of a loading table, else the view's `warning`;
- `--check` prints a table that is `failed`, late, or due for longer than the grace time without loading; the
  grace time applies to the third only. Its docstring and `--help` say so.

Not here: pages, glossary, changelog (ticket 03).

## Acceptance

- Seam 3 of the spec's "Testing Decisions", in `tests/test_status_command.py`.
- `status` without `--check` exits 0 whatever it shows.
