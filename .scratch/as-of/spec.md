# As of: every mirror at any moment, by one setting

Status: wontfix

Not needed at present (owner, 2026-12-03). The concept stays as groundwork; a consumer who asks for a report at a
past moment is what would revive it.

Written 2026-12-03 for the owner, who kept this idea and asked for a concept worked out to the last pitfall. Based on
0.6.0 (`32e8ff6`). Every number and every "tried" below is from that day, against the released program in a
throwaway PostgreSQL 14, 15, 16 and 17 on one laptop; the scripts are not in the repository. Nothing is built.

Companion: `.scratch/signatures/spec.md` (a change log that can prove nobody touched it). Either can ship without
the other; each needs a step of the schema version, and shipped together they share one. A first draft was reviewed
against the code the same day, and what the review found is worked in.

## Problem Statement

The history is there and hard to use. Every table with a key keeps every version of every row, and "the table as it
was at a moment is one condition on the view" (decision 40). One condition per table, in every query, with the moment
written each time: nobody rewrites a report of six joins that way, so the question "what did this report say on
31 December" is not asked, although the answer is in the target.

Three things are wrong with the condition as a tool:

- A report is written once, against the mirrors. To see it at a moment it has to be written again against the
  history views, with other columns in them (`_valid_from`, `_valid_to`, columns that went, retired columns).
- For one moment the history view reads and sorts the whole change log: 4.8 s on a log of 3 million rows, where the
  same moment asked of the log directly took 1.4 s (and section 13 of `docs/measurements.md` says the same, 2.6
  times).
- It is silent where it cannot answer. Before the first row of a change log it returns nothing, and before the cut
  of a pruning (`log_keep`) it returns a table that lacks rows (`docs/target.md` says so). A sum over such a table
  is a wrong number without a warning.

PostgreSQL has no `AS OF` (not in 18; 19 added only `FOR PORTION OF` for periods an application keeps). Snowflake has
it per table in each query (`AT(TIMESTAMP => …)`).

## Solution

**Every mirror has a function of its name with `__at`, which is the mirror, or the table as it was at the moment the
session names.**

```sql
CREATE VIEW marts.open_items AS                      -- written once
SELECT c.customer_no, c.city, sum(o.amount) AS open
  FROM raw_erp.customers__at() c JOIN raw_erp.orders__at() o USING (customer_no)
 WHERE o.status = 'open' GROUP BY 1, 2;

SELECT * FROM marts.open_items;                      -- today, at the speed of the mirrors

SET rowvioli.as_of = '2026-12-31 23:59:59+01';
SELECT * FROM marts.open_items;                      -- the same report, as the mirrors were at year's end

SELECT * FROM raw_erp.customers__at('2026-11-30 12:00+01');   -- one table at a moment, whatever the session says
```

- No setting in the definition, no command, no table in `_rowvioli`: one function per mirror, made by the run that
  publishes.
- Without the setting the function costs nothing: Postgres puts its text into the query, and the part that reads the
  change log is never run (tried: the plan says `never executed`, a read by key uses the mirror's primary key, 0.4
  against 0.2 ms).
- With the setting, everything that is built on `__at()` functions travels: views on views, a BI tool's query, a
  `psql` session.
- **It never answers wrong in silence.** A moment the change log cannot answer (before its first row, before a
  pruning's cut, or a table without a change log) is an error that names the table and the moment from which it can.
- **The rule a reader has to know: that moment's rows, in today's columns.** A column the source added later is
  empty before; one that left the mirror is not there; a renamed one has today's name; one that came back with a
  type of another family is empty for the moments before (its old values are in the history view).
- The moment is the moment of a run, as in the history view: what the mirror showed then, never what the source
  held then.

## User Stories

### Reading

1. As a consumer, I want `raw_erp.customers__at()` to return exactly the rows and columns of `raw_erp.customers` while `rowvioli.as_of` is not set, from the table's first run after the upgrade on, so that I can build on it and lose nothing.
2. As a consumer, I want no cost for that: the plan Postgres makes for a query on `__at()` without the setting reads the mirror, uses its indexes and may run in parallel, as on the mirror itself.
3. As a consumer, I want `SET rowvioli.as_of = '<moment>'` to make every `__at()` in my session return its table as its mirror was at that moment, so that a report I wrote once answers for the past.
4. As a consumer, I want the same through any number of my own views on top, without touching them.
5. As a consumer, I want `raw_erp.customers__at('<moment>')` to return that moment whatever the session says, so that I can compare two moments in one query.
6. As a consumer, I want a moment at which the change log cannot answer to fail the query with a message that names the table, the moment I asked for and the moment from which it answers, so that I never read a table that lacks rows.
7. As a consumer of a table without a change log (no key, or `log = false`), I want its `__at()` to exist and return the mirror, and to fail for any moment with a message that says it has no change log, so that a report over ten tables is built the same way for all of them and fails loudly for the one that has no past.
8. As a consumer, I want `RESET rowvioli.as_of`, an empty value and the end of a transaction with `SET LOCAL` to mean "now" again, so that nothing I do to end the journey breaks my queries.
9. As a consumer, I want a value that is no moment to fail every read of a `__at()` that is given no moment of its own with Postgres's message for it, so that a typing mistake does not show me today under yesterday's heading.
10. As a consumer, I want the moment read as `timestamptz`: with an offset as written, without one in my session's time zone, as the history view reads it.
11. As a consumer who asks for one key at a moment, I want that fast with the index `docs/target.md` already advises (tried: 0.3 ms against 55 without it).
12. As a consumer, I want to know for each table which moment I am really seeing (the last run that published a change at or before my moment), and the page to show the query for it.
13. As an administrator, I want to give a role a fixed moment (`ALTER ROLE closing_2026 SET rowvioli.as_of = …`), so that the auditors of a year read every report as of its end and cannot forget the setting.

### Columns and dependents

14. As a consumer, I want my view on `__at()` to stop a change of columns only when it reads the column that changes, exactly as my view on the mirror does today, so that building on `__at()` does not make every change of the source my problem.
15. As an operator, I want a column the source adds to be in `__at()` with the run that adds it, and a column that leaves the mirror to leave `__at()` with that run, with no step of mine.
16. As an operator, I want a run to stop, with the reason it gives today for a consumer's view on a mirror, when a consumer's view reads through `__at()` a column that would be dropped, retyped or retired.
17. As a consumer, I want a renamed column to keep working in my view, as it does in a view on the mirror.
18. As a reader of the pages, I want the rule "that moment's rows, in today's columns" said once, with what it means for a new, gone, renamed, widened and retired column, and where the old values of a retired column are.

### Creation, rights, hand

19. As an operator, I want the function made by the first successful run of each table after the upgrade, and kept right by every run after it, so that there is no command and no migration.
20. As an operator, I want a run to replace the function only when it would be different, so that an ordinary run touches no catalogue row of it.
21. As an operator, I want any function or procedure of that name that the program did not write, whatever its arguments, to stop the run before it publishes, named, as a table of mine under a change log's name does today.
22. As an operator of a target older than PostgreSQL 15, I want no `__at()` functions and one line that says so, because there a consumer's view on one would not stop the drop of a column it reads and would then show wrong values in silence (tried on 14).
23. As a security officer, I want the page to say plainly who can read the past: whoever may read the change log; that a reader of a view built on `__at()` needs `SELECT` on the mirror and on the change log himself, unlike with a view on a view; and that row-level security a consumer put on a mirror does not reach its change log.
24. As an operator who renames or moves a mirror by hand (a changed target name), I want the instruction to name the function with the other three, and a forgotten one to fail loudly, not answer wrong.
25. As an operator who restores a dump, I want the functions and the views on them to come back working (tried).

### Pruning

26. As a consumer, I want a pruned change log to answer through `__at()` for every moment from the pruning's cut on, and to refuse a moment before it, so that `log_keep` shortens the journey and never falsifies it.
27. As an operator, I want a pruning that removed no row to shorten nothing.
28. As an operator, I want a longer `log_keep` to bring nothing back and a shorter one to move the earliest moment only when a pruning has removed rows, as decision 57 says for the history.

## Implementation Decisions

### A function, not a view

`<target table>__at(moment timestamptz DEFAULT NULL) RETURNS SETOF <mirror> LANGUAGE sql STABLE PARALLEL SAFE`, with a
body of text (not `BEGIN ATOMIC`), owned by the worker's role, in the schema of the mirror.

- **Why not a view** (`<table>__at` beside `<table>__history`), which was the first idea and reads better in a BI
  tool: Postgres alters or drops no column a view reads, so the run would have to drop the view for every change of
  columns but a new one, as it does the history view (`carry_out`), and every view of a consumer on it would be in
  the way. Tried with real runs: a consumer's view that reads only `city` stopped the retirement of `zip`, with
  `view public.rep_v_city depends on view raw_try.customers__at`. `docs/target.md` says the same of a view on a
  history view. An object that is made to be built upon cannot stop every change of the source.
- **What the function does instead**, tried on PostgreSQL 15, 16 and 17: a consumer's view on `t__at()` depends on
  the function and on the columns of the mirror it reads, each by itself (`rule _RETURN on view rep depends on
  column city of table raw.t`). So a column it does not read is dropped, widened, retired or renamed while it
  exists, and for one it reads the run stops with the reason it has today (`column zip has another type in the
  source and would leave the mirror raw_try.kunden, but view public.rep_f_zip depends on column zip of table
  raw_try.kunden: change or drop that, and the next run goes on`; SQLSTATE 2BP01, which `alter` handles already).
  `CREATE OR REPLACE FUNCTION` keeps owner, grants and dependents and takes no lock on a table.
- **PostgreSQL 14 records no such dependency** (tried): the column is dropped, and the consumer's view returns NULL
  for it, or after a change of type values of another type than its column says. So the run creates the function
  only where `server_version_num >= 150000`. On an older target `rowvioli init` and `rowvioli apply` say one line:
  `this target is PostgreSQL 14: the functions <table>__at are not made, they need 15`. PostgreSQL 14 left support
  in November 2026.
- **`SETOF <mirror>`**: the function returns the mirror's own row type, so it has the mirror's columns by itself and
  cannot drift. `DROP TABLE` of a mirror then needs `CASCADE` or the function dropped first (tried: `function
  raw_try.kunden__at(timestamp with time zone) depends on type raw_try.kunden`); the pages that drop a mirror say so.
- **Inlined**: a `STABLE`, non-`STRICT` SQL function without `SET` and without `SECURITY DEFINER` is put into the
  calling query (tried on 14 and 16, with the argument left out, NULL and given). `SECURITY DEFINER` would end that
  and make every read materialise the whole table, so it is not used, and that decides the rights (below).
- **The argument** wins over the setting. It exists because a session has one setting and a comparison needs two
  moments. Decision 40 rejected "a function `as_of(table, time)` in place of the view"; this is beside the view, one
  per table, and typed. The new decision says so.
- The body names its argument as `$1`, never by name: a column `moment` of the table would win over a parameter of
  that name.

### The body

For `raw_erp.customers` with the key `customer_no`, a change log and no change of key:

```sql
/* rowvioli 1 */
SELECT customer_no, name, city FROM ONLY raw_erp.customers
 WHERE coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz) IS NULL
UNION ALL
SELECT customer_no::text, name::text, city::text
  FROM (SELECT DISTINCT ON (customer_no) * FROM ONLY raw_erp.customers__log
         WHERE _loaded_at <= coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz)
         ORDER BY customer_no, _loaded_at DESC, _op = 'D') l
 WHERE _op <> 'D'
   AND coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz) IS NOT NULL
   AND CASE WHEN coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz) IS NULL
              OR coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz)
                 >= timestamptz '2026-01-03 06:58:57.722619+00'
            THEN true
            ELSE ('raw_erp.customers at ' ||
                  coalesce($1, nullif(current_setting('rowvioli.as_of', true), '')::timestamptz)::text ||
                  ': its change log answers from 2026-01-03 06:58:57.722619+00 on')::boolean END
```

Every part is there for a reason that was tried:

- **`nullif(…, '')`**: after `RESET`, and after a transaction that used `SET LOCAL`, the setting is the empty text,
  not NULL, and a cast of it fails while Postgres plans, also in the branch that never runs, also for `EXPLAIN`.
  Without `nullif` every query on a `__at()` in that session fails with `invalid input syntax for type timestamp
  with time zone: ""`.
- **The first branch** is the mirror (`ONLY`, decision 55). Its condition does not depend on a row, so Postgres
  makes it a one-time filter and does not run the other branch.
- **The second branch** is the replay of `docs/target.md` up to the moment: for each key its latest row at or before
  it, a `D` left out; at one moment a `D` loses against another row, as in the replay. It reads the change log, not
  the history view: 1.4 against 4.8 s for a count at a moment on 3 million log rows, 0.3 ms against 50 for one key
  with the advised index, and no dependency on the history view, which the run drops and creates again. Both gave
  the same rows at each of 30 moments on a log with updates, deletes, a new column, a rename, a widening, a
  retirement and a change of key, and the same as the copies of the mirror kept after each run.
- **A change of key**: one such branch per stretch of one key, with the stretch's cut from the comment on `_op`, as
  `keys_and_cuts` gives them for the history view. From the moment of the change on, the old stretch gives nothing,
  because every one of its keys ends in a `D`.
- **The casts** to the mirror's types (`format_type`) make the two branches one type where the change log's column
  is of the mirror's family and not yet its type; a column of equal type gets none. A mirror column is always a
  column of the change log (a run stops otherwise, `is not in the change log`). Types are written as `format_type`
  gives them under an empty `search_path`, as `alter` does, because the body is read with the reader's search path.
- **A change log's column wider than the mirror's** (a person widened it by hand, which stays, case D4 of
  `.scratch/schema-changes/cases.md`): a cast to the narrower `numeric(p,s)` or `timestamp(n)` would round without
  a word. Such a table gets the body without a past, with the refusal `raw_erp.customers at <moment>: column amount
  is numeric(12,4) in its change log and numeric(10,2) in the mirror, so the past cannot be shown in today's
  columns`. The test is the one the program has: `wider(log, mirror) != mirror`.
- **The refusal** is a cast that fails, because it is the only way to raise an error that needs no function and
  therefore no right: `ERROR: invalid input syntax for type boolean: "raw_erp.customers at 2026-01-01 00:00:00+00:
  its change log answers from 2026-01-03 06:58:57.722619+00 on"`. The words before the quote are Postgres's and
  stay. A function `_rowvioli.refuse(text)` gave a cleaner line and failed for every reader without `USAGE` on
  `_rowvioli` (tried: `permission denied for schema _rowvioli`, also without the setting, since the body is read
  with the caller's rights), and reading the earliest moment from `_rowvioli.tables` failed the same way. The
  earliest moment is therefore a literal in the body. The `CASE` answers `true` for no moment because Postgres
  evaluates such an expression while it estimates.
- **A table without a change log** has the first branch and, as its second, the mirror again under a condition that
  is true for no moment and a refusal otherwise: `raw_files.prices at <moment>: it has no change log, so only its
  present state is known`.
- The moment in the message is in the session's time zone, as Postgres writes a `timestamptz`; the earliest moment
  is written by the run in UTC.

### The earliest moment

The change log says from when it answers, in a comment on its column `_loaded_at`, as it says its keys on `_op`
(decision 54): `{"from": "2026-01-03T06:58:57.722619+00:00"}`.

- A run that begins a change log writes its own moment.
- A pruning that removed at least one row raises it to its cut (`now() - log_keep`, the moment `prune` computes), if
  that is later. A pruning that removed none leaves it. From the cut on a pruned change log answers as before
  (decision 57): a version valid at such a moment ended at or after it, or is current, and is kept; a key deleted
  before the cut is rightly absent.
- A change log without the comment (begun by an older version, or a person dropped the comment): the run writes it
  from the earliest `_loaded_at` of the change log, one pass, and where the table was pruned already
  (`tables.pruned_at`) from that moment if it is later. The cut of a pruning by 0.6.0 is not recorded anywhere, and
  the pruning's own moment is the earliest that is certainly right. `log_keep` shipped in 0.6.0 days before this was
  written, so little is lost.
- Where `log_keep` is set, the comment is missing and `pruned_at` is empty (`_rowvioli` was built anew after a
  pruning by 0.6.0), it is the run's own moment: the earliest row of a pruned change log is too early.
- An empty change log: the run's own moment.
- It never moves back.
- It is the one source for the literal in the function's body.
- The pass for a change log without the comment is named as pruning is, when a run outlasts `max_seconds`
  (`while reading from when the change log … answers`). With signatures in the same release it is the pass of the
  first signature.
- Writing the comment needs what pruning needs: the worker's role owns the change log or is a member of its owner.
  Otherwise the run fails with a reason in the form `prune` has: `the change log raw_erp.customers__log is to say
  from when it answers, which needs its owner, and <role> is not: ALTER TABLE … OWNER TO <role>, or GRANT <owner>
  TO <role>; nothing was published`.

Nothing is stored in `_rowvioli`, so a rebuilt `_rowvioli`, a dump and a rename by hand lose nothing.

### Schema version

One step by the mechanism of decision 54 that changes no object. It is there so that a worker of 0.6.0 refuses the
target: such a worker would prune without raising the earliest moment, and `__at()` would then answer a moment
before the cut with rows missing, and it would change columns without replacing the function, and every read would
fail. With signatures in the same release the step is theirs (5 to 6).

### When a run makes it

In `publish`, after the change log has its rows and was pruned, in the publishing transaction:

1. The run builds the body from what it knows then: the mirror's columns and types, the stretches of the change
   log, the earliest moment, whether there is a change log.
2. It reads every function and procedure of that name in the schema. None: it creates it. The one with the argument
   `timestamptz`, whose body begins with the program's mark, that returns the mirror's row type, and differs: it
   replaces it. One that is equal: nothing. So an ordinary run reads one catalogue row and
   writes none, and a run that changed columns, a key, pruned, or began or lost a change log replaces the function
   in the transaction that publishes the change. This matters: tried, between a change of columns and the
   replacement every read fails (`return type mismatch … Final statement returns too few columns`, `column "note"
   does not exist`, `UNION types integer and text cannot be matched`); in one transaction no reader sees that.
3. Any other function or procedure of that name, whatever its arguments, is a person's: the check before
   publishing fails with `a function raw_erp.customers__at(text) exists that this program did not write; rename or
   drop it, and the next run goes on`, as for a table under a change log's name (`load.py`, `check`). Tried: a
   person's `customers__at()` without arguments makes every call fail (`is not unique`), and one with a `text`
   argument answers `customers__at('2026-…')` in place of the program's. The mark is read again inside the
   publishing transaction, since `CREATE OR REPLACE` would overwrite what a person made in between.
4. A marked function that returns another table's row type (the mirror was renamed by hand, the function was
   forgotten, and a mirror came under the old name) cannot be replaced (`cannot change return type of existing
   function`): the check fails with `the function raw_erp.customers__at(timestamp with time zone) returns
   raw_erp.clients, the table it was made for: DROP FUNCTION …, and the next run makes it anew`.
5. Creating needs `CREATE` on the schema, replacing needs the function's owner or a member of it (workers under
   several roles: as for the history view). Without: the run fails, nothing is published, and the reason names the
   right and the grant, in the form `must be owner of table` has today (`reason_line`).
6. Order in `publish`, after `write_log` and `prune`: the comment on `_loaded_at`; with signatures, the signature;
   then the function; then `record_columns`, the check of the target name, the run's row, the notification, COMMIT.
7. On a target older than 15 that holds marked functions (restored from a newer one), the run drops them.

`apply` refuses nothing new: functions and tables have names of their own in Postgres, so `customers__at()` and a
table `customers__at` do not meet, and `__at` is shorter than `__history`, which sets the longest name already.

### What a reader needs, and what the past shows

- `EXECUTE` on the function: everybody has it unless a site took it from `PUBLIC`; `CREATE OR REPLACE` keeps what was
  granted. `ALTER DEFAULT PRIVILEGES … ON TABLES` does not cover functions, and needs not.
- `SELECT` on the mirror **and on the change log**, also for a read without the setting, and also for a reader who
  only reads a consumer's view built on the function (tried: `permission denied for table t__log` in both cases).
  Postgres checks the tables of a function it puts into a query with the rights of whoever runs the query, not of
  the view's owner. The consumer role of `docs/operation.md` has both through its default privileges. A site that
  gives its readers the marts and not the raw tables cannot give them reports on `__at()`; the way out there is a
  table the site fills itself, for the moments it wants.
- Whoever may read a change log may read every past row of it. Row-level security or a column grant a consumer put
  on a mirror is not on its change log. That is so today with the history view; the page says it now.
- Nothing in `_rowvioli`.

### What the moment means

- **A run's moment.** `_loaded_at` is the `now()` of the publishing transaction, its begin. A moment at or after it
  shows what that run published, although its commit came a little later (for a long publish, as much later as it
  took). The same holds for the history view.
- **Each table by itself.** Two tables are loaded at different moments (decision 8); at one `as_of` each shows its
  own last publish before it. Which one, per table:
  `SELECT max(_loaded_at) FROM ONLY raw_erp.customers__log WHERE _loaded_at <= '<moment>'` is the last change; the
  last load without a change is in `_rowvioli.runs` while that is kept.
- **Changes between two runs** are one version, the last (as in the history).
- **A moment at or after the last run**, also one in the future and `infinity`, shows the present, read from the
  change log. It is equal to the mirror, since a change log that exists is complete, with the three exceptions the
  pages name today: a consumer's trigger that changes what a run writes into the mirror, rows of the mirror deleted
  by hand, and a clock set back between two runs (an open point: the history's order is the clock's).
- **`'now'`, `'today'`, `'yesterday'`** are moments to Postgres and work.
- **Today's columns.** New column: NULL before it came. Gone from the mirror: not there (the history view has it).
  Renamed: today's name at every moment. Widened: today's type. Retired (came back in another family): NULL before
  the retirement, the old values are in the history view under `<name>__<run>`. The columns table says when each
  happened (`_rowvioli.columns__history`).

### What bites, and what the pages say about each

| Trap | What happens | Said where |
|---|---|---|
| `REFRESH MATERIALIZED VIEW` or `CREATE TABLE AS` while the setting is set | The past is stored as if it were the present (tried) | `docs/target.md`, with the advice to refresh in a session of its own |
| A pooler in transaction mode (PgBouncer) | A `SET` reaches other clients or is lost | `SET LOCAL` inside a transaction, or the argument |
| A role or database default (`ALTER ROLE … SET`, `PGOPTIONS`) | Works (tried); such a role never sees today | story 13 |
| Estimates | Postgres estimates both branches, so a query on `__at()` expects up to twice the rows of the mirror; a large join may be planned differently than on the mirror. Not measured | `docs/target.md`; ticket 1 measures a join |
| Parallel plans | Possible with the earliest moment as a literal (tried); a subquery for it prevented them, which is one more reason for the literal | decision |
| One moment on a long change log | Reads the change log once: 1.4 s for 3 million rows; the index of `docs/target.md` helps one key, not a whole table | `docs/target.md` |
| The change log's column wider than the mirror's | Every moment is refused, in words (above); a cast would round in silence | `docs/target.md` |
| A step by hand between two runs: a column added to or dropped from the mirror, a type widened, the change log dropped | Every read of the function fails, also without the setting, until a run has published (the body is text and follows nothing by itself). Where the run then stops (`is not in the change log`), until the person has done what the stop says | `docs/loading.md`, at each such step |
| A reader's own view after a rename | Keeps its own column name, by position, as a view on a table does | `docs/target.md` |
| `DROP TABLE` of a mirror | Needs the function dropped first; `CASCADE` also takes every consumer's view on it | `docs/loading.md` |
| Mirror renamed or moved by hand | The function goes along with `ALTER FUNCTION raw_erp.customers__at(timestamptz) RENAME TO clients__at` or `SET SCHEMA`; the next run rewrites its body. Forgotten: the next run makes one under the new name, and the old one fails for every reader with `relation "raw_erp.customers" does not exist` | `docs/loading.md`, "The target name changed" |
| The change log dropped (`log = false`) | The next run rewrites the function to the one without a past | `docs/loading.md` |
| A table that left the definition | Its function stays with its mirror, and works | - |
| A table of one's own that inherits from mirror or change log | Not read (`ONLY`) | - |
| A site that revoked `EXECUTE` from `PUBLIC` | `ALTER DEFAULT PRIVILEGES FOR ROLE <worker> GRANT EXECUTE ON FUNCTIONS TO <consumer>` once, and a grant for those that exist; a replacement keeps it | `docs/operation.md` |
| A function given another owner | The next run that has to replace it fails with the reason of step 5 | `docs/target.md` |
| A function a person altered (`ALTER FUNCTION … SET`, `SECURITY DEFINER`, `VOLATILE`) | Still marked as the program's: the next run that replaces it sets the body, not these; with them the function is no longer put into the query and every read costs the whole table. The page says not to | `docs/target.md` |

### Decisions and pages

- A new decision, "A mirror at a moment is a function, and the session names the moment": the sentence, why, the
  price (a reader needs the change log; PostgreSQL 15; a call with parentheses; a refusal in Postgres's frame), and
  the rejected: a view; a schema of views with the mirrors' names; the history view as the source; a helper function
  for the refusal; the earliest moment in `_rowvioli`; `SECURITY DEFINER`; `BEGIN ATOMIC`; an empty result before
  the earliest moment; the old values of a retired column cast into the new type. Decision 40 gets "Changed by".
- The glossary gets **At function** ("`<target table>__at()`: the mirror, or the table as it was at a moment, in
  today's columns") and **Earliest moment**; "History" names the function beside the view.
- `README.md`: the example above in place of nothing, four lines, under "When a table is loaded". `docs/target.md`
  "History": a part "The table at a moment", the rule about columns, the traps, who may read; the sentence "A moment
  before the first load returns nothing" stays true of the view and gets the function's refusal beside it.
  `docs/loading.md` "What a person does by hand": four objects instead of three. `docs/commands.md`: the line of
  `apply` about a changed name names `__at` with `__log` and `__history`. `docs/operation.md`: the rights.
  `docs/open-points.md`, `docs/measurements.md` (a section with the numbers of ticket 1), `CHANGELOG.md`.

### Who implements

| Work | Model |
|---|---|
| Ticket 1, an experiment and no change: the body as the program would write it on every case of `.scratch/schema-changes/cases.md` and of pruning, against copies of the mirror; a join of two large tables through `__at()` against the mirrors, with its plan; PostgreSQL 15 through real runs | Opus |
| The earliest moment: the comment, pruning, the first run after the upgrade | Opus |
| Building, comparing and replacing the function in `publish`; the check for a person's function; the version gate | Opus |
| The tests | Sonnet |
| Pages, glossary | Sonnet; the decision's text Opus |
| Review at the end, and a shakedown narrowed to readers (personas who build reports) | Opus |

## Testing Decisions

The existing seam: the program as a process against PostgreSQL in Docker through the `rv` fixture; a test looks at
what a consumer sees, with `psql`, and imports nothing. Prior art is `tests/test_history.py` throughout.

1. Without the setting `t__at()` equals the mirror, after every kind of run. (`test_the_condition_for_a_moment…`)
2. With the setting, and with the argument, it equals the copy of the mirror taken after the run before that
   moment, for moments before, at and after each run: updates, deletes, a row deleted and back, a new column, a
   rename, a widening, a retirement, a column gone, a change of key, a change log switched on late.
   (`tests/test_columns_go_and_come.py`, `tests/test_renames.py`, `tests/test_keys.py`)
3. A view on a view on two `__at()` functions follows the setting; a prepared statement follows `SET` and `RESET`.
4. `RESET`, `SET … = ''`, and a `SET LOCAL` that ended: the mirror again, no error.
5. A value that is no moment fails with Postgres's message; a moment before the earliest fails with the message
   that names both; a table without a key and one with `log = false` return the mirror and refuse a moment.
6. A pruned change log (rows with fixed dates written by the test): every moment from the cut on equals the history
   view before pruning; a moment before it is refused; a pruning that removed nothing moves nothing; a comment that
   was dropped comes back at the pruning's own moment. (the `log_keep` tests of `tests/test_history.py`)
7. A consumer's view that reads `city`: a run that drops, widens or retires another column publishes and the view
   answers; one that would drop or retire `city` stops with the reason that names the view and the column.
   (`tests/test_history.py`, objects in the way)
8. A reader with `SELECT` on the mirror alone is refused with the change log's name; with both he reads; a reader
   without any right in `_rowvioli` reads and is refused a too early moment in words. (`tests/test_history.py:87`)
9. A function of the name a person made stops the run and is named; an ordinary second run replaces nothing
   (the function's `xmin` is unchanged).
10. `pg_dump` and restore: the function and a view on it answer, with and without the setting.
    (`tests/test_dump.py`)
11. On PostgreSQL 14 no function is made and `init` says the line: the suite run with
    `ROWVIOLI_TEST_IMAGE=postgres:14-alpine` (`conftest.py`), where the other tests of `__at` are skipped.
13. A person's function of the name with no argument, and one with `text`, each stop the run; a marked function
    that returns another table stops it with the `DROP FUNCTION`.
14. A change log's column widened by hand beyond the mirror's: every moment is refused in words, the present reads.
15. A worker of 0.6.0 is refused by the target. (`tests/test_upgrade.py`)
12. A materialized view refreshed under the setting holds the past: a test that pins what the page warns of.

Not tested: a pooler; estimates and join plans (ticket 1 measures them once); Windows.

## Out of Scope

- A common moment for several tables (decision 8; groups were dropped on 2026-12-02).
- The past of a table without a change log, and of a moment before the earliest.
- Yesterday's columns (the table with the columns it had then). The columns table says which they were.
- A command (`rowvioli at`, `rowvioli diff`), a status column, anything in `_rowvioli`.
- Statements that bring a source back to a moment ("undo"), which the research of that day proposed on top of this:
  with the argument it is a `FULL JOIN` of two moments that a person writes; a command for it is a feature of its
  own, and prints source values.
- An index made by the program (decision 40).
- Reports for readers who may not read the raw tables.

## Further Notes

- **Decided here by assumption**, each one sentence to overturn:
  - The suffix is `__at`.
  - The argument exists.
  - A moment before the earliest is an error, not an empty table, although the history view returns nothing there.
  - Tables without a change log get the function too.
  - PostgreSQL 14 gets none, with a line at `init` and `apply`.
  - A person's function of the name stops the run.
- **The price to weigh before building**: a reader needs `SELECT` on mirror and change log. Where that is not wanted,
  the view was the other way, and its price is that every report stops every change of columns.
- **With signatures** (`.scratch/signatures/spec.md`): the function's body is not signed, the change log it reads
  is. The comment on `_loaded_at` is part of what a signature covers (the change log's columns with their
  comments); the run that writes or raises it signs in the same transaction, after the comment.
- **Order of work**: ticket 1 first; it can still overturn the body. Then the earliest moment, the function, tests,
  pages.
