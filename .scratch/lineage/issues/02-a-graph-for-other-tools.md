# A graph for other tools

Status: needs-info

**Model:** Sonnet

Catalogues (Marquez, DataHub, OpenMetadata) read OpenLineage events: which dataset feeds which, by column. rowvioli could send one for each run: from the source table to the mirror, with the columns. dbt sends its own for what lies above, and the two meet at the mirror's name if both write it alike (`postgres://host:port` and `database.schema.table`).

What is worth it is that link from the source system to the mirror, which nobody else can give. It needs no event at run time: a command could print the graph from `_rowvioli.tables` and `_rowvioli.columns`.

**Question to the owner:** does one of the products read OpenLineage? Without a reader this is a format nobody checks.
