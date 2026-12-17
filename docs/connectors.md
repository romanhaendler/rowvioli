# Connectors

What a connector is, the four that ship with their options, licences, how to get one, a custom connector complete, and the column types in the target.

The contract is one function:

```python
def read(connection: dict, table: str, options: dict) -> Iterator[pyarrow.RecordBatch]:
    """Yield the rows of one table, chunk by chunk."""
```

| Goes in | Meaning | From |
|---|---|---|
| `connection` | where the source is and how to get in | the decrypted connection of the source |
| `table` | what to read there | the name in the definition |
| `options` | how to read, for example a separator or a page size | the definition, nothing secret |

Out come Arrow batches with a schema that stays the same, and nothing else. A connector never sees the target, a lock or another table. It has to keep two promises: deliver in chunks instead of all at once, and keep column types stable.

Besides `read`, a connector module may have three names at its top, all optional, which the [connector guide](connector-guide.md) explains in full:

- `tables(connection)`, a function that lists the tables of the source with their keys. Only `rowvioli list` uses it, run by a person on a machine that has the connector; the worker never calls it.
- `driver_version`, a string of one line and at most 200 characters: the version of the library the connector reads with, which every run records, so that columns another reader delivers are recorded `by = reader`. The shipped connectors report their package and its version, `duckdb 1.5.0`, and none when the package has no metadata. Anything else fails the run naming the connector.
- `catalog`, `"data"` or `"definition"`, for a source without a catalog of its own: its columns are what one run's data hold (`file`), or what the table names under `columns` (`rest`). Without it the source has a catalog, as a database has.

| Connector | Covers | Built on | Needed on the worker |
|---|---|---|---|
| `postgres` | PostgreSQL | ADBC | nothing |
| `odbc` | any ODBC source; tested against PostgreSQL only | arrow-odbc | an ODBC driver manager and the vendor's driver |
| `file` | CSV, Excel, Parquet, JSON | DuckDB | access to the files |
| `rest` | flat JSON objects over HTTP, page by page | Python generator | nothing |

`postgres` and `odbc` read the whole table and know no option; the connection of `postgres` has one field, `url`, a URL (`postgresql://...`) and not a keyword/value string (`host=... dbname=...`), which `apply`, `list` and a run refuse; `rest` knows `path`, `columns`, `page` and `rows`; `file` knows those of DuckDB's readers. An option a connector does not know fails the run, naming the table, the option and the options the connector knows (`public.customers: the option incremental is not one of the postgres connector's; it knows no option`), so `incremental = "updated"` is never taken for a load that is not incremental. A connector of your own decides for itself (decision 47).

**`odbc`** reads the whole table with `SELECT * FROM <table>`. The connection has one field, `string`, an ODBC connection string. The table name is dotted parts of letters, digits and underscores and is not quoted. The column types follow the driver's description of the columns. Every float is read as `double precision`: psqlODBC describes a `float8` with a precision of 17, its digits, which the reader takes for a single, and `0.1234567890123456` arrived as `0.12345679`, `1e300` as `Infinity`; a `real` arrives as `double precision` too, which holds each of its values but writes them with a double's digits, `3.14` as `3.140000104904175` (`r::numeric` in a view of the source keeps `3.14`); a mirror whose column is `real` from before keeps it while every value fits, and one that held a `float8` rounded is widened to `double precision` by the next run, with or without a change log, its values made right. A value the target's type cannot hold fails the run with a reason that names the column and the type, not the value (`public.t: column ts has a value its type in the target, timestamp without time zone, cannot hold (SQLSTATE 22008); cast it in a view of the source or change it there`). What psqlODBC itself delivers otherwise than the source holds, and the connector cannot tell from what arrives: a `bool` arrives as text (`1`, `0`) unless the connection string says `BoolsAsChar=0`; a `timestamptz` arrives as a `timestamp` in the session's time zone, the server's `TimeZone`, unless the connection string sets one (`ConnSettings=SET TIME ZONE 'UTC'`); with no setting that avoids it, a timestamp's `infinity` as `9999-12-31 23:59:59` and its `-infinity` as the year -9999, which the target refuses, a date before Christ as the same year after Christ and a timestamp before Christ a year early (4713 BC as 4714 BC, which the target refuses), and a date or timestamp beyond the year 9999 as another date. A date's `infinity` and `-infinity`, which psqlODBC gives as the text `0000-00-00` (as a date it was the day of the run), fail the run naming the column: the connector reads every date as its text, `yyyy-mm-dd` as ODBC writes it, and casts it back, so one that is no date stops (`public.t: column d has a date the driver gives as no date, as psqlODBC gives infinity and -infinity; cast it in a view of the source`). Read such columns through a view of the source that casts them (`CASE WHEN isfinite(d) THEN d END`, or `d::text`). Without the driver manager the connector fails and says to install `unixodbc` (libodbc). `rowvioli list` reads the tables and their primary keys from `INFORMATION_SCHEMA`, so a source without it needs its tables block written by hand. It is tested against PostgreSQL through the open psqlODBC driver; SQL Server and Informix are not tested, so check the types of decimals, dates, timestamps and unbounded text on them first. A text value longer than the size the driver reports for its column (psqlODBC: 8190 bytes for `text`, raised with `MaxLongVarcharSize=<bytes>` in the connection string) fails the run instead of being cut; for columns the driver reports as unbounded, such as `varchar(max)`, rowvioli allows 1 MiB per value (untested). The tests need a driver manager and the driver `PostgreSQL Unicode`; where there is none, they skip and name `tests/odbc/run.sh`, which runs them in a container.

**`file`** reads one file per table from the directory `path` of the connection, by extension: `.csv`, `.xlsx`, `.parquet`, and `.json`, `.jsonl` or `.ndjson` for JSON. A table is the file name as written in the definition, or a pattern with `*` or `?` such as `orders_*.csv`, which reads every matching file as one table; a file that lands later arrives on the next run. A pattern reads any number of files, 50 at a time; its files are one table with one key, so daily exports that repeat their ids fail with `a key combination of (...) occurs twice in the source`; each file's columns are checked first, a few milliseconds per file. An empty file fails and says so. A table by pattern mirrors what the directory holds now: files moved away take their rows with them, and a move of many meets the limit on deletions. A pattern needs `target_table`, and its files must be of one kind, or the run fails and names the file. The files may have different columns: a column one file lacks is empty in its rows, and a column no file has in this run is empty and, with a change log, does not go, also when the header lost it for good (dropping it from the mirror is the way to be rid of it, [Loading](loading.md#columns)); the same column with another type in two files fails the run and names the file. A column named under `columns` that no file has is empty too, after the files' own columns. Without a change log a column missing from all the files stops the run, as for any table ([Loading](loading.md#the-stops)). Every file, also each match of a pattern, must lie inside `path`: a name or a match that leaves it (`../x.csv`, an absolute path, a symbolic link) fails the run and names the table. A relative `path` is resolved against the worker's working directory, so under systemd or cron write it absolute or set `WorkingDirectory`. **In object storage** `path` is an address, `path = "s3://acme-exports/daily"`, with the values `key_id`, `secret`, `region` and `endpoint` (written with its scheme, such as `http://minio:9000`, and then addressed by path, as MinIO, R2 and Google's interface need); without a key DuckDB's credential chain finds the machine's role or environment. A run, and `list`, refuse any other value in such a connection, `key_id` without `secret` or the reverse, an `endpoint` without its scheme, and a `path` with another scheme (`gs://`), so that a slip never reads with the machine's credentials or as a directory. A table is a name or a pattern below the prefix, read with the same options, and `rowvioli list` lists the prefix; a `*` does not cross a `/`. The checks are those of a directory, by other means: a table with an empty part, `.`, `..` or a backslash is refused, an object must lie under `path` + `/`, and an empty object fails. Limits: tried against MinIO only, not S3, R2 or Google itself. A pattern costs a listing, a size per object and one request per object for its columns before the read, so a pattern of thousands of objects is slow where a directory is not. `region` and `endpoint` stay readable in reasons beside `path`, so an `endpoint` carries no credential, not in its path either; `key_id` and `secret` never show. DuckDB fetches its `httpfs` extension at the first read, which a worker without internet access needs brought along ([Package](package.md#dependencies), decision 56). Every option of the table except `columns` goes to DuckDB's reader as it is (`read_csv`, `read_xlsx`, `read_parquet`, `read_json`), so a European CSV is one option away:

```toml
"items.csv" = { key = ["item_no"], sep = ";", decimal_separator = ",", nullstr = "n/a",
                columns = { amount = "decimal(10,2)" } }
```

A CSV skips no line before its header unless `skip` says so. A CSV that splits into a single column fails unless `sep` is given, because that is how DuckDB reads a file whose lines have different numbers of fields; a file of one column needs `sep = ","`. A field with a quote that is never closed is read as text with the quote in it; `quote = '"'` makes such a file fail.

An Excel cell arrives as the text the file holds, and Excel holds a date as a number of days with a format: unnamed, a date arrives as `46023`, a date and time as `46023.12783564815` and `TRUE` as `1`. Name the column under `columns` and it arrives as such: `columns = { d = "date", ts = "timestamp", b = "bool" }`, a time to the millisecond, as Excel keeps it. This reads the 1900 date system, Excel's default; a workbook saved in the 1904 system (an option of older Excel for Mac) arrives 1462 days early. A number arrives as the file stores it: Excel keeps 15 significant digits, so a longer integer typed into Excel, or written by a library that stores it as a float (openpyxl: `1.234567890123457e+18`), is already rounded in the file; keep such numbers as text cells.

A JSON file holds objects, as an array or one per line. Each key becomes a column of type `jsonb` holding the value as written, nested objects and arrays too, so a type never changes between two runs; a number is read as a JSON number and is not kept as written: `10.50` arrives as `10.5` and `1E2` as `100.0`, and a change from `1.0` to `1` is no change; `columns` gives a column a DuckDB type, cast from the value's text (`columns = { id = "bigint", name = "text" }`). A number with a fraction passes through a 64-bit float, so beyond 15 to 17 significant digits it is rounded. An empty JSON file fails, since it names no column, and a string with `\u0000` fails without naming the column (a known limit).

An option the reader does not know fails the run. The options are those of DuckDB's `read_csv`, `read_xlsx`, `read_parquet` and `read_json`; for JSON, `maximum_depth` and `records` are fixed.

**`rest`** reads a JSON array of flat objects from `url` + `path`, or, with the option `rows`, from a field of the answer. The connection has `url` and optionally `token`, sent as a Bearer header. `path` is a path on the connection's host: it starts with `/`, and one that would lead the token elsewhere (`.evil.com/x`) fails the run and `apply`. A table needs `path` and `columns`, which names every column with a type: `text`, `int8`, `float8`, `bool`, `date`, `timestamp` or `timestamptz`. The mirror has the columns in the order `columns` names them. A field not named is left out, a missing field in some objects is null, and a named column that is absent from every object of an answer is empty, as an API that leaves out null fields means it. The columns named are the catalog: a column taken out of `columns` leaves the mirror and stays in the change log, and a type changed to another family goes and comes back, both by the definition (a table without a change log stops and says how to drop the column). A renamed field is a new column unless the table says `renamed`. A field that is present with `null` stays a null. A value that is not of its column's type fails the run, naming the column and the type and never the value: `readings: column temp is not float8 in every row; change the value at the source, or its type under columns`. The connector sets no timeout; `max_seconds` bounds the run. With `page = "page"` that query parameter counts from 1 and the connector asks until a page comes back empty, and fails the run if a page repeats the one before; without `page` there is one request. The pages of one read share a connection, and a cookie a page sets is sent with the next. `rows` names the field that holds the array, one name or several joined by dots (`data`, `result.items`); without it the answer itself is the array. Paging ends when the array in the field is empty. An answer without the field, or with something else than an array of flat objects there, fails the run and names `rows`. An empty first page publishes an empty table. A `timestamptz` without a zone is read as UTC. For other paging or headers, write a [custom connector](#a-custom-connector-complete).

## Licences

rowvioli ships only code written for it and dependencies under a permissive licence; everything under another licence is installed by the operator or lives in a separate package. Three consequences follow for you:

- A connector's code is written from the source's public documentation, never taken from another project.
- Vendor drivers, SDKs and specification files are not in the package. You install them under the vendor's licence and accept its terms yourself; rowvioli accepts none for you. For `odbc` that is the ODBC driver.
- A connector that needs a GPL library or a vendor SDK is a separate package with its own licence.

The reasons are in decision 38. It is the project's rule, not legal advice. For a source whose driver or SDK is under a vendor licence, [docs/connector-guide.md](connector-guide.md) walks you through it.

## Two ways to get a connector

| Way | Set-up | In the definition | Meant for |
|---|---|---|---|
| Shipped | `pip install rowvioli[odbc]` (extras: `file`, `odbc`, `rest`) | `type = "odbc"` | The connectors in the table above. The core stays small, heavy dependencies come only on request. |
| Separate package | `pip install rowvioli-weather` | `type = "weather"` | Everything else. The package registers through an entry point. |

Installing connectors on the workers is the operator's task. A shipped connector whose extra is missing fails the run, and `rowvioli list`, with the extra to install: `connector "file" cannot be loaded on worker etl-02:4711: No module named 'duckdb'; pip install "rowvioli[file]" installs it`.

## A custom connector, complete

```python
# rowvioli_weather.py
import httpx
import pyarrow as pa

SCHEMA = pa.schema([("station", pa.string()),
                    ("time", pa.timestamp("s", tz="UTC")),  # the API sends seconds since 1970
                    ("temp", pa.float64())])

def read(connection, table, options):
    if not options["path"].startswith("/"):  # the token goes to the connection's host only
        raise Exception(f"{table}: the option path must start with /")
    with httpx.Client(base_url=connection["url"], timeout=None,  # max_seconds bounds the run
                      headers={"Authorization": "Bearer " + connection["token"]}) as client:
        page = 1
        while rows := client.get(options["path"], params={"page": page}).json():
            yield pa.RecordBatch.from_pylist(rows, schema=SCHEMA)
            page += 1
    if page == 1:  # an empty table still needs its columns
        yield pa.RecordBatch.from_pylist([], schema=SCHEMA)
```

```toml
# pyproject.toml of the connector package
[project.entry-points."rowvioli.connectors"]
weather = "rowvioli_weather"
```

```toml
# sources/weather.toml
[weather]
type    = "weather"
max_age = "1h"

[weather.connection]
url   = "https://api.example.org"
token = "$WEATHER_TOKEN"

[weather.tables]
readings = { key = ["station", "time"], path = "/v1/readings" }
```

The shipped `rest` connector does the same without code for the simple case. The columns are then named in the definition:

```toml
[weather.tables.readings]
key     = ["station", "time"]
path    = "/v1/readings"
columns = { station = "text", time = "timestamptz", temp = "float8" }
```

A connector that needs licensed software, worked through from an empty directory to a mirrored table: [docs/connector-guide.md](connector-guide.md).

## Types

The column types in the target follow from the Arrow schema the connector delivers.

- **Arrow only.** A connector names its schema. Types are never guessed from the first rows, so they cannot flip between two runs.
- **Files.** The `file` connector delivers every CSV and Excel column as text and every JSON column as `jsonb`, except those the option `columns` names with a DuckDB type, for example `columns = { amount = "decimal(10,2)" }`. Parquet keeps its own types, but a struct or a map, also in a list, and a list of lists arrive as `jsonb`, as a nested value of a JSON file does: the driver writes no such type into the target. A Parquet decimal of more than 38 digits, which DuckDB reads as a rounded double, fails the run and names the file and the column (`big.parquet: column amount is a decimal of 40 digits, more than the 38 DuckDB reads exactly; write it into the file as text or as a decimal of at most 38 digits`). Giving a column a type after the first load is a change of type: with a change log the column goes and comes back, and its old values stay in the change log; without one the run stops and says how to drop the column ([Loading](loading.md#columns)). So does taking a pin out of a CSV, Excel or JSON column, which goes back to `text` or `jsonb`. A value that the type under `columns` does not take fails the run with a reason that names the file, the column and the type, not the value. DuckDB hands a `hugeint` to the target as a decimal of 38 digits, so one of 39 fails the run and names the column, and `uhugeint`, which it would hand over wrapped, is refused under `columns`: `hugeint` takes its values up to 2^127 − 1, `text` all of them.
- **Decimals keep their precision and scale.** An Arrow `decimal128(p,s)` arrives as `numeric(p,s)`, from every connector, when its scale is between 0 and its precision (others need Postgres 15 and arrive as `numeric`), so a `numeric(12,2)` `137.00` stays `137.00`, and DuckDB's `decimal(10,2)` is `numeric(10,2)`. The `postgres` connector delivers a `numeric` as the text Postgres writes and names its type (`rowvioli:type`, [connector guide](connector-guide.md)): it arrives with the source's precision and scale, whatever its digits (`numeric(50,5)`), or as `numeric` where the source has none or a scale below 0 or above the precision; its value arrives as the source has it, `NaN`, `Infinity`, any number of digits and trailing zeros (`1.10` stays `1.10`). A mirror of before whose column is plain `numeric` keeps it, and its values without trailing zeros: Postgres counts `1.1` and `1.10` equal, so no row is written again for them. Another connector's `decimal256` arrives as `numeric` without its trailing zeros.
- **An existing column keeps its type.** A column whose type in the mirror differs from the source's only in precision or scale, `numeric(10,2)` where the source has `numeric`, takes the values that fit and keeps its type; on the first value that does not fit, mirror and change log are widened to the type that holds both, as for any type of the same family ([Loading](loading.md#columns)). A mirror made by 0.1.0 therefore keeps loading with its `numeric` columns. A table without a change log is widened too; only a type of another family needs a change log.
- **The `postgres` connector carries a type as the source has it, or as text.** `money` arrives as `numeric`: its meaning hangs on the source database's `lc_monetary`, which gives its digits after the point and its written form, while a `numeric` is the same in every database (the driver would deliver cents). `oid` arrives as `bigint`, since the driver reads it as a signed 32-bit integer (`4000000000` arrived as `-294967296`). `inet`, `cidr`, `macaddr`, `macaddr8`, `bit` and `varbit` (both as `bit varying`, without the length: a cast to `bit` without one, which is `bit(1)`, would cut), `timetz` (without its precision), `tsvector`, `tsquery`, `pg_lsn`, `xid8`, and the ranges and multiranges Postgres brings (`int4range`, `int8range`, `numrange`, `tsrange`, `tstzrange`, `daterange`, `int4multirange` and the others) arrive with their type, through their text, which the driver cannot read. Every other type the driver cannot read arrives as text, because a mirror of it could not be compared, or not rightly: `xml`, `point`, `polygon`, `jsonpath` and `pg_snapshot` have no equality, so the diff cannot run; `box` and `circle` compare their areas, `path` its number of points and `citext` ignores case, so a change would be missed; `line`, `lseg`, `box`, `path` and `circle` have no ordering, so a table without a key cannot be compared; and an enum, a composite type (a row type, `CREATE TYPE ... AS (...)`, also as an array) or an extension's type may not exist in the target. `bytea`, `uuid`, numbers, dates, timestamps and intervals arrive with their own type, an enum as `text`. A domain arrives as its base type would, with the domain's modifier (a domain over `numeric(10,2)` as `numeric(10,2)`, one over `inet` as `inet`), also a domain over a domain, an array of a domain and a domain over an array, with its dimensions; a domain over an enum or an extension's type as text. Up to 0.10.0 an array of a domain over `numeric` arrived as `text[]`, flattened, one over `inet` as one text value, a single domain over `inet` as text and one over `numeric(p,s)` as `numeric`: a mirror of before takes the base type in place, as below, a `numeric` column stays.
- **An array arrives as the source has it**, from the `postgres` connector: with its dimensions, its lower bounds (`'[0:1]={7,8}'`), its nulls, empty, and in the type the driver made of it before 0.10.0, so that a mirror of before keeps its column: `timestamp(3)[]` as `timestamp[]`, `varchar(5)[]`, `name[]` and an enum's array as `text[]`, `json[]` as `jsonb[]`. But `numeric[]` arrives as `numeric[]`, with the source's precision and scale (`numeric(10,2)[]`), `money[]` as `numeric[]` and `oid[]` as `bigint[]`, and an array of the types above that arrive through text as an array of that type (`inet[]`, `int4range[]`). An array of a type that arrives as text (`xml[]`) arrives as one text value. The connector reads an array as its text, which the target casts back. A mirror of before 0.10.0, whose column of one of these types is `text` or `text[]`, has the column altered to the source's type by its first run, with and without a change log, and keeps its history, where the type is one whose text reads the same under any setting (`numeric`, `inet` and the others above; a range over dates or timestamps where every moment in its text is ISO, as 0.9.1 to 0.9.3 wrote it) and every value of mirror and change log casts to it unchanged; so does its `integer[]` of an `oid[]`, which becomes `bigint[]`; otherwise the column goes and comes back, or the run stops without a change log ([Loading](loading.md#columns)). A `regproc[]` arrives as the `integer[]` of its oids the driver reads, as before 0.10.0, and a single `regproc` as the `integer` of its oid; a `regclass`, `regtype`, `xid`, `cid` and `tid` arrive as their text (`pg_class`, `integer`, `4000000000`, `7`, `(3,4)`), and an array of them as one text value.
- **A `timestamp` or `timestamptz` of `infinity` arrives**, single and in an array, as `-infinity` and a date's `infinity` do. The driver reads `infinity` but cannot write it into the target, so the connector writes Arrow's latest moment, `294247-01-10 04:00:54.775807`, in its place, and the run sets it back to `infinity` before it compares. A source that holds that moment, or a later one, which the driver cannot read, fails the run (`public.events: column ts has a moment of 294247-01-10 04:00:54.775807 UTC or later, which the driver cannot read; cast it in a view of the source`).
- **`json` arrives as `jsonb`**, from every connector. The staging step turns it into `jsonb`, because the driver cannot write `jsonb` and `json` has no equality, so a table with it could not be compared on its second run. A mirror that has a `json` column from before goes and comes back as `jsonb` with the first run, when it has a change log; without one the run stops and says how to drop the column ([Loading](loading.md#the-stops)).
- **The `postgres` connector's session does not take the source's settings.** It pins `DateStyle` to ISO output (the order of input stays the role's), `IntervalStyle = 'postgres'`, `extra_float_digits = 1`, `standard_conforming_strings = on` and `quote_all_identifiers = off` (a startup option, which a URL with `options` of its own or a pooler that refuses it goes without), so that a setting on the source's server, database or role changes neither a column's type, the text of a range, nor what `rowvioli list` shows. `TimeZone` is left as the source role's, since a view may compute with it (`ts AT TIME ZONE`); a change of the source role's `TimeZone` rewrites columns of range types over `timestamptz` once.
- **Text is read and written as UTF8**, whatever the encoding of the source's or the target's database: the `postgres` connector's session and the target's ask for it. A text the target's encoding has no character for (`Ω` in a `LATIN1` target) fails the run with `SQLSTATE 22P05`, without the value. Through `odbc` the driver converts: psqlODBC delivers the text of a `LATIN1` database right (seen, not in a test). A file's text is read as UTF-8, which Parquet and Excel always are: a CSV in another encoding fails with `orders.csv: the file is not UTF-8; give its encoding to the table, such as encoding = "latin-1"` and loads with DuckDB's option `encoding` (`encoding = "latin-1"`); a JSON file in another encoding fails with `Malformed JSON ... invalid UTF-8 encoding in string` and must be converted to UTF-8, since DuckDB's JSON reader has no such option.
- **A NUL byte in a text value is removed**, for every connector, because Postgres cannot store it. Only top-level text columns are cleaned, not text inside a list or struct and not a `\u0000` escape inside a JSON value: those still fail the run (decision 51).
- **An unsigned integer arrives whole**, from every connector: a `uint8` as `smallint`, a `uint16` as `integer`, a `uint32` as `bigint` and a `uint64` as `numeric(20,0)`, since the driver would write it as `bigint` and wrap one above 2^63 − 1 to a negative number. A mirror whose column is `bigint` from before keeps it until a value does not fit.
- **A time finer than a microsecond fails the run**, from every connector, since the target holds microseconds and the driver would cut it: a timestamp or time of nanoseconds loads while every value is whole microseconds, and otherwise the reason names the column and the way out, for a file a type under `columns` (`columns = { t = "timestamp" }`, which DuckDB rounds to microseconds), for another connector a view of the source that cuts it. An interval's nanoseconds are still cut.
- **The driver decides the other types in the target.** ADBC creates the staging table and the mirror takes its types. `varchar(n)` arrives as `text`, and an existing `varchar(n)` column in a target table is of another family: with a change log it goes and comes back as `text`, without one the run stops. A run sees types only as the driver shows them, so a change from `text` to `varchar(20)` passes unseen. This is the price of one driver (decisions 28 and 49).
