"""The connector contract (decision 27): a module with `read(connection, table, options)` that returns an iterator
of Arrow batches, and optionally `read_changes(connection, table, options, column, since)`, the same for the rows whose
`column` is `since` or later or null (decision 61), `tables(connection)` for `rowvioli list`, `driver_version`, a string
recorded with every run, and `catalog` for a source without one of its own (decision 54): "data" where the columns are what the
data of one run hold, so that a column they lack is empty and never goes (file), or "definition" where they are what
the table names under `columns`, so that every change of them is the definition's (rest). Nothing is proven a rename
for either; without the entry the source has a catalog, as a database has. Connectors register as modules in the
entry point group `rowvioli.connectors` under their `type`; the shipped ones do the same. A connector whose source
gives rows as dicts makes its batches with `batch` (decision 65)."""
import importlib.metadata
from datetime import date, datetime, timezone
from decimal import Decimal
from importlib.metadata import entry_points
from pathlib import Path

import pyarrow as pa

from .definition import TABLE_ONLY

# the metadata of an Arrow field whose type the file brings itself (Parquet), not a catalog nor a pin: it can change
# from one file to the next, so a change of its family stops (decision 54)
OWN_TYPE = {b"rowvioli:own_type": b"true"}
# the metadata of a string field whose text the target casts to the type it names, such as numeric(10,2)[]
TYPE = b"rowvioli:type"
# the metadata of a timestamp field in which Arrow's largest timestamp stands for infinity, which the run sets back
INFINITY = {b"rowvioli:infinity": b"true"}
# the shipped connectors whose packages come with an extra of their name (pyproject.toml)
EXTRAS = ("file", "odbc", "rest")
# how to write a connector, for a person and for a coding agent, in the package so that it fits the version (decision 65)
SKILL = Path(__file__).parent / ".agents/skills/rowvioli-connector/SKILL.md"


def connector(type, where=""):
    """The connector module registered under `type`. Refuses if none is installed; `where` names the worker."""
    found = entry_points(group="rowvioli.connectors", name=type)
    if not found:
        installed = ", ".join(sorted({e.name for e in entry_points(group="rowvioli.connectors")}))
        raise SystemExit(f'connector "{type}" is not installed{where}; installed: {installed}'
                         + ("" if where else f"; {SKILL} shows how to write one"))
    entry = next(iter(found))
    try:
        return entry.load()
    except (ImportError, OSError) as e:  # a shipped connector without its extra, or without the library it loads
        extra = isinstance(e, ModuleNotFoundError) and entry.value in [f"rowvioli.connectors.{x}" for x in EXTRAS]
        raise SystemExit(f'connector "{type}" cannot be loaded{where}: {e}'
                         + (f'; pip install "rowvioli[{type}]" installs it' if extra else ""))


def known_options(type, table, options, known=()):
    """What a shipped connector does with an option it does not read: fails the run, naming the table, the
    option and the options it knows (decision 47). A connector of one's own decides for itself."""
    for name in options:
        if name in TABLE_ONLY and name not in known:
            raise Exception(f"{table}: {name} is a setting of rowvioli, which the apply of an older version stored as an "
                            "option of the connector: run rowvioli apply with this version")
        if name not in known:
            raise Exception(f"{table}: the option {name} is not one of the {type} connector's; it knows "
                            + (", ".join(known) or "no option"))


def version(package):
    """A shipped connector's `driver_version`: the package it reads with and its version, or none for a package
    installed without its metadata, which a run does not need."""
    try:
        return f"{package} {importlib.metadata.version(package)}"
    except importlib.metadata.PackageNotFoundError:
        return None


def batch(rows, schema, left_out=()):
    """The dicts `rows` as a batch of `schema`, or an exception that names the column and the row, never the value.
    Arrow's own from_pylist fills a field that is missing with null, makes 12 of 12.5 and drops a time zone, each
    without a word (decision 65). A null always passes; `left_out` names the fields the source leaves out of a row
    where they are empty. A field the schema does not name is ignored. Beside its own type a column takes text for a date, a timestamp (ISO 8601) and a
    decimal, and a whole number for a timestamp of seconds or milliseconds."""
    return pa.record_batch([column(rows, field, field.name in left_out) for field in schema], schema=schema)


def column(rows, field, left_out=False):
    values, take = [], taker(field.type)
    for n, row in enumerate(rows, 1):
        if field.name not in row and not left_out:
            raise Exception(f"column {field.name}: row {n} of the batch has no such field; if the source leaves it out "
                            "where it is empty, name it in left_out")
        value = row.get(field.name)
        try:
            values.append(None if value is None else take(value))
        except Exception:
            raise Exception(f"column {field.name}, row {n} of the batch: {article(value)} that {field.type} does not "
                            "take") from None
    try:
        array = pa.array(values, field.type)
        whole = array.to_pylist() == values if pa.types.is_nested(field.type) or pa.types.is_timestamp(field.type) \
            and not any(v.__class__ is int for v in values) else True
    except Exception:  # Arrow's message holds the value: a number too large, a decimal of more places
        whole = False
    if not whole:
        raise Exception(f"column {field.name}: a value of the batch does not fit {field.type}")
    return array


def article(value):
    name = type(value).__name__
    return f"{'an' if name[0] in 'aeiou' else 'a'} {name}"


def taker(type):
    """The function that gives a value as Arrow takes it whole for `type`, or raises."""
    def only(*classes):
        def take(value):
            if value.__class__ not in classes:  # exactly: a bool is an int, a datetime a date
                raise TypeError
            return value
        return take

    def moment(value):
        if value.__class__ is int and type.unit in ("s", "ms"):  # since 1970; of another unit it would be a guess
            return value
        value = datetime.fromisoformat(value) if value.__class__ is str else only(datetime)(value)
        if type.tz is None and value.tzinfo:
            raise ValueError("carries a zone")
        # shortcut: no zone means UTC, when sources differ add an option
        return value.replace(tzinfo=timezone.utc) if type.tz and not value.tzinfo else value
    of = pa.types
    if of.is_integer(type):
        return only(int)
    if of.is_floating(type):
        return only(float, int)
    if of.is_boolean(type):
        return only(bool)
    if of.is_string(type) or of.is_large_string(type):
        return only(str)
    if of.is_binary(type) or of.is_large_binary(type):
        return only(bytes)
    if of.is_date(type):
        return lambda value: date.fromisoformat(value) if value.__class__ is str else only(date)(value)
    if of.is_timestamp(type):
        return moment
    if of.is_decimal(type):  # a float by its shortest text, which is what JSON had
        return lambda value: Decimal(str(only(Decimal, int, str, float)(value)))
    return lambda value: value
