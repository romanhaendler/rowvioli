# Shakedown 2026-12-02, before 0.6.0: the whole wheel, weight on what 0.6.0 adds

Status: resolved (every finding is in 0.6.0 or declined below with its reason)

Two waves of Sonnet agents against the wheel `0.6.0` built from `after-0.5.2`: H1 install and target, H4 operation, U1
upgrade from the released 0.5.2 (and 0.4.1), H2 hostile source data, P18 security, P20 consumer; then P1 beginner, P4
vibe coder, P3 staff engineer, P22 ELT specialist, P24 test-quality auditor, P27 deleter. Not run: P16, P23, Postgres 14
by a host (the suite ran against it), real S3 (MinIO only), `odbc` and `rest` against real systems, Windows, a pooler
in front of a listener, a run longer than 45 minutes. ✓ = confirmed in the source or reproduced by the coordinating
session. A second review on Opus read the fixes; what it found is at the end.

| From | Finding | Where it went |
|---|---|---|
| P20 ✓ | `status` showed `kept` as `100.0 %` for a table at 99.97 % | fixed: cut to one decimal, never rounded up |
| P20, P4, P22 | "no table reads 100 %" is not true within the first `max_age` after a first publish | `CHANGELOG.md`, `docs/target.md` reworded |
| P20 | Nothing says a listener needs a direct or session-mode connection, or that a notification nobody hears is gone | `docs/target.md` "The publication", with how to catch up from `runs` |
| P20 | A table that leaves the definition and comes back counts the gap as late | `docs/operation.md` |
| P18 ✓ | A typo in a key of an `s3://` connection, or half a key pair, read with the machine's credentials | fixed: refused in the run and in `list`; an empty pair too (second review) |
| P18, H1 ✓ | `status --check nosuch` printed nothing and exited 0 | fixed: exit 1, `names no enabled table` |
| P18, H1 ✓ | `--grace 0s` refused as "not a whole number"; a huge grace ended in SQLSTATE 22015 | fixed: 0 accepted, more than 6 digits refused at the argument |
| H1 | `--grace` without `--check` ignored; the help did not give its form | fixed: refused with exit 2; the help says `5m` |
| P18 | A token in the path of an `endpoint` shows in reasons | `docs/connectors.md`: an `endpoint` carries no credential |
| P18 ✓ | `..\x` passed the `..` check on `s3://` | fixed: a backslash is refused |
| P18 | `region = 5`, `path = 5` pass `apply` | declined: `apply` checks the kind of no connection value (decision 47) |
| H1 ✓ | The README of the 0.6.0 wheel said "Version 0.5.2" | fixed |
| U1 | "where the definition is the same now" means the whole definition | `docs/loading.md` |
| U1, H1 | An empty `kept` has three causes nobody can tell apart | `docs/operation.md`, `docs/commands.md`; the cell stays empty (story 46) |
| U1 | `init` by a role without USAGE on `_rowvioli` said only `permission denied` | fixed: names the owner |
| U1, P3 | A worker of 0.5.2 left running against version 5 writes one line, stays up and loads nothing | `docs/operation.md`: it is stopped by hand |
| H2 | `[ab]1.csv` on `s3://` failed with a reason that was only the address | fixed: `no such file in`, for every name of a pattern |
| H2 | An `endpoint` without a scheme was tried over https | fixed: refused |
| H2 | No key and no credentials on the machine: `Secret Validation Failure ... ~/.aws/config` | fixed: says the connection has no `key_id` and `secret` and the machine offers none |
| H2 ✓ | Stored reasons kept raw U+202E and U+200B | fixed: `?` as for a control character; the mirror's column keeps the source's name |
| P1 | `apply` of a wrong directory disabled everything else and said only `applied` | fixed: one line says what it disabled |
| P1 | `key new` after a lost key named no way out; `apply` without `worker.pub` did not name `--key`; a duration of 0 heard "not a whole number" | fixed, all three messages |
| P1 | The cron line for `status --check` had no `ROWVIOLI_TARGET_URL` | `docs/operation.md`, `docs/commands.md` |
| P22 ✓ | `gs://`, `az://`, `https://` as `path` passed and were read as a local directory | fixed: a scheme other than `s3://` at the start of `path` is refused |
| P22 | `--grace` does not cover a failed table; `_rowvioli.runs` grows and nothing says how to cut it | `docs/operation.md`, `docs/commands.md` |
| P4 ✓ | The README did not lead to `s3://`, `log_keep`, the freshness view or the notification; the connector guide said "until rowvioli is on PyPI" | fixed |
| P4 | `log_keep` on a source is refused when one of its tables keeps no change log; a pattern's files share one key | `docs/definition.md`, `docs/connectors.md`; whether a source's `log_keep` should skip such tables is the owner's |
| H4 ✓ | `work` on SIGTERM while the target is silent said nothing for 60 s and ended minutes late | fixed: `stopping` at once, no further question once no run is left; `docs/open-points.md` names what remains |
| H4 | The hint on the stored connection after a cut network; `run` after a target restart says `connection to the target lost` while the row says `worker lost`; two `apply` at once both say `applied` | declined: the first two are in `docs/open-points.md`, the third always leaves one whole definition |
| P27 | Nothing of the groups that were left out ships; `work.run()` forwards only; the switch `invisible` of `clean` | the `if grants` branch removed; the other two were wrong (older than this release; names from a source need the switch) |
| P1 | `worker.pub` copied over `worker.key` passes the check at the start | declined: both are 32 bytes; the run fails per table with a clear reason |
| P24 | 74 hand-made mutants in what 0.6.0 added: 8 survived (the `worker lost` branch of the worker's question for lost runs, the guard of a later claim in `record()`, `enabled` in the freshness view, `?` against `*` on `s3://`, a format character allowed in a source table's name, `log = false` on a source, a pattern of `?` alone, the guard of `fail()`) | a test for each that can be made deterministic |
| P24 | Tests older than this release call the program in-process for the form of a worker's lines (`tests/test_work.py`), `definition.read`, `target.connect` | left: not of this release; the rule's exception is read widely there |
| Review 2 | A local directory with `://` inside its path was refused; a reason not yet recorded was lost when `work` stops; one test patched the program | fixed; the test now goes through the seam (`tests/test_crashes.py`) |

Wishes, all unlisted and none built: append-only for files that expire in a bucket, a push alert or a metrics endpoint,
the source name in the notification, freshness over another window than 30 days, the file's name as a column (P22, P4).
`apply --diff` came up again (P1).

What held up: both Pythons (3.11, 3.14) and the extras; Postgres 15, 16 and 18; a pooler in session mode, and the
refusal in transaction mode; the upgrade 4 to 5 and 3 to 5 with mirror, change log and history identical before and
after; `log_keep` over changes of key and column, 7 random series and a log of 500,000 rows, the history within
`log_keep` unchanged and the newest row per key equal to the mirror, a pruning of 100,000 rows under a second with a
reader never waiting above 35 ms; `kept` against an independent model in ten cases and against a stopwatch over 45
minutes (within 0.4 points), 144,000 runs of one table read in 40 ms; one notification per publish with the counts of
`runs`, none for a failed run, never before the rows are visible; 15,294 reads during 30 runs without a half state;
no secret in output, reasons, a dump of the target or `~/.duckdb`; a table on `s3://` never leaves its `path`;
format characters refused with their escape; about 685 runs under random kills with every worker line equal to
`_rowvioli.runs`; Ctrl+C and SIGTERM within 0.2 s while the target is paused; a full disk leaves nothing half.
