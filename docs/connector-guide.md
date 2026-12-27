# A connector of your own

For a source the shipped connectors do not read: the way from an empty directory to a mirrored table, the contract in full, and what holds where the driver or SDK comes under a vendor licence or the GPL (SQL Server, Informix, Oracle, SAP and the like).

**An HTTP API or a database with a Python driver** is best started from the skill that comes in the package, a page with a whole example that also a coding agent works from: [SKILL.md](../src/rowvioli/.agents/skills/rowvioli-connector/SKILL.md), whose place on your machine `rowvioli --help` prints. This page has the rest.

**Licensed software** follows [decision 38](decisions.md#38-rowvioli-ships-only-code-written-for-it-and-permissive-dependencies). For you it means: it never travels with rowvioli or with your connector. You install it on the machines that run it, and you accept its terms yourself. This is the project's rule and what the texts say, not legal advice.

## First question: is ODBC enough?

If the vendor offers an ODBC driver, you write no connector. Install the driver on every worker under the vendor's terms, then use `type = "odbc"`.

```sh
odbcinst -q -d                      # the ODBC drivers this machine has (unixODBC)
uv tool install "rowvioli[odbc]"
```

Start the definition with an empty tables block:

```toml
# sources/erp.toml
[erp]
type    = "odbc"
max_age = "1h"

[erp.connection]
string = "Driver={ODBC Driver 18 for SQL Server};Server=sqlsrv01;Database=erp;UID=reader;PWD=$ERP_PASSWORD"

[erp.tables]
```

Let rowvioli fill it, then load once:

```sh
export ROWVIOLI_TARGET_URL=postgresql://etl@pg01/dwh
export ERP_PASSWORD=...
rowvioli init
rowvioli key new
rowvioli list erp >> sources/erp.toml      # one line per table, with its primary key (here: from sources/, else from the target)
rowvioli apply sources/
ROWVIOLI_KEY_FILE=worker.key rowvioli run erp
rowvioli status
```

The commands were run with PostgreSQL behind the open psqlODBC driver. SQL Server and Informix are untested. Check these four things on your source before you rely on it:

- **Types.** After the first run, look at the target table (`\d raw_erp.customers` in psql). Decimals should arrive as `numeric`, dates as `date`, timestamps as `timestamp`. Look closely at SQL Server's `datetime2` and `datetimeoffset` and at Informix `DATETIME` and `MONEY`.
- **Unbounded text.** arrow-odbc needs a size limit for columns like `varchar(max)`; the connector allows 1 MiB per value, and a longer one fails the run. Neither is tested.
- **`list`.** It reads `INFORMATION_SCHEMA`. SQL Server has it, Informix does not. Without it, write the tables block by hand.
- **Error messages.** Apply once with a wrong password, run, and search the output of `run` and `status` for it. It should not be there: rowvioli removes `PWD=` and `Password=` from every reason, whatever the driver quotes. You see whether your driver quotes more than that.

## Otherwise: a package of your own

When there is no ODBC driver, or it is not good enough, the connector is a separate package. It lives outside this repo, under its own licence, and registers through an entry point.

The example below is the package the tests of this repo use, `tests/connector`, with the parts that only the tests need left out. A test checks that the two files shown here still match it. It reads no source and delivers one column `n`. Build it once from an empty directory, then put your SDK in place of the numbers.

```toml
# rowvioli-testing/pyproject.toml
[project]
name = "rowvioli-testing"
version = "0"
requires-python = ">=3.11"
dependencies = ["pyarrow"]

[project.entry-points."rowvioli.connectors"]
testing = "rowvioli_testing"

[build-system]
requires = ["uv_build>=0.8,<0.12"]
build-backend = "uv_build"
```

```python
# rowvioli-testing/src/rowvioli_testing/__init__.py
import pyarrow as pa


def read(connection, table, options):
    return batches(connection, options)


def batches(connection, options):
    yield pa.record_batch({"n": options.get("rows", [1, 2, 3])})
```

The name after `testing =` in the entry point is the `type` in the definition.

```toml
# sources/demo.toml
[demo]
type    = "testing"
max_age = "1h"

[demo.connection]
url = "testing://reader:$DEMO_PASSWORD@nowhere/demo"

[demo.tables]
numbers = { key = ["n"] }
```

Install it next to rowvioli, on every worker, and run:

```sh
uv tool install rowvioli --with ./rowvioli-testing
export ROWVIOLI_TARGET_URL=postgresql://etl@pg01/dwh
rowvioli init
rowvioli key new
DEMO_PASSWORD=secret rowvioli apply sources/
ROWVIOLI_KEY_FILE=worker.key rowvioli run
rowvioli status
```

**Beside a wheel that is installed already**, install the wheel again with the connector, by the same command: `uv tool install --reinstall ./rowvioli-0.1.0-py3-none-any.whl --with ./rowvioli-testing`. `uv tool install` replaces what a tool had, so name every `--with` the worker needs. With `pip`, `pip install ./rowvioli-testing` into the environment of the wheel does the same. Either way the connector is found by its entry point at the next start, and `rowvioli run` lists the installed types when one is missing. The status shows `demo numbers ok`, and `select * from raw_demo.numbers` in the target returns 1, 2, 3.

While you write it, `rowvioli read demo` is the short way: it reads the tables of the definition as a run does, needs no target and no key pair, and says what would arrive or what is wrong ([commands](commands.md)).

Now make it yours:

- **`batch(rows, schema, left_out=())`** from `rowvioli.contract` makes a batch where your source gives rows as dicts. Use it instead of Arrow's `from_pylist`, which fills a missing field with null and makes `12` of `12.5` without a word: `batch` raises, naming the column and the row, never the value ([what it takes](connectors.md#a-custom-connector-complete), decision 65). With a library that gives Arrow itself you do not need it.
- **`read(connection, table, options)`** gets the decrypted `[demo.connection]` block as a dict, the table name as written in the definition, and every other key of the table as an option. An option's name must not be within a letter or two of one of rowvioli's settings: `apply` refuses it as a typo. Open the connection in `read` and return a generator of Arrow batches, as above. A wrong password then fails at once, before the first batch. Refuse an option the connector does not read, as the shipped ones do: fail with the table, the option and the options you know.
- **Chunks and a fixed schema.** Yield batches of a bounded size, never the whole table. Name the schema (`pa.schema([...])`) from what the source reports for the table, never from the first rows, so types do not flip between runs. Yield at least one batch, an empty one with the schema when the source has no rows: a connector that yields nothing fails the run. Anything that is no `pyarrow.RecordBatch`, and a batch of another schema than the first, fails the run with `connector "demo" delivered a list, not an Arrow record batch, which the contract does not allow` (or `a batch of another schema than its first`). So does, for a table with a key, a batch with the keys of the one before it (`delivered 100 rows with the same keys twice in a row`): a source that ignores the page number would otherwise be read until `max_seconds`. An error your own code raises is the reason as it is, its first line, with a row's value hidden only in the forms [Secrets](#secrets) names; one of Python's or Arrow's for a value, a `ValueError` and its kin, is withheld whole (the same section): Arrow's `precision should be between 1 and 38` for a `decimal128(40, 2)` is a `ValueError` and reads `ValueError while reading the source (…)`, so check a type you build before you yield it, and raise your own words.
- **A type the driver cannot write.** The target's column types follow from the Arrow types ([connectors](connectors.md#types)). For a type Arrow has no form of, deliver the column as Arrow `string`s, the value's text as Postgres reads it, and name the type in the field's metadata: `pa.field("ip", pa.string(), metadata={"rowvioli:type": "inet"})`. The run casts the text to that type in the target, as the `postgres` connector does for `numeric(10,2)[]`, `inet` and ranges. A metadata value is text: `{"rowvioli:type": "inet"}`. The type's text is a name of letters, digits, underscores and spaces and an optional `[]` (`bit varying`, `int4range[]`), which the target reads as `to_regtype` does, so capitals fold to lower case as in an unquoted name (`INET` is `inet`), with a precision and scale only after `numeric` (`numeric(10,2)`), since another type's modifier cuts or rounds without an error (`varchar(5)`, `bit(3)`, `timestamp(0)`); the type must be one Postgres brings, a type of an extension, which lives in another schema, is refused: anything else fails the run, quoting the text given (`connector "demo" gives column ip the rowvioli:type "inet4", which the contract does not allow: the name of a type of the target, such as "numeric(10,2)" or "inet[]", for a column of text`). The text must be what Postgres writes for the type under `DateStyle` ISO, a date as `2020-04-03`, a `timestamptz` with its offset, since the target reads it by its own settings. A `numeric(p,s)` rounds a value of more decimals, as Postgres does. A text that does not cast fails the run naming the column and the type, not the value. A type without an equality (`json`, `point`, `xml`, and arrays of them) fails the run naming the column and quoting the type, since a run compares the rows with it: name `jsonb` for `json`, or `text`. Give only a type whose equality is identity and that has an ordering, or a change is missed and a table without a key cannot be compared. A timestamp's field may carry `rowvioli:infinity` with the value `true`, exactly (`false` is the same as none; any other value fails the run, quoting it, and so does the mark on a column that is no timestamp): in it Arrow's latest timestamp of microseconds, 2^63 − 1 (`294247-01-10 04:00:54.775807`), stands for `infinity`, which the driver cannot write, and the run sets it back before it compares; a value of that moment itself is then lost to `infinity`.
- **`tables(connection)`**, optional, makes `rowvioli list` work. It returns a dict from table name to its key columns, or `None` for a table without a key: `{"dbo.Customers": ["CustomerNo"], "dbo.Notes": None}`. The shipped `odbc` connector (`src/rowvioli/connectors/odbc.py`) is a complete example of both functions.
- **`read_changes(connection, table, options, column, since)`**, optional, for tables with `changed_at` ([Reading what changed](loading.md#reading-what-changed)): the same as `read`, but only the rows whose `column` is `since` or later, or null. `since` is a Python `date` or `datetime`, with a zone where the column has one. Deliver the same columns and types as `read` does; a few rows too many are harmless, one too few is a lost change. Without the function a table with `changed_at` fails its run and says so. The rows are not every row, so never call it from `read`.
- **The columns are the catalog.** A column your connector no longer delivers is a column that goes: for a table with a key and a change log the run takes it out of the mirror and keeps its values in the change log, and a type of another family is a column that goes and comes back. A rename is recognised where the data prove it. [Loading](loading.md#columns) says what a run does with each change.
- **`catalog`**, optional, a string at the module's top, for a source that has no catalog of its own. `catalog = "data"`, as the shipped `file` says: the columns are what the data of one run hold, so a column your connector does not deliver in a run is empty and never goes, a column whose Arrow field carries the metadata `rowvioli:own_type = true` has a type the data bring and stops when it changes its family (pin it under `columns`), and any other column of another family is a pin under `columns` taken out, by the definition. `catalog = "definition"`, as the shipped `rest` says: the columns are those the table names under `columns`, a dict of name and type, which your connector delivers all, empty where the data lack one; every change of them is recorded `by = definition`, and one taken out of `columns` goes. With either, nothing is proven a rename: the definition states it with `renamed`. A connector that says nothing has the rules of a database source; one that says anything else fails every run of its tables and names the value.
- **`driver_version`**, optional, a string at the module's top: the version of the library your connector reads with, for example `driver_version = "mylib 2.3.1"`, of one line and at most 200 characters (anything else fails the run). It is recorded with every run in `_rowvioli.runs`, with the version of rowvioli. When a run changes columns and these versions differ from those of the table's last successful run, or that run had none, the changes are recorded `by = reader`, with both versions in the note, so that a column another driver delivers differently is not taken for a change of the source. A connector that says nothing has none. The shipped connectors report the package they read with, as `<package> <version>`: `adbc-driver-postgresql` for `postgres`, `duckdb` for `file`, `httpx` for `rest` and `arrow-odbc` for `odbc`, which is not the ODBC driver the operator installed; the entry is empty when the package was installed without its metadata. All workers of a target run the same drivers, or a table's columns change with the worker that loads it ([operation](operation.md#the-target)).

## Where the licensed software lives

- **On the machine that runs it, installed by the operator.** Never in your package, its repo, or an image you pass on. Passing it on redistributes the vendor's files.
- **Your package has its own licence.** rowvioli's MIT covers rowvioli, not your package. Choose one that fits the library your package uses. A connector for a source whose SDK is under a vendor licence is looked at by a lawyer before it is published.
- **Your code is your own.** Write it from the vendor's public documentation. Do not copy or port another project's connector, whatever tool does the porting, and do not copy the vendor's examples or specification files into the repo. Name the product in plain words only, no logo.

## Testing it

Test against the vendor's developer edition, under terms you accept yourself. The acceptance is usually a setting: an environment variable such as `ACCEPT_EULA=Y` for a container, or a prompt in the installer. Whoever sets it accepts. On your own machine that is you. In CI the line sits in a workflow file, and none of the texts below says who accepts when someone else's push runs it. rowvioli's own tests therefore run only against free sources (`tests/odbc/run.sh` runs the `odbc` tests with psqlODBC in a container).

What was read on 2026-11-12:

- **Microsoft.** The SQL Server Developer edition and the ODBC driver are licensed to develop and test. Microsoft commits `ACCEPT_EULA=Y` in its own repositories. Publishing benchmark results of SQL Server needs Microsoft's written approval, so keep timings to yourself.
- **IBM.** The licence texts of the Informix Developer Edition and of the Client SDK with its ODBC driver could not be retrieved. Read them yourself before you test.

## Secrets

rowvioli removes every value of the connection from a failure reason before it stores or prints it: each text in the block as written, stripped of surrounding whitespace and as a driver quotes it inside quotes, and the password inside a URL or an ODBC string, as written and decoded. The status view and the output of `run` and `work` stay clean even when your SDK quotes the connection in its errors.

**A row's values in your errors.** The type of an exception decides what the reason shows, and that is the contract between your connector and the program:

- **Withheld whole**: a `ValueError`, an `ArithmeticError`, a library's `LookupError` and their kin (`int()`, `fromisoformat`, `strptime`, `ipaddress`, a decode, `json`, `ZoneInfo`), and Arrow's `ArrowInvalid` and `ArrowTypeError`, also where ADBC relays it with its traceback. Python and Arrow write such a message from the value they could not take, in words no list can know, so the reason names only the type, the step and the table: `ValueError while reading the source (public.orders): Python or Arrow write its message from a value they could not take, which may be a row's, so it is left out here; look in the source for a value its column's type cannot take, or, in a connector of one's own, raise the connector's own exception where no value is at fault (docs/connector-guide.md, "A row's values in your errors")`. This holds whatever caused it: `Parquet magic bytes not found` of a file that is no Parquet, a JSON decode error of an answer that is no JSON, Arrow's schema mismatch of a batch, a port out of range in a URL arrive withheld, unless your connector catches them and says its own words.
- **Shown**: an exception of your connector's own class that does not derive from `ValueError`, `ArithmeticError` or `LookupError`, a plain `Exception` or `RuntimeError`, and every other type (`OSError` with its path, `ImportError`, `TimeoutError`, `StopIteration`, `AssertionError`). Their words are yours, the author's (decision 54, item 8), so a mistake that is no value's fault reads as you wrote it. Catch the library's error and raise your own, with the step and what to change, never the library's text: `raise Exception(f"{table}: the option page_size must be a number") from None`. A `RuntimeError(f"... {e}")` that wraps a data error shows that error's value, as your words.
- A plain `KeyError` or `IndexError` is shown, since in a connector it is mostly a field's name (`KeyError: 'city'`). A `KeyError` that the connection or the table's options raised, where your code looked a key up in them that they lack, reads as a value missing from there (`the connection of source erp has no city`); one a row's dict raised is shown, `KeyError: 'city'`.

Of an error of your own, the first line, at most 1,000 characters of it, is the reason that reaches the status view, the answer of `run` and the output of `work`. rowvioli hides a value in it only in the forms it knows:

- in double quotes, last on the line after a colon (`invalid input syntax for type integer: "…"`) or before `is out of range`, as Postgres writes them;
- a text in double or single quotes that the line opens and does not close before its end or the cut, a value with a line break among them: `cannot parse 'Anna` of `cannot parse 'Anna\nMeier'` becomes `cannot parse '***'`.

Any other value in an error of your own stays readable: one without quotes (`cannot parse Anna as date`, `row 5: Anna`), and one in single quotes, and one in double quotes that closes on the line before its end (`cannot parse value 'Müller, Anna' as date`, a `"…"` in the middle of a line), since nothing tells it from a name (`relation "orders"`, `column "city"`). So never put a row's value into a message in another form: name the column and the row's number, not the value, and catch an error of a library that quotes values in its own words.

What rowvioli cannot clean is what your connector writes itself:

- Never print, log or write a connection value to a file.
- Print nothing on stdout. In a run it carries the answer to the worker.
- Stderr of a run is discarded, but `rowvioli list` shows it. Keep it free of connection values too.
