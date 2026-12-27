# Why is this number what it is?

Status: ready-for-human

**Who implements:** Opus (the rules of the rewriting and what the proof may claim need judgement). Review: Opus.

## Problem

A number in a report is wrong, or merely different from yesterday's. The person asked opens the model, finds five more below it, and writes queries by hand until a suspicious row turns up. The lineage graphs that dbt and the catalogues draw answer another question: which table feeds which. They know neither the row nor the day.

rowvioli sits where the answer is: the mirrors, a change log of every row with the run that brought the change, and in the same database the views, or the tables dbt built from SQL that its `manifest.json` holds.

## Solution

One sentence carries it: **`git blame` for a number, and the answer proves itself.**

A row of a view or model has *makers*: the rows of the base tables it was made from. They are found by rewriting its SQL, and tested by running that SQL over the makers alone, which must give the row again. Three questions follow from the one relation:

1. **Of what?** `rowvioli why revenue month=2026-03-01 country=DE`: the makers.
2. **Since when, and by what?** The same with `--since 7d`: the publishes that changed the row, with the run and the changed rows of the source.
3. **Where else?** `rowvioli touches raw_shop.orders id=23419`: the makers read backwards.

dbt needs no plugin and no hook: the compiled SQL in `target/manifest.json` is enough. A test of dbt is SQL too, so `why <test>` leads from a red test to the rows of the source that make it red.

The answer is a dict. Commands print it; a product takes it from `rowvioli.lineage` in Python or from `--json`.

## Stories

- An analyst sees a sum jump and learns which order, which column, from what to what, in which run.
- A dbt test fails at night, and the job's log already holds the rows of the source (`rowvioli why <test> --json`).
- A customer was entered wrongly, or must be deleted: which published numbers were they in?
- A product shows "made of 10,437 orders" beside a number and lets the reader open them, without knowing SQL or dbt.
- An agent is asked why a number changed and has one command that answers with evidence.

## What was looked at

- **Theory**: Cui and Widom, *Tracing the lineage of view data in a warehousing environment* (2000), whose rules `makers` follows; Perm and GProM; ProvSQL, which carries provenance as an extension of Postgres.
- **Tools**: dbt, OpenLineage and the catalogues stop at tables and columns.
- **What is new here** is the combination: rows, their proof, and time, on an unchanged Postgres, asked afterwards.

## Out of scope

- A user interface.
- Reading a table as of a moment. The past is used only to explain a row; as a feature it is specified elsewhere and parked.
- Recording anything while dbt runs.
- Warehouses other than Postgres. `makers` is written with sqlglot and could follow, but the proof was made on Postgres only.

## Tickets

- `issues/01`: the makers, the past, the way back, the commands (built, for review)
- `issues/02`: a graph for other tools in the form of OpenLineage (wontfix)
- `issues/03`: the windows that still have a whole partition as makers (when somebody needs it)
- `issues/04`: what random queries still find (open)

## Where it stands

**Decided (2026-12-27):** not part of rowvioli. It reads the SQL of the layer above the mirrors, and that layer is dbt's. The code asks nothing of the rest of rowvioli and stays on the branch `lineage`, to become a package of its own, or part of an application that shows the rows behind a number, when somebody needs it. `--since` reads the mirrors' change logs, which rowvioli keeps writing.

Before others use it: who may see which rows, as an answer shows the values of the mirrors.
