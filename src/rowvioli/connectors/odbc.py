"""The odbc connector: expects `string`, an ODBC connection string, and knows no option; reads the whole table through arrow-odbc as a
stream of batches whose schema follows the driver's column descriptions. The driver is installed by the operator."""
import re
from datetime import datetime

import pyarrow as pa
import pyarrow.compute as pc

try:
    import arrow_odbc
except OSError as e:  # no driver manager: arrow-odbc's own message is a dlopen path
    raise ImportError("the ODBC driver manager is missing; install unixodbc (libodbc)") from e

from ..contract import known_options, version

# the reader's version, so that columns another one delivers are recorded as by = reader (decision 54); the ODBC
# driver the operator installed is not in it
driver_version = version("arrow-odbc")

# not quoted, since quoting differs between sources, and a plain name needs none on any of them
PLAIN = re.compile(r"\w+(\.\w+)*")


def read_changes(connection, table, options, column, since):
    """`since` in ODBC's own notation, which every driver translates, cut to the second, which only reads more. A
    moment with a zone in UTC, as arrow-odbc delivers one. The name is not quoted, as the table's is not."""
    if not re.fullmatch(r"\w+", column):
        raise Exception(f"{table}: the odbc connector reads what changed by a column whose name is letters, digits and "
                        f"underscores, not {column}: name it so in a view of the source")
    moment = f"{{ts '{since:%Y-%m-%d %H:%M:%S}'}}" if isinstance(since, datetime) else f"{{d '{since}'}}"
    try:
        return read(connection, table, options, f" WHERE {column} >= {moment} OR {column} IS NULL")
    except arrow_odbc.Error as e:  # a name that works only in quotes: the whole read, which names none, takes it
        state = re.search(r"\bState: (42\w{3}|HY000), Native error: ", str(e))
        if not state:
            raise
        raise Exception(f"{table}: the source refused to read what changed by {column}, the table's changed_at "
                        f"(SQLSTATE {state[1]}). Its name goes there without quotes: one that is a reserved word, or "
                        "that needs quotes for its capitals, takes another name in a view of the source") from None


def read(connection, table, options, where=""):
    known_options("odbc", table, options)
    if not PLAIN.fullmatch(table):
        raise Exception(f"{table}: an odbc table name is dotted parts of letters, digits and underscores")
    # shortcut: 1 MiB per text or binary value, a longer one fails the run; when sources hold more, add an option
    reader = arrow_odbc.read_arrow_batches_from_odbc(
        "SELECT * FROM " + table + where, connection["string"], max_bytes_per_batch=16 * 2**20, max_text_size=2**20,
        max_binary_size=2**20, map_schema=read_as).into_pyarrow_record_batch_reader()
    back = {i: pa.type_for_alias(f.metadata[AS].decode())
            for i, f in enumerate(reader.schema) if AS in (f.metadata or {})}
    schema = pa.schema([f.with_type(back[i]).remove_metadata() if i in back else f
                        for i, f in enumerate(reader.schema)])

    def rows():
        try:
            yield from reader
        except Exception as e:
            raise without_value(e, table, [f.name for f in schema if pa.types.is_time(f.type)]) from None

    def batches():
        for b in rows():
            yield pa.record_batch([cast(table, c, back[i], f.name) if i in back else c
                                   for i, (c, f) in enumerate(zip(b.columns, schema))], schema=schema)
    return pa.RecordBatchReader.from_batches(schema, batches())


# the mark of a column read as another type, with the type read() casts it back to
AS = b"rowvioli:as"
# an integer is read a size wider, as the driver writes it: a driver describes an unsigned one as signed (psqlODBC an
# oid, MariaDB's its unsigned smallint to bigint), or by the declared type (sqliteodbc an int that holds 64 bits, a
# tinyint 200), which arrow-odbc wrapped
WIDER = {pa.int8(): pa.int16(), pa.int16(): pa.int32(), pa.int32(): pa.int64(), pa.int64(): pa.decimal128(20, 0)}


def read_as(schema):
    """Every float read as a double. arrow-odbc takes a float of a precision up to 24 for a single, and psqlODBC
    describes float8 with 17, its digits, so 1e300 arrived as Infinity; a double holds every single too, and the
    schema says nothing more that would tell them apart. Every date and time read as its text, as ODBC writes it:
    psqlODBC gives a date's infinity and -infinity as 0000-00-00, which arrived as a date struct of the day of the
    run (ticket 17), and Postgres' 24:00:00 and MariaDB's -01:00:00 arrived as 00:00:00. Every timestamp at least in
    microseconds, and a fixed binary as one of any length: sqliteodbc describes a datetime with no fraction and gives
    one, and MariaDB's driver a bit(8) as 8 bytes and gives one, which stopped arrow-odbc."""
    def field(f):
        if pa.types.is_float32(f.type):
            return f.with_type(pa.float64())
        if pa.types.is_timestamp(f.type) and f.type.unit in ("s", "ms"):
            return f.with_type(pa.timestamp("us"))
        if pa.types.is_fixed_size_binary(f.type):
            return f.with_type(pa.binary())
        if pa.types.is_time(f.type):  # the finest unit stays, the coarser ones become the target's, microseconds
            return f.with_type(pa.string()).with_metadata({AS: "time64[ns]" if f.type.unit == "ns" else "time64[us]"})
        if pa.types.is_date32(f.type) or f.type in WIDER:
            return f.with_type(WIDER.get(f.type, pa.string())).with_metadata({AS: str(f.type)})
        return f
    return pa.schema([field(f) for f in schema])


def cast(table, column, to, name):
    """A column read as another type, as its own; one with a value that type cannot hold fails naming the column,
    never the value."""
    try:
        if pa.types.is_time(to):  # Arrow casts text to a timestamp, of a time within a day only, not to a time
            column = pc.binary_join_element_wise("1970-01-01 ", column, "").cast(pa.timestamp("ns"))
        return column.cast(to)
    except pa.ArrowInvalid:
        raise Exception(f"{table}: column {name} " + (
            "has a date the driver gives as no date, as psqlODBC gives infinity and -infinity; cast it in a view of "
            "the source" if pa.types.is_date(to) else "has a time the type time cannot hold, as a negative one or "
            "one of 24 hours and more; cast it in a view of the source" if pa.types.is_time(to) else "has an integer "
            "beyond the type the driver describes, as an unsigned one it describes as signed; cast it to a wider type "
            "in a view of the source")) from None


def without_value(e, table, times=()):
    """Decision 54, item 8: a driver's record says its SQLSTATE, which decides in the reason; arrow-odbc's own text of
    a value it cannot hold in Arrow ends in the value (`Timestamp is not representable in arrow: 9999-12-31 ...`,
    `Lossy representation of value: ...`), so only what comes before it stays, with the table. Its text of a value
    longer than the buffer, which ends in the length, gets the way out, also for the `times` read as text: arrow-odbc
    sizes the buffer of one by the precision the driver gives in SQLColAttribute, which no option changes, and
    MariaDB's driver and sqliteodbc give 0 for a time with a fraction, which then does not fit."""
    if re.search(r"\bState: [^,]{5}, Native error: ", str(e)):
        return e
    first = re.sub(r"^External error: ", "", str(e).split("\n")[0])  # Arrow's word for an error of the stream
    longer = "too large to be written into the allocated buffer" in first
    return Exception(f"{table}: {first.split(': ')[0].strip()}" + (
        "; a value is longer than the driver describes its column or than 1 MiB, leave it out or cut it in a view of "
        "the source; for psqlODBC, remove ByteaAsLongVarBinary=0 from the connection string where it is set, under "
        "which it describes a bytea as 255 bytes" if longer else "") + (
        "; a time with a fraction is one where the driver describes the column without one, as MariaDB's and "
        f"sqliteodbc do: cast {', '.join(times)} to text there" if longer and times else ""))


def tables(connection):
    """Every base table as `schema.table`, with its primary key in key order or None, from INFORMATION_SCHEMA."""
    conn = arrow_odbc.connect(connection["string"])
    try:
        reader = conn.read_arrow_batches("""
            SELECT t.TABLE_SCHEMA, t.TABLE_NAME, k.COLUMN_NAME
              FROM INFORMATION_SCHEMA.TABLES t
              LEFT JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS c
                ON c.TABLE_SCHEMA = t.TABLE_SCHEMA AND c.TABLE_NAME = t.TABLE_NAME AND c.CONSTRAINT_TYPE = 'PRIMARY KEY'
              LEFT JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE k ON k.TABLE_SCHEMA = c.TABLE_SCHEMA
               AND k.TABLE_NAME = c.TABLE_NAME AND k.CONSTRAINT_NAME = c.CONSTRAINT_NAME
             WHERE t.TABLE_TYPE = 'BASE TABLE'
               AND UPPER(t.TABLE_SCHEMA) NOT IN ('INFORMATION_SCHEMA', 'PG_CATALOG', 'SYS')
             ORDER BY k.ORDINAL_POSITION""")
    except arrow_odbc.Error as e:
        raise Exception(f"the tables could not be read from INFORMATION_SCHEMA, write the tables block by hand;"
                        f" loading is not affected ({e})")
    found = {}
    for batch in reader:
        for schema, table, column in zip(*batch.to_pydict().values()):
            key = found.setdefault(f"{schema}.{table}", [])
            if column is not None:
                key.append(column)
    return {table: key or None for table, key in sorted(found.items())}
