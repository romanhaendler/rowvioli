# The way of a table, from the source to the dashboard

Status: needs-info

An idea for an application of its own, not for rowvioli (decision 66): a page that shows for each table of the last layer what it is made of, back to the source system.

Everything it needs is there today:

| Part of the way | Read from |
|---|---|
| Source table to mirror, with age, status and reason | the view `_rowvioli.status`, which has the tables of the current definition; the source is its name there, as its address is encrypted |
| Mirror to the last layer, with SQL, descriptions and tests | dbt's `manifest.json`, which the job that runs dbt puts where the application can read it, right after `dbt build` |
| Last layer to dashboard | the exposures in the same manifest |

The two meet at the mirror's name, `schema.table` (`target_table` in the view).

`dbt docs` draws the graph already. What it lacks is the source system before the mirror, how fresh the data is now, and which load holds a table up.

**Later, perhaps:** the rows behind a single number. The code for that is on the branch `lineage` (`.scratch/lineage/spec.md` there) and answers with data, not text. Open before that: who may see which rows, and `issues/04` there.

**Open:** who reads the page, and what they ask it first.
