# Freshness: `max_age` is kept, and a table that cannot keep it says so

Status: resolved

Written 2026-12-15 from the owner's question of that day ("we start the job after 5 minutes although it takes 3, so
we are 8 minutes old") and his three choices: the age counts from the start of the read, a run begins early by the
usual run time weighted towards the latest runs, and the project gets a warning system for runs that take too long.

This spec answers the question `.scratch/after-0.5.2/spec.md` left to the owner ("whether a table should become due
earlier by the length of its usual run"). That spec is built (0.6.0): the freshness view, the column `kept` and
`status --check` exist, and this spec changes them; see "What this changes in what 0.6.0 built". The release is
0.8.0, on top of 0.7.0. Tickets: `issues/01` to `03`.

## Problem Statement

The glossary says `max_age` is "how old a mirror may get". The program does something else, and nothing shows it.

**The mirror is older than the status says.** `loaded_at` is the moment of publishing, the end of the run. The rows
are as the source had them when the read began. With `max_age = "5m"` and a run of 3 minutes:

| Time | Event |
|---|---|
| 0:00 | run 1 reads the source |
| 3:00 | run 1 publishes; the age shown starts at 0 |
| 8:00 | the table is due, run 2 begins |
| 11:00 | run 2 publishes |

Just before 11:00 a consumer reads rows that are 11 minutes old. `status` shows an age of 8 minutes. The promise was
5.

**Nothing says that a run takes too long.** The only bound is `max_seconds`, an hour by default, which ends a
hanging run and has nothing to do with `max_age`: a five-minute table may run 59 minutes unnoticed. The duration is
in the worker's line and in `_rowvioli.runs`, compared with nothing.

**`status` hides how late a table is.** An overdue table shows `due now`, whether by two seconds or two hours, with
the status `ok`. `loading` covers a run of any length.

**"Older than `max_age`" is no alarm.** Every table is older than its maximum age in every cycle, from the moment it
is due until its run has published. A query for it fires always, the freshness view says so itself ("the measure is
strict … a table of `5m` whose run takes 30 s reads about 91 %"), and `status --check` therefore cannot ask for it:
it asks whether a table is `failed` or due for longer than a grace time.

**Three causes look alike.** Runs longer than the maximum age allows, no worker free, and a run that fails. Only the
third has a reason.

## Solution

One sentence carries it: **`age > max_age` means the promise is broken, and nothing else.** Three steps make it
true.

**1. The age counts from the read.** The age of a mirror is the time since the run that published it began. The
target keeps that moment beside `loaded_at`, which stays the moment of publishing.

**2. A run begins early enough to publish in time.** The target keeps each table's usual run time: the average of
its successful runs in which each older run counts half as much as the one after it. A table is due when a run twice
as long as usual, plus ten seconds for a worker to take it, would still publish before the mirror reaches its
maximum age. With `max_age = "5m"` and runs of 30 seconds:

| Time | Event |
|---|---|
| 0:00 | run 1 reads the source |
| 0:30 | run 1 publishes |
| 3:50 | the table is due (5m - 2 x 30s - 10s) |
| 4:20 | run 2 publishes; the rows it replaces are 4m 20s old |

**3. A table that cannot keep it says so, before and while it is late.** A table can keep its maximum age only if
twice its usual run and the ten seconds fit into it (changed in review from "at most half": beyond that sum the table
is late in every cycle). `status` shows both the
lateness and the cause:

```
$ rowvioli status
source  table             target            max_age  age     late  due     kept     status   reason
erp     public.orders     raw_erp.orders    5m       2m            in 1m   100.0 %  ok
erp     public.stock      raw_erp.stock     5m       4m            now     61.2 %   ok       runs usually take 3m, so the mirror gets 6m 10s old before the next run can publish: more than max_age 5m
erp     public.prices     raw_erp.prices    5m       7m      2m    now     98.7 %   loading  485,000 of about 1,000,000 rows
crm     contacts          raw_crm.contacts  1h       1h 20m  20m   now     99.0 %   ok       due for 24m and no worker is free to take it
crm     accounts          raw_crm.accounts  1h       3h      2h    in 40s  71.4 %   failed   62 % of the rows would be deleted, ...
```

`late` is empty for a table that keeps its promise. A monitoring system asks one question: is any `late` filled, or
any status `failed`. `rowvioli status --check` asks exactly that, beside what it asks today.

No setting is added to the definition.

## User Stories

### The age is the age of the rows

1. As a consumer, I want the age of a mirror to count from the moment the run that published it began, so that the age is never smaller than the age of the rows I read.
2. As a consumer, I want `loaded_at` in the status view, `_loaded_at` in the change log and the history views to stay the moment of publishing, so that nothing I built on them changes.
3. As a consumer, I want the status view to name the moment the read began (`read_at`), so that I can say "as of" for a report.
4. As an operator, I want a run that fails to leave the age counting from the last run that published, so that a table that fails for an hour shows an hour more.
5. As an operator, I want a table never published to have no age and no lateness, so that `new` is not an alarm.
6. As an operator who upgrades, I want every table's read moment filled from its last successful run by the migration, so that no table looks fresher or later than it is on the first day.
7. As an operator, I want a table that gets a new target name to lose the read moment and the usual run time with its other facts, so that the new mirror starts as new.

### A run begins early enough

8. As a consumer, I want a table to be due early enough that its run publishes before the mirror reaches its maximum age, so that `max_age` is the oldest I ever read while workers are free.
9. As an operator, I want the lead to be twice the usual run time plus ten seconds, so that a run somewhat slower than usual and the moment a worker needs to take the table do not make it late.
10. As an operator, I want the usual run time to weigh the latest run most and each older run half as much as the one after it, so that one slow run (a first load, a schema change that rewrites the table) does not decide the next start alone, and a table that grows is followed within a few runs.
11. As an operator, I want the usual run time to count successful runs only, from claim to publish, so that a run ended after `max_seconds` or a failed check does not stretch it.
12. As an operator, I want a table whose usual run time is not known yet (never published) to have no lead beyond the ten seconds, so that nothing is guessed.
13. As an operator, I want the due time still computed from stored facts on every query, so that a changed `max_age` takes effect at once and `apply` needs no exception (decision 22 holds).
14. As an operator, I want a request, a load time (`at`) and the pause after a failure to work as today, so that only the rule "one maximum age after the last success" changes.
15. As an operator, I want a load time to stay the moment the read begins, not moved earlier by the run time, so that "at 14:00" keeps meaning rows as of 14:00.
16. As an operator, I want the order among due tables unchanged (never tried first, then the most overdue measured in maximum ages), so that a five-minute table still overtakes hourly ones.
17. As an operator of a source, I want to read in the documents that a table is now loaded a little more often than once per maximum age (every `max_age` minus the lead), and continuously when its runs take a third of the maximum age or more, so that I can size `parallel` and choose `max_age` knowing it.

### Late is shown, with its cause

18. As an operator, I want the status view to have a column `late`: the age above the maximum age, empty when the promise is kept, so that "is anything late" is one condition.
19. As an operator, I want `late` filled whatever the status (`ok`, `loading`, `failed`), so that a long run and a failing table do not hide it.
20. As an operator, I want `rowvioli status` to show `late` in a column after `age`, in the form of the other durations, so that I see it where I already look.
21. As an operator, I want a table whose usual run taken twice plus ten seconds exceeds its maximum age to say so in the reason column although its status is `ok`: `runs usually take 3m, so the mirror gets 6m 10s old before the next run can publish: more than max_age 5m`, so that I learn it from the first slow run on and not from a consumer.
22. As an operator, I want that sentence shown whether the table is late at this moment or not, so that the warning does not blink with the cycle.
23. As an operator, I want a table that is late, due and not loading to say `due for 24m and no worker is free to take it`, and `due for 24m, waiting for a free slot of its source: parallel = 1` when as many tables of its source are loading as `parallel` allows (added in review), so that I can tell missing workers (none running, too few slots, `parallel` or `max_running` reached) from slow runs.
24. As an operator, I want a failure's reason and a loading table's progress to keep the reason column as today, with `late` beside them, so that the more urgent text wins and the lateness is still there.
25. As an operator, I want the warning as a column of its own in the status view (`warning`), apart from `reason`, so that `reason` keeps meaning "why the last run failed" for everything that reads it.
26. As an operator with a role that may read only the status view, I want `late` and `warning` to work with that right alone.
27. As an operator, I want `status` to keep exiting 0 whatever it shows, so that nothing that calls it today breaks.

### The alarm

28. As an operator, I want `rowvioli status --check` to break as well when a table in scope is late, with no grace time, so that one command is the alarm for a broken promise.
29. As an operator, I want a table that keeps its maximum age never to trip the check in its normal cycle, so that the alarm is silent until something is wrong.
30. As an operator, I want a table that cannot keep its maximum age to trip the check every cycle until I raise `max_age` or make the read faster, so that an unmeetable definition is not something I get used to.
31. As an operator, I want the freshness view to count a mirror as late by the same rule (from one maximum age after a read began until the next publish), so that `kept` and `late` never disagree.
32. As an operator, I want a table that keeps its promise to read `100.0 %` there, so that anything less is a finding.
32a. As an operator, I want `worst_age` there to count from the read as well, so that it is the oldest a consumer read.
32b. As an operator, I want `--check` to keep breaking on `failed` and on a table due for longer than the grace time without loading, so that a fleet with no worker alive is noticed before the first table is late.

### Documents

33. As a reader of the glossary, I want Maximum age, Age and Due to say what the program does now, and the new terms Late and Usual run time, so that the words carry the model.
34. As a reader of `docs/decisions.md`, I want a new decision with the alternatives that were rejected and its price, and decisions 20 and 22 marked as changed by it.
35. As a reader of `docs/loading.md`, I want the table of facts and the due rule to show the two new facts and the new rule.
36. As a reader of the README and `docs/definition.md`, I want the sentence about freshness to be true as written: a mirror is never older than its `max_age` while a worker is free and twice its usual run time and ten seconds fit into it.
37. As a reader of `docs/operation.md`, I want the paragraph on `status` to explain `late` and the two warnings, with the way out for each (raise `max_age` or speed up the read; start workers or raise `parallel`).
38. As a reader of the changelog, I want it said that `age` now counts from the read, that tables load somewhat more often, and that every worker is updated with the step of the schema.

## Implementation Decisions

- **Two new facts per table** on `_rowvioli.tables`: `read_at`, when the run whose rows are published began, and
  `usual_run`, the usual run time. Both are written in the publishing transaction, by the statement that sets
  `loaded_at` today: `read_at` takes the row's `attempted_at` (the claim, which precedes the read, so the age errs
  on the old side), and `usual_run` becomes the mean of this run's time (claim to publish) and the value before, or
  this run's time when there was none. That is the weighting the owner asked for: each older run counts half as
  much. One value is stored, no list of runs is read.
- **`loaded_at` keeps its meaning** (the moment of publishing), and so do `_loaded_at` and the history views.
- **The status view** computes:
  - `age` = now minus `read_at`;
  - `late` = `age` minus `max_age` when that is positive, else null;
  - the due rule after a success: `read_at + max_age - (2 x usual_run + 10 seconds)`. The other branches (never
    attempted, requested, the pause, the next load time) are untouched. A due time that lies before `loaded_at` is
    simply due now: no floor is needed.
  - `warning`: the slow-run sentence when `2 x usual_run + 10 seconds` is more than `max_age`; else the no-worker sentence
    when the table is late, due, not loading and not failed; else null. `reason` is untouched.
  - `read_at` and `usual_run` as columns.
- **The claim order** keeps its formula (time since due, in maximum ages). It reads the new due time and needs no
  change of its own.
- **`rowvioli status`** gets the column `late` after `age`. Its last column shows, in this order, the reason of a
  failure, the progress of a loading table, the warning. It still computes nothing the view does not.
- **The constants** (twice the usual run, ten seconds, half as much per older run) are in the view and the
  publishing statement, not in the definition. No setting.
- **Schema version 6.** One step, 5 to 6, by the mechanism of decision 54: the two columns, the status view and the
  freshness view replaced in place (so that grants on them stay). The step fills `read_at` and `usual_run` for
  every table from its last successful run in `_rowvioli.runs` (`started_at`, and `finished_at - started_at`); a
  table without such a run takes `loaded_at` and no usual run time. `init` prints the grants the step needs, if
  any. Every worker is updated with it (the rule of `.scratch/migration/spec.md`).
- **The freshness view** counts a mirror as late from `max_age` after the read of a publish began (the run's
  `started_at`) until the next publish (`finished_at`), and `worst_age` from the read. `since` is unchanged.
- **`status --check`** prints a table that is `failed`, late, or due for longer than the grace time without
  loading. The grace time applies to the third only.
- **`apply`** resets `read_at` and `usual_run` where it resets `loaded_at` (a table under a new target name).
- **A new decision** in `docs/decisions.md` (number 60) records the rule, its price and the rejected
  alternatives:
  - *Only the words changed* ("due after `max_age`", the run comes on top): honest, and leaves no condition that
    means "promise broken".
  - *The age from the read, the due time unchanged*: the age is honest, every table is late in every cycle by its
    run.
  - *The last run alone as the estimate*: one first load or one rewrite decides the next start.
  - *Due at half the maximum age, no estimate*: needs no stored run time and doubles the reads of every source.
  - *The lead measured from due to published* (the wait for a worker included): workers that are busy would make
    every table due earlier, which makes them busier.
  - *A new status `late`*: lateness comes with every status, so it is a column.

### What this changes in what 0.6.0 built

- The freshness view is no longer strict by construction: a table that keeps its promise reads 100 %. The pages that
  explain "about 91 %" are rewritten.
- `status --check` also breaks on a late table.
- The glossary's Promise loses "give or take the wait for a worker and the run".
- `docs/definition.md` says again that a mirror is never older than its `max_age`, with the two conditions.

### Who implements

Estimate, to be checked again per ticket:

| Work | Model |
|---|---|
| The two facts, the publishing statement, the status view (age, late, due, warning), the freshness view, the step of the schema | Opus. The due rule decides when every table loads; the cases with `at`, the pause and a changed `max_age` need judgement. |
| The column `late` and the warning in `rowvioli status`, `--check` on a late table | Sonnet. Formatting over the view. |
| Glossary, the decision, the pages, the changelog, version 0.8.0 | Sonnet. |
| Review of the whole at the end | Opus. |

## Testing Decisions

A good test here states facts and asks what a person or a monitoring system would ask: the row of the status view,
the output of `rowvioli status`, the state after `rowvioli run`. No test asks how the view computes it.

No new seam. Four existing ones, the view first:

1. **The status view fed with rows written by SQL** (prior art: `tests/test_status.py`, whose fixture adds a table
   with any facts). Most of this spec is tested here, without a run and without waiting:
   - the age counts from `read_at`, not from `loaded_at`;
   - due at `read_at + max_age - 2 x usual_run - 10s`; without a usual run time only the ten seconds;
   - `late` null inside the maximum age, the difference beyond it, and filled while the table lock is held and for a
     failed table;
   - the slow-run warning when twice the usual run and ten seconds exceed the maximum age, not when they equal it; shown when the table is not late;
   - the no-worker warning only when late, due, not loading and not failed;
   - a request, a load time and the pause give the due time they give today (the existing tests stay as they are);
   - a shortened `max_age` makes a table late without a run;
   - the existing test "due one max_age after loading" is rewritten to the new rule.
2. **A real run** (prior art: `tests/test_run.py`, `tests/test_pause_requests.py`): after a success `read_at` is the
   run's `started_at` and `usual_run` its duration; after a second success `usual_run` is the mean of the two; a
   failed run changes neither. A source view that sleeps gives a run of known length, as the tests of `max_seconds`
   have it.
3. **The output of `rowvioli status`** (prior art: `tests/test_status_command.py`): the column `late`, the last
   column's order of reason, progress, warning, and `--check` printing a late table and exiting 1.
   The freshness view is tested where it is today, with runs written by SQL: a table whose every read began less
   than `max_age` before the next publish reads 100.
4. **The upgrade** (prior art: `tests/test_upgrade.py`): a target of the version before, with successful runs in
   `_rowvioli.runs`, has `read_at` and `usual_run` filled after the step; a table without a run takes `loaded_at`.

Nothing here needs a table large enough for `bench/`.

## Out of Scope

- A setting for the lead, the weighting or the ten seconds. If one seems needed while building, stop and ask.
- A line of the worker for a slow run. A worker says what it does; `status` and the check say what is.
- An exit code of `run` or `work` for lateness. The check is the alarm.
- Any coupling of `max_seconds` to `max_age`: a first load may take longer than every later run.
- Alerts sent by the program, metrics endpoints.
- A snapshot the connectors guarantee. `read_at` is the claim, which is before the first row is read; the rows are
  that old or younger.

## Further Notes

- **Decided here by assumption**, each one sentence to overturn:
  - The lead is twice the usual run time plus ten seconds. The ten seconds cover the worker's two-second look at the
    target and the start of a run process; without them every table with fast runs would be late by a second or two
    in every cycle.
  - Each older run counts half as much (the newest run is half of the estimate).
  - The slow-run warning begins where twice the usual run and the ten seconds exceed the maximum age, the lead of
    the due rule: from there the table is late in every cycle (changed in review from "above half"). Between about
    a third and that point the table loads continuously and keeps it.
  - A maximum age under about twenty seconds cannot be kept by this rule and warns once its runs are known.
- **The price.** Every table is read a little more often. A table whose runs take a third of its maximum age or more
  is read without a break. After one very slow run (a first load of two hours on an hourly table) the table is read
  without a break for some runs, until the estimate has halved its way down; then the cycle is normal.
- **Version.** 0.8.0: the age changes its meaning and the schema gets a step.
- **Simplicity.** The owner's rule holds: one carrying idea. The whole warning system is one column and one
  condition; the two sentences in the reason column only say why.
