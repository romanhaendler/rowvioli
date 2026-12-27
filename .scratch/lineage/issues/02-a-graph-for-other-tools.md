# A graph for other tools

Status: wontfix

**Decided (2026-12-27):** rowvioli ends at the mirror. Which table feeds which above it is in dbt's `manifest.json`, and the step before it, from the source's table to the mirror, in the view `_rowvioli.status`. A page or a catalogue that wants the whole way reads these two and joins them on the mirror's name.

What was found, should somebody ask for OpenLineage again (`tools/openlineage_unfinished.py` is the start of an export, never run):

- The specification has `JobEvent` and `DatasetEvent` for what did not run. Google's and Amazon's catalogues say they take only `RunEvent`, and OpenMetadata handles event types that only a `RunEvent` has. DataHub's code reads all three.
- A table of Postgres is named `postgres://{host}:{port}` and `{database}.{schema}.{table}`, by the host dbt uses too.
- The server of a source is part of its encrypted connection. Without a worker's key only the name of the source is known, which a catalogue has to be told to map.
