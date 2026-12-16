# Review D: the plan for changes of columns and keys (2026-12-16, on d8659b5)

Status: needs-triage

A reviewer's report, condensed. Reproduced by the reviewer on Postgres 16 unless said; leads until the
coordinating session verifies them.

## Findings

1. **The way out for a lost comment on `_op` can name a stale key, and following it stops the run again for
   ever** (defect). `record_columns` writes a `D` row for a column that left the record (the old name of a renamed
   column), which copies the old record's `note`; the `I` row of the new name carries the new keys text, at the
   same `_loaded_at`. `noted()` sorts by `_loaded_at DESC LIMIT 1`: the tie is arbitrary, and the old text names
   a column the change log no longer has, which `stretches()` rejects. Reproduced: key (id) to (id, town), town
   renamed to place by `renamed`, the comment dropped; the run asks for `"key": ["id", "town"]`, and with it the
   next run fails with the same reason. Way out: `AND _op <> 'D'` in `noted()`.
2. **`wider()` returns `numeric` for every family outside the numbers** (defect). `timestamptz(0)` against
   `timestamptz`, `time(0)`, `interval(0)`, `numeric(10,2)[]`: a mirror's column a person narrowed gets
   `ALTER ... TYPE numeric`, which Postgres refuses with 42804, withheld, in every run. Way out: outside the
   exact numbers the type without its modifier.
3. **A target name with `{` or `}` turns a stop's reason into a Python format error** (defect). `check` line 184
   (`way`) and `before_the_record` line 456 (`comment`) put the name into an f-string and then call `.format()`.
   `target_table = "t{0}"`: `cannot switch from manual field specification to automatic field numbering`.
4. **Each `alter()` leaves a savepoint; more than 64 gone columns in one run overflow the transaction's
   subtransaction cache** (performance; the overflow reproduced, the cost to other sessions a lead). Way out: one
   `ALTER TABLE ... DROP COLUMN a, DROP COLUMN b` for all gone columns, as the widening does per table;
   IN_THE_WAY takes a list already.
5. **`alter()`'s `SET LOCAL search_path = ''` and its second rollback are dead since 0.9.1** (simplification):
   every session pins `pg_catalog, pg_temp`, under which `pg_describe_object` names every object with its schema.
6. **A retired column's grant on the history view follows the name, its comment and default follow the values**
   (`carry_out` 1074 against 1075). From the source.
7. **`check` reads the same catalogue rows many times** (simplification): `_rowvioli.columns` three or four times
   (265 and 296 the same rows under one name `recorded`), `comments()` three times, COLUMNS of the change log
   once more at 171; `carry_out` calls `stretches()` twice where the second is computable. A cut that holds:
   read `said`, `keys` and the record once at the top; `logs = bool(key and log and log_columns)`; three parts
   with few inputs: the key's values in `_stage` (381 to 392), the retirements (269 to 293, pure), a person's
   object under the change log's or the view's name with the reserved names (163 to 183). The key plan (294 to
   342) and the comment stops (343 to 380) stay: they share eight values.

## Held up

Quoting end to end with hostile names (schema, table, columns, roles, PUBLIC, grant options, comments, JSON in
comments); two changes in one run (a stated rename with a widening of the same column, a change of key while the
old key column goes with a retirement and a rename, a type a person widened with a rename); the `closed` rows in
a run that changes the key; `misfits` and its recursion; `wider` for the exact numbers at its edges; `alter`'s
savepoints with the retry; the catalogue queries' columns from 14 to 19; the name lengths.

## Not covered

The paths for a target of 0.4.1 (`before_the_record`, the comment stops): read only. Postgres other than 16; on
18 and later NOT NULL constraints are catalogued, so DROPS_WITH may name one and the drop of NOT NULL after a
change of key may differ. A file or REST source. `prune`, `keys_and_cuts`. A mirror renamed by hand in
`record_columns`. `to_regclass` on a schema the role may not use.
