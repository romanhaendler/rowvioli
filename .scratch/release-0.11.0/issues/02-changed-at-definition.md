# `changed_at` in the definition and schema version 9

Status: ready-for-agent
Blocked by: -

`changed_at` is a table's setting, a column name; refused without a key and at the source. Version 9 adds
`tables.changed_at`, `tables.whole_at`, `runs.read_from`; the status view's progress compares a run with the last one of
its kind. `apply` forgets `whole_at` as the spec says.
