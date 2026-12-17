# Arrays of a Postgres source arrive as they are

Status: resolved (in 0.10.0; what is left stands in issues/)

Decided by the owner on 2026-12-16, for 0.10.0: whoever has a `numeric[]` in the source expects a `numeric[]`
in the mirror. The rule: the mirror has the source's type and value, or the run fails and says why.

## What is wrong today

Measured on 2026-12-16 by loading a table with arrays of twenty types through 0.9.3 (Postgres 16):

| Source | Mirror today |
|---|---|
| `numeric[]`, `numeric(10,2)[]` | `text[]`, `NaN` written `nan`; docs/connectors.md says otherwise |
| `money[]` | `text[]` (pinned by a test) |
| `{{1,2},{3,4}}`, any type | `{1,2,3,4}`, in a run that ends `ok` (a known limit) |
| `'[5:6]={7,8}'` | the run fails: `Array value with lower bound not in {0, 1} is not supported` |
| `timestamp[]` or `timestamptz[]` with `infinity` | the run fails, as for a single timestamp |

The driver reads an array as an Arrow list, which has neither dimensions nor bounds, and a `numeric` in it as a
string.

## The way

An array travels as the text Postgres writes for it and is made the array again in the target, the way a
`numeric` without precision travels since 0.9.3:

1. The `postgres` connector selects an array column as `col::text` (a `money[]` as `col::numeric[]::text`) and
   delivers a string column whose Arrow field says the Postgres type it is, in its metadata:
   `rowvioli:type` = `numeric(10,2)[]`.
2. `stage()` writes the strings and makes the column that type in the one `ALTER TABLE _stage` it already sends
   for `json` and for decimals of more than 38 digits: `ALTER col TYPE <type> USING col::<type>`.
3. From there on nothing changes: the diff compares arrays in the target, where two arrays of other dimensions
   or bounds are not equal.

The metadata is part of the contract (`contract.py`, docs/connector-guide.md): a connector may deliver a column
as text and name the Postgres type the target casts it to. The run checks the type's text against a pattern
before it reaches SQL (a name with an optional modifier and `[]`), as the `file` connector does for `columns`.

## Which type the mirror gets

The type the mirror has today, so that an existing mirror keeps its columns, but for the two that were wrong:

| Source's element | Mirror | Changed |
|---|---|---|
| `smallint`, `integer`, `bigint`, `real`, `double precision`, `boolean`, `date`, `time`, `timestamp`, `timestamptz`, `interval`, `uuid`, `bytea`, `jsonb` | the same, as an array, without a modifier (`timestamp(3)[]` is `timestamp[]`, as the driver made it) | no |
| `json` | `jsonb[]`, as staging made it | no |
| `text`, `varchar`, `char`, `name`, an enum | `text[]` | no |
| `numeric` | `numeric[]`, with the source's precision and scale where it has them (`numeric(10,2)[]`) | yes, was `text[]` |
| `money` | `numeric[]` | yes, was `text[]` |
| any other (`inet[]`, a range, a domain, `oid[]`) | as today | no |

The precision and scale of a `numeric(p,s)[]` are not in what the driver says of a column (it says `_numeric`
and no typmod): the connector reads them from the catalogue, `format_type(atttypid, atttypmod)` of the table's or
view's column.

## What a working set-up notices

- A mirror's `text[]` column of a `numeric[]` or `money[]` is of another family than `numeric[]`: with a change
  log it goes and comes back, its old values kept in the change log; without one the run stops and says how to
  drop it. As for every change of family (decision 54).
- A multi-dimensional array that arrived flattened is written again once, in its shape.
- An array with a lower bound other than 1, and an array of timestamps with `infinity`, load.
- `NaN` and `Infinity` of a numeric arrive, in an array and single.

## Measured

2026-12-16, by hand at the driver, Postgres 16 in Docker on a laptop under load from other work, 200,000 rows of
arrays of two or three elements, best of three, seconds for read, write and the cast together, the way through
text against the driver's lists:

| Array of | Lists | Text | |
|---|---|---|---|
| `integer` (3) | 0.33 | 0.27 | faster |
| `integer` (20) | 0.78 | 0.70 | faster |
| `text` | 0.44 | 0.37 | faster |
| `numeric(12,2)` | 0.62 | 0.43 | faster |
| `date`, `boolean` | 0.35, 0.43 | 0.31, 0.36 | faster |
| `double precision` | 0.37 | 0.56 | 1.5 times |
| `timestamptz` | 0.33 | 0.63 | 1.9 times |
| `uuid` | 0.33 | 0.59 | 1.8 times |
| `double precision` holding `1e300` | 0.37 | 2.2 | Postgres parses such a number slowly |

The cast in the target is what costs for floats, timestamps and uuids. It is paid by array columns only, and
buys that no array arrives in another shape.

Fidelity: arrays of 28 types with nulls, empty arrays, two dimensions, lower bounds, quotes, backslashes, braces
and commas in text, `NaN`, `Infinity`, a number of 45 digits, `infinity` in dates and timestamps, `24:00:00`,
4713 BC: read under `bytea_output = escape` and `TimeZone = America/New_York` with the connector's pins
(`DateStyle` ISO, `IntervalStyle` postgres, `extra_float_digits` 1), cast under `DateStyle = German, DMY`,
`IntervalStyle = sql_standard`, `TimeZone = Asia/Kolkata`, `extra_float_digits = 0`: every value equal, with
its dimensions. Scripts: not kept in the repository.

## Tests

- The table of twenty types of the measurement, as a test: types and values of the mirror equal the source,
  with nulls, an empty array, two dimensions and a lower bound; a second run changes nothing.
- `numeric(10,2)[]` keeps precision and scale; `NaN` and `Infinity` in a `numeric[]` arrive.
- A mirror with a `text[]` of 0.9.3 for a `numeric[]`: with a change log the column goes and comes back, without
  one the run stops with the way out.
- A flattened array of an older mirror is updated once.
- A connector of the test package delivers a text column with `rowvioli:type`; a type that is no type's text
  fails the run with a reason that names the connector and the column.
- The existing tests that pin `money[]` as `text[]` and the flattened array change with the behaviour.

## Not in this

- What the sections added below take in (a single numeric, a timestamp's infinity, the types the driver cannot
  name) was first left out here.
- Arrays from the `file` and `odbc` connectors are as before.

## Who implements

Opus: it changes the contract, the connector and staging together. After the packages of the review that touch
`load.py`, `connectors/postgres.py` and `reason.py`.

## Added on 2026-12-16: a single numeric goes the same way

The `postgres` connector reads a `numeric` as text already and casts it to an Arrow decimal (`_cast`, `FALLBACK`),
which is where `NaN`, `Infinity` and a value of more than 38 digits on a side fail. With `rowvioli:type` it delivers
the text as it is, named `numeric` or `numeric(p,s)`: those values arrive, `_cast`, `_decimal` and `FALLBACK` go, and
so does the trimming of trailing zeros in staging for it (a `1.50` of an unconstrained numeric arrives as `1.50`;
equal to the mirror's `1.5`, so no row is rewritten for it). The mirror's type is as before. Measured with a million
rows of 16 columns, two of them `numeric(12,2)` and one `integer[]`, read, write and the rewrite of `_stage`
together: lists and decimals 5.8 s, the array as text 5.2 s, the numerics as text too 5.0 s.
A `money` is read as `numeric` and goes with it.

## Added on 2026-12-16: a single timestamp's infinity arrives

Decided by the owner. Not through text: a million rows with two timestamp columns of five took 1.3 s as today and
3.5 s as text with the cast. Through a placeholder instead:

- The driver reads `infinity` of a `timestamp` and `timestamptz` as -9222425352054775809 (Postgres's largest number
  moved to Arrow's epoch, wrapped) and cannot write it; `-infinity` and a date's `infinity` it reads and writes
  right. It writes Arrow's largest timestamp, 2**63 - 1, as `294247-01-10 04:00:54.775807` (measured).
- The connector puts 2**63 - 1 in place of the wrapped value and marks the field (`rowvioli:infinity`); in a run
  that saw one, staging sets the columns marked back with one UPDATE of `_stage`
  (`SET c = 'infinity' WHERE c = '294247-01-10 04:00:54.775807'`), after the ingest and before anything reads
  `_stage`. A run that saw none sends nothing: the run counts while the batches pass.
- Exact or a failure: a source that holds `294247-01-10 04:00:54.775807` itself, or any later moment (the driver
  reads those wrapped too, and fails writing them today), fails the run with a reason that names the column, as
  infinity does today.
- A timestamp inside an array goes through text and needs none of this.

## Added on 2026-12-16: the types the driver cannot name, where it is safe

Decided by the owner ("there is time to do all of it"). A single value and an array of: `inet`, `cidr`, `macaddr`,
`macaddr8`, `bit`, `varbit` (with their length), `timetz`, `tsvector`, `tsquery`, `pg_lsn`, `xid8`, and the
ranges and multiranges Postgres brings (`int4range`, `int8range`, `numrange`, `tsrange`, `tstzrange`, `daterange`
and their multiranges) arrive with their type, through text and `rowvioli:type`. A fixed list in the connector, by
the type's name in `pg_catalog`: nothing a person created. Every other type the driver cannot name stays text, and
docs/connectors.md says why for each group below.

A working set-up notices: a mirror's `text` column of one of these is of another family and goes and comes back, or
stops the run without a change log, as for `numeric[]`. The changelog names the list.

Tests: the list as one table, single and as an array, types and values equal to the source, a second run changes
nothing, a table without a key too; an `xml`, a `box`, a `citext`, an enum and a domain stay text.

## What was measured for it

46 single types through text and back: each value exact. What stands against doing it for all of them:

- no equality at all, so the diff (`ROW(...) IS DISTINCT FROM ROW(...)`) cannot run: `xml`, `point`, `polygon`,
  `jsonpath`, `pg_snapshot` (and `json`, which is why it is staged as `jsonb`);
- an equality that is not identity, so a change would be missed: `box` and `circle` compare areas, `path` the number
  of points, `citext` ignores case;
- equality but no ordering or hashing, so a table without a key (`GROUP BY`) cannot run: `line`, `lseg`, `box`,
  `path`, `circle`;
- a type the target may not have: an enum, a domain, a type of an extension.

Safe are the built-in types with a default btree operator class whose equality is identity: `inet`, `cidr`,
`macaddr`, `macaddr8`, `bit`, `varbit`, `timetz`, `tsvector`, `tsquery`, `pg_lsn`, `xid8`, the ranges and
multiranges of built-in types.

## Validation of 2026-12-16: what held, and what this spec had wrong

Every assumption above was put to an experiment at the driver (Postgres 16, and 14 and 19 where said). Where a
line here contradicts a section above, this line holds.

Held:

- **An existing array column sees no change.** 27 array types, loaded as the driver's lists (today) and through
  text into the type the lists made: every value equal and of the same text, with the source in `Europe/Berlin`
  and `bytea_output = escape`, the target in `DateStyle = German, DMY`, `IntervalStyle = sql_standard`,
  `Asia/Kolkata`. Intervals of mixed sign, timestamps before Christ and with an offset of seconds (1800) among them.
  So the target needs no further pin for the cast, and the source none beyond `PINNED`.
- **Between versions.** 37 types, source 19 into target 14, 14 into 19, 16 into 19, 19 into 16: all equal.
- **A numeric as text is not slower**, measured with the connector's real path of today (text, Arrow's cast to a
  decimal, the driver's decimal) against text and the cast in the target, a million rows, median of four:
  four `numeric(p,s)` of seven columns 2.76 s against 2.47 s; one `numeric(12,2)` of eight columns 2.31 s
  against 2.42 s (the rewrite of `_stage` for one column: 4 % more); two unconstrained numerics of four columns
  2.72 s against 1.57 s.
- **The placeholder for infinity** gives the source's rows under `Asia/Kolkata` and `America/St_Johns`; compare
  with typed literals, `timestamp '294247-01-10 04:00:54.775807'` and `timestamptz '... 04:00:54.775807+00'`.
- **Equality is identity in the list of types**, searched with pairs of other spellings: the one pair equal with
  another text is `numrange '[1,2]'` and `'[1.0,2.00]'`, as for a numeric. Each type takes a primary key.
- **The modifier is in the catalogue**, for a view's column too (`format_type(atttypid, atttypmod)` by
  `$1::regclass`, names with a space and a point); a view's expression is a plain `numeric`.
- **A type's text can be checked** with `to_regtype`, null for what is none.

Wrong, and now so:

1. **Which columns are arrays.** Those whose type the driver names with a leading underscore. `int2vector` and
   `oidvector` are read as lists too, their text is no array's: they stay as they are.
2. **The mirror's type of an array** is the type the driver's list made, read off the list's Arrow type (the table
   under "Which type the mirror gets" lists them; an enum's and `name`'s and `"char"`'s array is `text[]`), but
   for `numeric` and `money`. So the rule needs no list of element types.
3. **`oid`.** The driver reads it as a signed 32-bit integer: `4000000000` arrives as `-294967296` today, single
   and in an array, in a run that ends `ok`. A single `oid` is read as `bigint` (an existing `integer` column keeps
   its type while the values fit, decision 54); an `oid[]` goes through text as `bigint[]`, which for an existing
   `integer[]` is another family.
4. **No modifier but a numeric's.** `bit(n)` and `varbit(n)` arrive as `bit varying`, `timetz(p)` as `timetz`:
   `bit` without a modifier is `bit(1)`, and a cast to it cuts without an error, so a widening to "the type without
   its modifier" must never meet it. A numeric's modifier the target of Postgres 14 cannot have (a negative scale,
   a scale above the precision) is left out, as `stage()` does today.
5. **A cast that fails names its column.** Postgres names neither column nor row (`value "4000000000" is out of
   range for type integer`, 22003, no column in the details), and the message holds a value: the run finds the
   column (each alone, under a savepoint) and says it with the type, the value withheld.
6. **A text column becomes the source's type in place** (decided by the owner on 2026-12-16; a package of its
   own, after the types). Decision 54 lets a column of another family go and come back only with a change log, so
   a table without a key, or with `log = false`, that holds a `numeric[]`, a `money[]`, an `oid[]` or one of the
   listed types would stop at its first run after the upgrade. Instead: a mirror's column of `text` or `text[]`
   whose staged type is of another family is made that type where every value of the mirror, and of the change
   log where there is one, casts to it, on the way a widening takes today (mirror and change log altered under the
   plan's lock, what depends on the column stops the run with its name, a step that may outlast `max_seconds` is
   said). Where a value does not cast, the rule is as before: the column goes and comes back, or the run stops.
   Tests: a mirror as 0.9.3 left it with a `numeric[]`, an `inet` and a range, with and without a change log, with
   and without a key: the run ends ok, the column has the source's type, its values are the source's, the change
   log's history of the column is not ended; a text column with one value that is none of the new type goes the
   old way. The changelog names the change of type under "Changed".

Not validated: a whole run of rowvioli through the new path (the tests of the implementation do that); a pooler
between rowvioli and the source; the space the rewrite of `_stage` takes for a table of many gigabytes (it holds
the table twice for a moment, as it does today for `json` and unconstrained numerics); Postgres 15, 17 and 18.
