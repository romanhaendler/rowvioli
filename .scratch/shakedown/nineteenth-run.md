# The nineteenth run: before 0.12.0

Status: resolved

2026-12-27, the wheel of 0.12.0 before its release. Two Sonnet hosts, narrowed to what changed (writing a connector, `rest`,
the upgrade from 0.11.1), and a review of the whole diff by a fresh Opus agent. What is fixed has a test, but where it is a
sentence in the documents.

| Who | What it found | Where it went |
|---|---|---|
| Review | A key that does not identify a row read as a source that does not page, where two pages had the same keys and other values; 0.11.1 named the key | fixed: the message names the key too |
| Review | `rest` refused `0001-01-01T00:00:00+01:00`, a common date for none, which 0.11.1 loaded | fixed: Arrow converts the zone |
| P4 (a coding agent; SQLite and a paged API) | `batch` took milliseconds for the seconds of a `timestamp("s")`, and the year 55840 was published | fixed: refused outside the years 1 to 9999 |
| P4 | The skill did not say that a time without a zone counts as UTC | fixed: it says so, and how to give it its zone |
| P4 | `rowvioli read` into `head` ended with two tracebacks and exit code 120 | fixed: it ends without a word |
| P4 | Rows that are tuples or `sqlite3.Row` were told to use `left_out` | fixed: `row 1 of the batch is a tuple, not a dict` |
| H2 (hostile `rest`, upgrade) | A renamed key column on a source with pages of one size read as a source that does not page | fixed: the message names the column that is missing |
| H2 | Of several columns in no object only the first was named | fixed: all of them |
| Review | `rowvioli read` has no `max_seconds`, and the skill promised checks a table without a key does not have | fixed in the skill and in docs/commands.md |
| H2 | A column an API leaves out while it is empty in every object fails the table, and the way out is to take the column away | left: the price decision 65 names; the changelog says it |

What held up: 22 `rest` tables where `read` and `run` said the same; no token, password or query string in any output; the
mirror unchanged after each failure; the upgrade without `init`, with change logs and history going on, and workers of both
versions side by side; both connectors written from the skill alone; `read` with 10⁶ rows in 0.7 s.

Not covered: `odbc` and `file` through `rowvioli read`, `changed_at` across the upgrade, Windows.
