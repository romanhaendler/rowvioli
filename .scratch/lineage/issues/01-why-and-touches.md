# `why` and `touches`

Status: ready-for-human

**Model:** Opus

Built on branch `lineage` (decision 66, `docs/lineage.md`). Open to the owner before a release:

- Whether it stays an extra of rowvioli or becomes a package. `rowvioli.lineage.makers` knows nothing of rowvioli; `question` knows the change log's tables and `_rowvioli.tables`.
- The names of the commands, `why` and `touches`.

## Acceptance

- [x] Every shape in `SHAPES` proves its rows, leaves out no row that is needed, and gives the same answer backwards.
- [x] TPC-H and TPC-DS as views: no row unproven, two of 120 queries too slow for a limit of 20 seconds.
- [x] A real dbt project: views, tables, ephemeral and incremental models, singular and generic tests.
- [x] The same answer under other settings and for a role that may only read.
- [x] Nothing is written; the connection is left as it was.
