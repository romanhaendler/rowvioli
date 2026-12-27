# Lineage: why a number is what it is

`git blame` for a number. A report says 1,052,228.45. Which rows is that made of? Why was it 1,041,343.38 yesterday? And when an order was wrong, which numbers was it in? rowvioli knows every row of the mirrors and every change of them, and the SQL above them is in the database or in dbt's `manifest.json`. Put together they answer, to the row:

```
$ rowvioli why revenue month=2026-03-01 country=DE --since 7d
month=2026-03-01 country=DE total=1052228.45 orders=10437
  made of 4,408 of raw_shop.customers, 10,437 of raw_shop.orders, 62 of raw_shop.rates: proven, the same SQL over these rows alone gives this row
    raw_shop.orders: id=100029; id=100112; id=100122; id=10034; id=100351; and 10,432 more
    ...
changed 3 times
  published 2026-12-26 22:13:44 UTC  total 1052227.45 -> 1052228.45 (+1.00)
    raw_shop.orders, run 47: 1 row
      id=105: amount 68.93 -> 69.93 (+1.00)
  published 2026-12-26 22:13:40 UTC  total 1051058.78 -> 1052227.45 (+1168.67)
    raw_shop.rates, run 45: 1 row
      day=2026-03-10 currency=GBP: rate 1.0333 -> 1.13663 (+0.10333)
  published 2026-12-26 22:13:26 UTC  total 1041343.38 -> 1051058.78 (+9715.40)
    raw_shop.orders, run 29: 1 row
      id=23419: amount 34.15 -> 9000 (+8965.85)
```

And the other way round:

```
$ rowvioli touches raw_shop.orders id=23419
1 row of raw_shop.orders, part of
  model analytics_staging.stg_orders: 1 row
    order_id=23419 customer_id=17508 amount=9000 currency=USD day=2026-03-05
  model analytics_marts.revenue: 1 row
    month=2026-03-01 country=DE total=1052228.45 orders=10437
  test no_jump it makes fail: 1 row
    month=2026-03-01 country=DE total=1052228.45
```

It needs the extra: `pip install "rowvioli[lineage]"`, and the target's address in `ROWVIOLI_TARGET_URL`. Nothing is installed in the database, nothing is recorded while dbt or a view runs, and nothing is written: the question is asked when you have it, of what is there.

## The proof

A **maker** of a row is a row of a base table it was made from. rowvioli finds the makers by rewriting the SQL, and rewriting can be wrong. So it does not ask to be believed: it runs your SQL again over the makers alone, and compares. `proven` means that the same row came out, to the last digit. Where another came out, the answer says `NOT proven` and the exit code is 1.

What the proof does not say: that every maker was needed. A row that a sum adds as zero is a maker too. And it runs the SQL as rowvioli read it, so the answer is also compared with what the view, the table or the test itself gives now.

## What you can ask about

| You name | It is | Needs |
|---|---|---|
| `marts.revenue` | A view or materialized view, through all views below it | only the database |
| `revenue`, or the table `analytics_marts.revenue` | A model of dbt, also one stored as a table, ephemeral, or not built yet | `target/manifest.json` with compiled SQL, as `dbt build`, `run` and `compile` write it |
| `no_jump`, `not_null_orders_id` | A test of dbt: its rows are its failures, so `why` leads from a red test to the rows of the source. A test that passes has no rows | the same |
| `raw_shop.orders` | A mirror, or any other table: it is made of itself | only the database |

`column=value` picks the row, `--null column` one where the column is null. More than ten matching rows are refused, with an example. `--manifest` names another manifest than `target/manifest.json`, `--json` prints the whole answer.

The answer is computed from the base tables as they are now. A dbt table or a materialized view that was built earlier may say something else, itself or below the view you ask about, and then the answer shows that too (`the database itself says otherwise`): it needs a `dbt build` or a refresh, or its SQL changed since.

### From a red test to the rows of the source

After a `dbt build` with failures, for example at the end of a nightly job:

```bash
jq -r '.results[] | select(.status == "fail") | .unique_id | split(".")[2]' target/run_results.json |
while read -r test; do rowvioli why "$test" < /dev/null; done
```

dbt writes into the manifest the compiled SQL of what it ran last. After `dbt test`, after `dbt run --select`, and for the models that a red test made `dbt build` skip, it is missing: run `dbt compile` before you ask. It writes `run_results.json` anew too, so read the failures first.

### Two projects

rowvioli and dbt need not know of each other: other repositories, other machines, other people. Asking needs three things.

- **One database** that holds the mirrors and what dbt builds, as the question is one query there.
- **dbt's `manifest.json`**, wherever it comes from, such as the artifact of its last production job: `rowvioli why revenue --manifest /artifacts/manifest.json`. It must be the one dbt wrote for this database; for views none is needed.
- **A role that reads both.** The definitions of rowvioli are not needed, and `ROWVIOLI_TARGET_URL` is the only setting.

Where the mirrors are in another Postgres database and dbt reads them as foreign tables (`postgres_fdw`), the makers and the proof work, but not `--since`: a foreign table shows neither its key nor its change log. A warehouse other than Postgres cannot be asked.

## What moved it

With `--since` (a moment, or a time ago such as `7d`) the SQL is run over the base tables as they were after each publish since then, put together from the [change logs](target.md#history). A publish after which the row was another is shown, with its run and the changed rows that did it. Where one publish changed several rows, up to twenty are each tried on their own (`alone it gives …`), and those that changed nothing are left out. The time is that of the publish: when the mirror got the change, not when somebody made it at the source.

It uses the SQL of today for the past as well. So it says what the data did, not what a change of your SQL did.

How far back: as far as every change log below the row goes, and no further than `log_keep`, the last change of a key, or the moment a column came back in another type; a note says where it stopped, and why. At most the newest 200 publishes. A base table without a change log is taken as it is now, and a note names it.

This is not a way to read a table as of a moment; for that the [history view](target.md#history) is there.

## From another program

The same answers as a dict, from any DB-API connection to Postgres. The ADBC driver comes with rowvioli (`adbc_driver_postgresql.dbapi.connect(url, autocommit=True)`); psycopg, as here, you install yourself:

```python
import json, psycopg
from rowvioli.lineage import why, touches

manifest = json.load(open("target/manifest.json"))
with psycopg.connect(url) as connection:
    why(connection, "revenue", {"month": "2026-03-01", "country": "DE"}, since="7d", manifest=manifest)
    touches(connection, "raw_shop.orders", {"id": 23419}, manifest=manifest)
```

`why` returns:

| Key | Holds |
|---|---|
| `relation`, `where` | What was asked |
| `rows` | For each matching row: `row`, `proven`, and `made_of`, a list of `{"table", "count", "rows"}` with the key of every maker (of a table at most 100,000; the count has them all). `made_of` is `None` where a shape of SQL has no rule |
| `stored` | Only where the relation itself says otherwise: its rows |
| `changes` | Only with `since`, newest first: `at`, `before` and `after` (lists of rows), and `by`, a list of `{"table", "run", "count", "rows"}`. A changed row has `op` (`I`, `U`, `D`), `key`, `before`, `after`, and `alone` where several were tried: the rows its change gives by itself |
| `notes` | What the answer leaves out, as sentences |

One of `changes`:

```python
{"at": "2026-12-26T22:13:26.784570Z",
 "before": [{"month": "2026-03-01", "country": "DE", "total": Decimal("1041343.38"), "orders": 10437}],
 "after": [{"month": "2026-03-01", "country": "DE", "total": Decimal("1051058.78"), "orders": 10437}],
 "by": [{"table": "raw_shop.orders", "run": 29, "count": 1, "rows": [
     {"op": "U", "key": {"id": 23419}, "before": {"amount": Decimal("34.15")}, "after": {"amount": 9000}}]}]}
```

An update has only the columns that differ, an insert has no `before` and a delete no `after`.

`touches` returns `table`, `where`, `count` (the matching rows of the base table), `touches`, a list of `{"relation", "kind", "count", "rows"}` with at most ten rows each, and `notes`. `kind` is `model`, `test` or `view`. A test is there when the row is part of its failures, so one that passes is not; an ephemeral model is not listed itself, the models that use it are.

Numbers are `Decimal`, never floats. A row of a table without a primary key is named by `_table` and `_ctid`, where it lies now. `Unknown` is raised where a question cannot be answered; its message says what to do. The connection must be in no transaction: the question makes one of its own, read-only, and ends it. `--json` prints the same with decimals as text. `run` is the number of the row in `_rowvioli.runs`.

`makers(query, place)` is the rewriting alone: a sqlglot query in, one query per use of a table out, each with the column `makers.PLACE`. It knows no connection and nothing of rowvioli.

The functions need no rowvioli in the database: without it there are no change logs, so no `changes`, and everything else works.

## Rights

The role needs `SELECT` on the base tables, their `__log` and `__history`, and on a dbt table to compare it. With `SELECT` on `_rowvioli.tables` it sees `log_keep`; without, a note says so. The answer holds the keys of the makers and the values of changed rows, so show it only to who may read the mirrors.

## Limits

- **What has no rule**: `WITH RECURSIVE`, a base table with names for its columns (`orders o(a, b)`), two columns of one name, and a whole row as a value (`to_jsonb(o)`). The answer then has no makers and says why; the changes are found all the same. Models in Python have no SQL to follow, `ONLY` and `TABLESAMPLE` are refused, and snapshots of dbt count as base tables.
- **A partition** is not followed to its parent by `touches`; a note names the parent to ask about.
- **What is absent has no maker.** For `NOT EXISTS`, `NOT IN` and the right side of `EXCEPT` the reason is a row that is not there. The same holds for the empty side of an outer join, and for a row that would join a group, or come under a `LIMIT`, if another were not there. `--since` does find the run that added or removed it. Rarely the proof fails for it: a total over rows that `NOT EXISTS`, `NOT IN`, `EXCEPT` or `HAVING` thinned out may say `NOT proven`, as over the makers alone they are thinned out otherwise.
- **Windows.** `lag` and `lead` by one have the row and its neighbour as makers. Every other window function has the whole partition, so a running total is made of the rows after it too. Under `OFFSET` every row counts, as those before are skipped by counting them.
- **What is not the same twice.** SQL with `random()`, or `LIMIT` and `row_number()` over ties, may give another row over the makers, and is then not proven. `now()` is the moment of the question, also for the past.
- **Incremental models** of dbt need `dbt compile --full-refresh` first, so that the manifest has the SQL that builds the table whole. Without it the answer is that the SQL reads its own table, or, where it only looks back to a date, that the table says otherwise, with a note.
- **What dbt looked up while it compiled** is a constant in its SQL: the values of a pivot, the last date of a table. The rows they came from are no makers.
- **It costs what your SQL costs.** `why` runs it a few times, once more for each publish since `--since`, and for one that moved the row once more for each of up to twenty changed rows; `touches` once for each model and view above the table. On small tables below many models the rewriting takes longer than the SQL, seconds for some thirty layers. A `UNION` costs the square of its sides: 50 of them a second or two, 200 more than half a minute. Values that a `GROUP BY` or a `PARTITION BY` has are taken down to the base tables, also over a join on them, so one group out of many is quick ([measured](measurements.md)). A statement_timeout of the role holds: what it cuts off is left out with a note. Ctrl+C ends the question.
- **Postgres 14 or later**, SQL as Postgres writes it.
