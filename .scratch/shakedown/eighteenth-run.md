# The eighteenth run: before 0.11.0

Status: resolved

2026-12-25, the wheel of 0.11.0 before its release. Three Sonnet hosts, narrowed to what changed (reading what changed,
statements with literals, the upgrade), after a review of the whole diff by a fresh Opus agent. Every finding below was
reproduced by a test that failed first, but where it says otherwise.

| Who | What it found | Where it went |
|---|---|---|
| Review | A read of what changed failed at every try where a consumer's unique index met a value that moved from a deleted row to a new one | fixed: read whole |
| Review | A whole read under way undid the reset of an `apply` | fixed: it counts only where the definition is still its own |
| Review | A read of hours without a snapshot could hide changes made during it (`timestamp`) | fixed by the bound of host A |
| Review | A `changed_at` the source took away or retyped read as a withheld message; the guide lacked `read_changes`; four tests with an undefined name | fixed; CI looks for undefined names in `tests` too |
| A (random sequences on Postgres 14 and 18, odd zones) | **With a `timestamp`, one row some hours ahead, or a source moved to a zone further west, made every later run miss every change, status `ok`** | fixed: a moment counts as the newest only if it is older than the last read in every zone |
| A | An autovacuum of more than ten seconds holds off a change of columns, not new | fixed: the run waits between its tries with a lock that only a vacuum is in the way of |
| B (upgrade from 0.10.1, least rights, hostile names and settings) | `changed_at` applied by 0.10.1 is stored as an option, and the run after the upgrade named no way out | fixed: it says to apply again |
| B | docs/commands.md still said version 8 | fixed |
| B | On a LATIN1 target a source name with an emoji gives a withheld message, not new | left |
| C (a beginner; MariaDB, SQLite and Postgres through ODBC) | Nothing told her that only the whole read shows deletions, and her own test was one | fixed: the README says it, the line of a run says what it read |
| C | Through `odbc` a name that needs quotes failed with a message that named neither it nor `changed_at` | fixed |
| C | `apply` took `changed_at` for `file` and `rest`, which every run refused | fixed |
| C | `changed_at` written below `[erp.connection]` is taken for a value of the connection | left: the connection's fields are the connector's |

The random sequences ran once more against the final state, after the bound had changed: two rounds of 25 steps with new
seeds, 169 reads of what changed and 31 whole ones, no row and no `read_from` other than the rule says.

What held up: six rounds of 45 to 60 random inserts, updates, deletes and changes of columns with no mirror or replayed change
log that differed; a worker killed while it read; requests and `apply` during a read; history, grants and options of the
views across the upgrade; names with quotes, `$1`, `$$`, comments and emoji under `standard_conforming_strings = off`, in
a LATIN1 database and behind a pooler; no password and no row's value in the server log with `log_statement = 'all'`;
MariaDB's `datetime`, `timestamp` and `date` and SQLite's with no change missed.

Not covered: SQL Server and Informix, a transaction open for more than an hour, clocks that differ between hosts.
