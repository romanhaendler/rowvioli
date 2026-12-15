# Shakedown 2026-12-15, before 0.8.0: freshness

Status: resolved (every finding is in 0.8.0, declined below with its reason, or left to the owner at the end)

Two waves of Sonnet agents against the wheel `0.8.0` built from `freshness-0.8.0`, each narrowed to what 0.8.0 changes
(`.scratch/freshness/spec.md`): the age counts from the read, a table is due early by twice its usual run time plus
ten seconds, `late` and the warnings, `status --check` on a late table, schema version 6, and a `run` that tries each
table once. First wave: U1 upgrade from the released 0.7.0, H4 operation, P3 the promise measured. Second wave, on the
wheel with the first wave's fixes: H4 again (h4b) for what the first had not reached. Beside them two Opus reviews of
the branch. Not run: H1, H2, P1, P4, P16, P18, P20, P22 and the reviewers P23, P24, P27, which the change does not
touch. Not covered by those that ran: a clock set forward or back on purpose (the Docker VM stalled twice in the first
wave, which gave a jump by accident), a fleet over days, several workers on several hosts, Postgres other than 16 by a
host (the suite runs 14, 16 and 17), a standalone test of the order with few slots, Windows. ✓ = confirmed in the source
or reproduced by the coordinating session or a review.

| From | Finding | Where it went |
|---|---|---|
| U1, review ✓ | `rowvioli status` and `status --check` of 0.8.0 against a target of version 5 (before `init`) failed with a bare SQLSTATE 42703 and exit 1, where the pages say `status` answers on an older version | fixed: where the status view has no `late` and no `warning` the command shows both empty; test with a version 5 target |
| P3, H4, review ✓ | `kept` went negative when a run took longer than `max_age` (-70.7 % measured, -40 in SQL): the freshness view counted a publish late from before the publish itself | fixed: late from no earlier than the publish; test with runs longer than `max_age` |
| review ✓ | The claim got about 20 times slower with 5,000 tables: the warning's durations were formatted for every row, also where nobody reads `warning` | fixed: the warning is one scalar subquery that Postgres drops when it is not selected; numbers in the commit's report (claim with 4,443 tables due: 80 ms to 18 ms) |
| P3, review ✓ | "Runs of at most half the `max_age`" was wrong at the boundary: runs of 30.3 s under a `max_age` of 60 s gave a real worst age of 60.3 s, late in every cycle, and no warning | fixed: the warning comes when twice the usual run time plus ten seconds exceed `max_age`, the lead of the due rule, and names that sum; every page reworded |
| P3, H4 ✓ | With a source's `parallel` reached, a late table said `no worker is free to take it` while the worker had free slots | fixed: `due for …, waiting for a free slot of its source: parallel = N`; `docs/operation.md` names the way out |
| h4b | The same sentence showed while a worker ran with every slot busy, and read as "no worker is running" | reworded: `no worker is free to take it` |
| review ✓ | `usual_run` ended at the start of the publishing transaction and left out the publish itself | fixed: measured to the moment of the statement; test with a consumer's lock held during the publish |
| review ✓ | A load time with a `max_age` equal to the gap between load times is read twice: early for the `max_age` and at the load time | accepted and documented: decision 60 (price), decision 36 marked, `docs/definition.md`, `docs/loading.md`, `CHANGELOG.md`; a test pins it |
| ticket 01, review ✓ | `rowvioli run` did not end on a table that is due again the moment it publishes, and after the first fix still not beside a `work` that keeps such tables loading | fixed (ticket 04): a `run` tries each table at most once and does not wait for one somebody claimed after it began; a request during a `run` is the next `run`'s or a worker's |
| U1 | The `status` of 0.7.0 against version 6 works and shows no `late`; its check does not break on a late table | `CHANGELOG.md` and `docs/operation.md`: every machine that runs `status --check` is updated too |
| U1 | A run of 0.7.0 claimed before `init` and published after it keeps the read moment of the run before | documented in `docs/operation.md` (the step 5 to 6); corrected by the table's next run |
| H4 | One run stretched by a stalled VM (1,228 s for a 40 s view) kept the slow-run warning up for about five runs | declined: the price of the weighting, as decision 60 says; a run cannot exceed `max_seconds` |
| h4b | Tables that cannot keep their `max_age` are due again at once and stay ahead of tables that could; with one slot those waited and were late | `docs/loading.md`, `docs/operation.md`, `docs/open-points.md`; whether the order should rank by the mirror's age against its `max_age` is the owner's (below) |
| P3 | No history of `kept` per day, no suggested `max_age` in the warning | wishes, unlisted; not built |
| h4b | A `run` takes 3 to 4 s longer than its tables; a view with `pg_sleep` is read about three times in a first run | not of this change; leads for triage |
| H4 | A password of one letter is masked wherever that letter stands in a reason (`does not e***ist`) | not of this change; a lead for triage |

## What held up

- U1: `init` as the wrong role changes nothing and names the owner; a 0.7.0 worker left running writes one line and
  idles, its run in flight publishes; the step fills `read_at` and `usual_run` from the last successful run for every
  published table, a renamed, a failed and a never loaded table have neither; `due_at` computed by hand matches; every
  grant of worker, consumer, requester and a status-only role works after the step; mirrors, change logs, history and
  `_rowvioli.runs` are byte for byte what they were (md5 of every table).
- P3: the age `status` shows and the age a consumer measures agree within a second in every sample; runs of a third
  of `max_age` give a real worst age of 40.3 s under 60 s and `kept` 100.0; `worst_age` of the freshness view is the real
  worst age; the pages, the glossary, decision 60 and the changelog do not contradict each other, and nothing of the old
  rule is left.
- H4 and h4b: a fast table is never late in a normal cycle and `--check` does not flap; `late` stands beside `failed`
  and beside `loading`; `run` on always-due tables loads each once and exits 0, also with a source or a table named and
  beside a `work`; after SIGTERM the runs finish and the facts match `_rowvioli.runs`, after SIGKILL the runs end as
  `worker lost` and the age keeps counting from the last read; a restarted target is survived; a lengthened `max_age`
  clears `late` at once, a shortened one makes the table late without a run; `--check` prints exactly the rows that
  break it, with and without `--grace`; `kept` stayed within 0 and 100.

## Left to the owner

- The claim order under the new rule: a table that cannot keep its `max_age` is always the most overdue. Ranking by the
  age of the mirror against its `max_age` would let such tables take turns with the others; it changes decisions 20 and
  55 and what a failing table's turn is, so it was not changed here.
