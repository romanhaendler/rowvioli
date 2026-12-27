"""A run's first steps: the connector is read into the TEMP staging table _stage, in the types the target keeps."""
import contextlib
import itertools
import json
import os
import queue
import re
import threading

import pyarrow as pa
import pyarrow.compute as pc

from . import contract, reason, seal, target
from .definition import CONTROL
from .reason import READABLE, connection_values
from .target import COLUMNS, literal, quote, sql


# json has no equality, so a comparison of it could not run: it is staged as jsonb, and the mirror's json of before is
# compared as jsonb while it goes
JSONB = {"json": "jsonb", "json[]": "jsonb[]"}


def stage(conn, t):
    """Opens the connection, calls the connector and fills the TEMP staging table chunk by chunk. Returns the
    number of rows read."""
    connector = contract.connector(t["type"], f" on worker {t['worker']}")
    version = agreed(connector, t)
    sql(conn, "UPDATE _rowvioli.runs SET driver_version = $2, read_from = $3 WHERE run = $1",
        [t["run"], version, t["since"] and str(t["since"])])
    try:
        connection = seal.unseal(os.environ["ROWVIOLI_KEY_FILE"], t["key_id"], t["source"], t["connection"])
    except Exception as e:
        raise Exception(f"the connection of source {t['source']} cannot be decrypted on worker {t['worker']}: {e}")
    t["values"] = connection_values(connection, READABLE.get(t["type"], ()))
    connection, options = reason.Connection(connection), reason.Options(t["options"])
    options.pop("renamed", None)  # the run's, not the connector's (decision 54)
    batches = stream(connector.read_changes(connection, t["source_table"], options, t["changed_at"], t["since"])
                     if t["since"] else connector.read(connection, t["source_table"], options), t["type"], t["key"])
    if batches is None:
        raise Exception("the connector delivered nothing, not even the columns")
    decimals = [f.name for f in batches.schema if pa.types.is_decimal256(f.type)]  # staged as text by whole()
    batches = whole(batches, t)
    short(batches.schema.names)
    t["own_types"] = {f.name for f in batches.schema if contract.OWN_TYPE.items() <= (f.metadata or {}).items()}
    typed = {f.name: f.metadata[contract.TYPE].decode(errors="replace") for f in batches.schema
             if contract.TYPE in (f.metadata or {})}
    known = {type for type in set(typed.values()) if TYPED.fullmatch(type) and regtype(conn, type)}
    compared = {type for type in known if comparable(conn, type)}
    [(mark, true)] = contract.INFINITY.items()
    marked = [f.name for f in batches.schema if (f.metadata or {}).get(mark) == true]
    infinite = set()
    for f in batches.schema:  # a type's text reaches SQL only as the name of a type of the target
        if f.name in typed and not (typed[f.name] in known and pa.types.is_string(f.type)):
            raise Exception(f'connector "{t["type"]}" gives column {f.name} the rowvioli:type '
                            f"{json.dumps(typed[f.name])}, which the contract does not allow: the name of a type of "
                            'the target, such as "numeric(10,2)" or "inet[]", for a column of text')
        if f.name in typed and typed[f.name] not in compared:  # it loaded once, and every later run failed
            raise Exception(f'connector "{t["type"]}" gives column {f.name} the rowvioli:type '
                            f"{json.dumps(typed[f.name])}, a type without an equality, which a run needs to compare "
                            "the rows: name one that has it, such as jsonb for json, or text")
        if (said := (f.metadata or {}).get(mark)) not in (None, true, b"false"):  # else taken for false
            raise Exception(f'connector "{t["type"]}" marks column {f.name} with rowvioli:infinity = '
                            f'{json.dumps(said.decode(errors="replace"))}, which the contract does not allow: "true", '
                            'or "false" for none')
        if f.name in marked and not pa.types.is_timestamp(f.type):
            raise Exception(f'connector "{t["type"]}" marks column {f.name} with rowvioli:infinity, which the contract '
                            "allows for a timestamp only")

    def noted(b):  # the columns that hold the placeholder for infinity, which the run sets back once
        infinite.update(n for n in marked if pc.any(pc.equal(b.column(n).view(pa.int64()), 2**63 - 1)).as_py())
        return b
    if marked:
        batches = pa.RecordBatchReader.from_batches(batches.schema, map(noted, batches))
    named(t["key"], t["source_table"], batches.schema.names)
    with conn.cursor() as c:
        # the driver creates every decimal as numeric; Arrow's decimal128 keeps its precision and scale (decision 49).
        # A scale below 0 or above the precision needs Postgres 15 in the target: such a column stays numeric.
        exact = {f.name: f"numeric({f.type.precision}, {f.type.scale})" for f in batches.schema
                 if pa.types.is_decimal128(f.type) and 0 <= f.type.scale <= f.type.precision}
        # a reader without batches: Arrow cannot make an empty array of a list of an extension type
        empty = pa.RecordBatchReader.from_batches(batches.schema, [])
        c.adbc_ingest("_driver" if exact else "_stage", empty, mode="create", temporary=True)
        if exact:  # a table made AS SELECT takes milliseconds, an ALTER of 300 columns seconds
            sql(conn, "CREATE TEMP TABLE _stage AS SELECT " + ", ".join(
                f"{quote(n)}::{exact[n]} AS {quote(n)}" if n in exact else quote(n) for n in batches.schema.names)
                + " FROM _driver")
            sql(conn, "DROP TABLE _driver")
        raised = []
        try:
            rows_read = aside(c, without_nul(batches, raised))
        except Exception as e:  # the driver gives what the connector raised in its stream as its own error, wrapped
            if raised:
                raise raised[0] from None
            t["step"] = "staging the rows"  # the target refused them, not the source
            # a value its column's type cannot hold (a timestamp before 4713 BC): Postgres names the column, no value
            at = re.fullmatch(r"COPY _stage, line \d+, column (.+)", dict(getattr(e, "details", None) or []).get(
                b"PG_DIAG_CONTEXT", b"").decode(errors="replace"))
            if (getattr(e, "sqlstate", None) or "").startswith("22") and at and \
                    at[1] in (types := dict(sql(conn, COLUMNS, ["pg_temp._stage"]))):
                raise Exception(f"{t['source_table']}: column {at[1]} has a value its type in the target, "
                                f"{types[at[1]]}, cannot hold (SQLSTATE {e.sqlstate}); cast it in a view of the source "
                                "or change it there") from None
            raise
    # zero rows protect a mirror that has rows; a first load or an empty mirror publishes them
    if rows_read == 0 and not t["since"] and t["max_delete_share"] < 1 and sql(conn, "SELECT to_regclass($1)", [t["mirror"]])[0][0] and \
            sql(conn, f"SELECT 1 FROM ONLY {t['mirror']} LIMIT 1"):
        raise Exception("the source delivered zero rows; max_delete_share = 1.0 allows an empty table")
    # the driver writes Arrow's json only as json; a decimal256's text becomes numeric without the trailing zeros, as
    # the driver writes the decimal; a text the connector types becomes that type. One ALTER, so _stage is rewritten
    # once
    staged = sql(conn, COLUMNS, ["pg_temp._stage"])
    altered = [f"ALTER {quote(n)} TYPE {JSONB[type]} USING {quote(n)}::{JSONB[type]}"
               for n, type in staged if type in JSONB] + \
        [f"ALTER {quote(n)} TYPE numeric USING trim_scale({quote(n)}::numeric)" for n in decimals] + \
        [f"ALTER {quote(n)} TYPE {type} USING {quote(n)}::{type}" for n, type in typed.items()]
    t["step"] = "staging the rows"  # the target casts, not the source
    if altered:
        cast_staged(conn, t, altered, typed)
    if infinite:  # typed literals: the target's DateStyle and TimeZone cannot change them
        literal = {n: f"{type} '294247-01-10 04:00:54.775807+00'" for n, type in staged if n in infinite}
        sql(conn, "UPDATE _stage SET " + ", ".join(
            f"{quote(n)} = CASE WHEN {quote(n)} = {v} THEN 'infinity' ELSE {quote(n)} END" for n, v in literal.items())
            + " WHERE " + " OR ".join(f"{quote(n)} = {v}" for n, v in literal.items()))
    return rows_read


def agreed(connector, t):
    """What a connector says of itself, checked before it reads; its driver_version. `rowvioli read` asks it too."""
    t["catalog"] = getattr(connector, "catalog", None)  # the source's own, unless the connector says otherwise
    if t["catalog"] not in (None, "data", "definition"):  # else a rule would take it for neither and act by halves
        raise Exception(f'connector "{t["type"]}" says catalog = {t["catalog"]!r}, which is neither "data" nor '
                        '"definition"; without the entry the source has a catalog of its own')
    version = getattr(connector, "driver_version", None)
    if version is not None and not (isinstance(version, str) and len(version) <= 200 and not CONTROL.search(version)):
        raise Exception(f'connector "{t["type"]}" says a driver_version that is no text of one line and at most 200 '
                        'characters, which every run records: give it a short one, such as "mylib 2.3.1", or none')
    if t["changed_at"] and not hasattr(connector, "read_changes"):  # a setting without effect looks like one that works
        raise Exception(f'connector "{t["type"]}" cannot read what changed: take changed_at from the table, or give '
                        "the connector a read_changes (docs/connector-guide.md)")
    return version


def short(names):
    """Fails where a column's name is longer than Postgres keeps."""
    def cut(name):  # Postgres keeps the first 63 bytes of a name, whole characters, and drops the rest (cases A20)
        return name.encode()[:63].decode(errors="ignore")
    if overlong := [n for n in names if cut(n) != n]:
        twins = [n for n in names if cut(n) == cut(overlong[0])]
        raise Exception(f"columns {' and '.join(twins)} of the source are equal in their first 63 bytes, the most "
                        "Postgres keeps of a name: give them names in the source that differ there" if twins[1:] else
                        f"column {overlong[0]} of the source is longer than 63 bytes, the most Postgres keeps of a name: "
                        "give it a shorter name in the source")


TWICE = ("a key combination of ({}) occurs twice in the source: make it unique there, or give the table a key that "
         "identifies a row")


def named(key, table, columns):
    """Fails where the key names a column the source has not."""
    if gone := [k for k in key or [] if k not in columns]:
        raise Exception(f"table {table} has no column {', '.join(gone)}, which the key names: give the table a key of "
                        "the columns it has: " + ", ".join(columns))


# the text of a type a connector names (contract.TYPE): a name and an optional []; a modifier only for numeric, since
# another's cast cuts or rounds without an error (varchar(5), bit(3), timestamp(0))
TYPED = re.compile(r"(numeric\(\d+(, ?-?\d+)?\)|[A-Za-z_][A-Za-z0-9_ ]*)(\[\])?", re.IGNORECASE)


def regtype(conn, type):
    """Whether the target knows the type `type` names."""
    try:
        return sql(conn, "SELECT to_regtype($1) IS NOT NULL", [type])[0][0]
    except Exception as e:  # a modifier the type does not take, such as varchar(0)
        if not getattr(e, "sqlstate", None):
            raise
        return False


def unfit(e):
    """Whether Postgres refused a value for its type: class 22, and a cast to tsquery's 42601, to tsvector's 54000 (a
    word too long), to regclass's 42602 and 42P01. Not a cancel, a timeout or a lost connection, which say nothing of
    a value."""
    state = getattr(e, "sqlstate", None) or ""
    return state.startswith("22") or state in ("42601", "54000", "42602", "42P01")


def cast_staged(conn, t, altered, typed):
    """The staging table's columns `altered` in one ALTER, so it is rewritten once. Where a value of a column the
    connector types does not cast, Postgres names no column and its message may hold the value, which goes to the
    target's server log too: from Postgres 16 every typed column is asked first, in one scan, so that nothing raises;
    before, each is probed after the ALTER failed, and the first that fails is named. Not asked of the `postgres`
    connector, whose text is the source's own output of the type under pinned settings: a scan of every run for a
    failure it practically cannot have, which the probe names all the same."""
    def refused(n, type, state=""):
        return Exception(f"{t['source_table']}: column {n} has a value that the target does not cast to {type}, the "
                         f"type the connector gives it{state}; cast it to text in a view of the source")
    if typed and t["type"] != "postgres" and target.SERVER_VERSION >= 160000:
        valid = sql(conn, "SELECT " + ", ".join(f"bool_and(pg_input_is_valid({quote(n)}::text, {literal(type)})) "
                                                "IS NOT FALSE" for n, type in typed.items()) + " FROM _stage")[0]
        if bad := [(n, type) for (n, type), fits in zip(typed.items(), valid) if not fits]:
            raise refused(*bad[0])
    try:
        sql(conn, "ALTER TABLE _stage " + ", ".join(altered))
    except Exception as e:
        if not unfit(e):
            raise
        for n, type in typed.items():
            try:
                sql(conn, f"SELECT count({quote(n)}::{type}) FROM _stage")
            except Exception as e:
                if not unfit(e):
                    raise
                raise refused(n, type, f" (SQLSTATE {getattr(e, 'sqlstate', None)})") from None
        raise


def comparable(conn, type):
    """Whether the target compares values of the type `type`, as the diff does, and groups them, as it does for a table
    without a key."""
    try:
        sql(conn, f"SELECT bool_and(x = x) FROM (SELECT NULL::{type} AS x) s GROUP BY x")
        return True
    except Exception as e:
        if getattr(e, "sqlstate", None) != "42883":  # undefined_function: no equality operator
            raise
        return False


def whole(batches, t):
    """The values as the driver writes them whole, or the run fails naming the column. The driver writes a uint64 as
    bigint and wraps one above 2**63 - 1 to a negative number: as decimal128(20, 0) it is staged as numeric(20,0), and a
    mirror's bigint stays while it fits. It cuts a time finer than a microsecond, the finest Postgres holds. It writes
    a decimal256 a hundred times slower than its text, so that goes as text, and stage() makes it numeric."""
    # shortcut: top-level columns only, a decimal256 in a list or struct goes the driver's slow way, and not an
    # interval's nanoseconds; upgrade when a source delivers one
    def kept(type):
        if pa.types.is_uint64(type):
            return pa.decimal128(20, 0)
        if pa.types.is_decimal256(type):
            return pa.string()
        if getattr(type, "unit", None) != "ns":
            return type
        return pa.timestamp("us", type.tz) if pa.types.is_timestamp(type) else \
            pa.time64("us") if pa.types.is_time64(type) else pa.duration("us")
    schema = pa.schema([f.with_type(kept(f.type)) for f in batches.schema], metadata=batches.schema.metadata)
    if schema.equals(batches.schema):
        return batches

    def cast(column, field):
        try:
            return column.cast(field.type)  # a safe cast: a time it would cut raises
        except pa.ArrowInvalid:
            pin = "time" if pa.types.is_time(field.type) else \
                "timestamptz" if getattr(field.type, "tz", None) else "timestamp"  # a file brings no duration
            raise Exception(f"{t['source_table']}: column {field.name} has a time finer than a microsecond, which the "
                            "target does not hold; " + (f'columns = {{ {field.name} = "{pin}" }} reads it rounded to '
                                                        "microseconds" if t["type"] == "file" else
                                                        "cut it to microseconds in a view of the source")) from None
    return pa.RecordBatchReader.from_batches(schema, (pa.record_batch(
        [cast(c, f) for c, f in zip(b.columns, schema)], schema=schema) for b in batches))


def aside(c, batches):
    """The driver's ingest of `batches` into _stage in a thread of its own, so that reading the source and writing the
    target overlap; returns its rows or raises what it raised. The source stays read here, in the main thread: a
    connector may use a library bound to its thread (sqlite3), and SIGINT cancels the source's statement only here.
    What ends the reading here, the connector's exception or SIGINT, is raised in the ingest's stream, as when the
    driver read it itself, so that the driver ends the COPY before the connection is used again."""
    handed, out = queue.Queue(2), []

    def pulled():
        while (b := handed.get()) is not None:
            if isinstance(b, BaseException):
                raise b
            yield b

    def ingest():
        try:
            out.append(c.adbc_ingest("_stage", pa.RecordBatchReader.from_batches(batches.schema, pulled()),
                                     mode="append", temporary=True))
        except BaseException as e:
            out.append(e)

    def hand(item):  # False once the ingest has ended, which then takes nothing more from the queue
        while thread.is_alive():
            with contextlib.suppress(queue.Full):
                return handed.put(item, timeout=0.1) or True
        return False
    thread, end, read = threading.Thread(target=ingest, daemon=True), None, False
    while True:  # nothing leaves while the ingest writes on the connection that fail() uses next
        try:
            if not read:
                read = True
                thread.start()
                for b in batches:
                    if not hand(b):  # the target refused a row, or its connection is lost
                        break
            elif isinstance(end, KeyboardInterrupt) and thread.is_alive():
                with contextlib.suppress(Exception):  # outside the main thread the driver cancels nothing on SIGINT
                    c.adbc_cancel()
            hand(end)  # None at the end, else what ended the reading, which the ingest raises in its stream
            if thread.ident:  # started
                thread.join()
            break
        except BaseException as e:  # SIGINT too, raised once the ingest has ended (normally, if it had its end)
            end = e
    if out and isinstance(out[0], BaseException):
        raise out[0]
    if end is not None:
        raise end
    return out[0]


def without_nul(batches, raised):
    """Postgres text cannot hold 0x00, so there is no faithful way to keep it: it is removed (decision 51). What the
    connector raises while its batches are read goes to `raised` too."""
    # shortcut: only top-level string columns, a NUL inside a list or struct still fails the run, upgrade when a
    # source needs it
    text = [i for i, f in enumerate(batches.schema) if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]

    def clean():
        try:
            for b in batches:
                for i in text:
                    b = b.set_column(i, batches.schema.field(i), pc.replace_substring(b.column(i), "\x00", ""))
                yield b
        except Exception as e:
            raised.append(e)
            raise
    return pa.RecordBatchReader.from_batches(batches.schema, clean())


def stream(batches, connector_type, key=None):
    """The driver's ingest needs the schema before the first batch; a connector may return any iterator. None for
    one without a batch. What is no record batch, or one of another schema than the first, fails naming the
    `connector_type`, instead of Arrow's words (ticket 17). So does a batch with the keys of the one before: it could
    only end as a duplicate key, and from a source that answers every page with the same rows it would not end before
    max_seconds (decision 65). A RecordBatchReader is taken as it is: a driver made it, not a loop over pages."""
    if isinstance(batches, pa.RecordBatchReader):
        return batches
    batches = iter(batches)
    first = next(batches, None)
    if first is None:
        return None
    if not isinstance(first, pa.RecordBatch):
        raise odd(first, connector_type)

    def checked():
        previous = None
        for b in itertools.chain([first], batches):
            if not isinstance(b, pa.RecordBatch) or not b.schema.equals(first.schema):
                raise odd(b, connector_type)
            keys = b.select(key) if key and set(key) <= set(b.schema.names) else None  # else named() says it
            if keys is not None and b.num_rows and previous is not None and keys.equals(previous):
                # pages that lack the key are alike too, and a table with a null in it fails in any case
                if empty := [k for k in dict.fromkeys(key) if keys.column(k).null_count]:
                    raise Exception(f"the key column {empty[0]} is null in rows of the source or missing from its data, "
                                    "where it may be named otherwise, also in case")
                raise Exception(f'connector "{connector_type}" delivered {b.num_rows:,} row{"s"[:b.num_rows > 1]} with '
                                "the same keys twice in a row: the source answers the next page with the page before, the "
                                f"connector asks for it again, or the key ({', '.join(map(quote, key))}) does not "
                                "identify a row")
            yield b
            previous = keys
    return pa.RecordBatchReader.from_batches(first.schema, checked())


def odd(batch, connector_type):
    what = "a batch of another schema than its first" if isinstance(batch, pa.RecordBatch) else \
        f"a {type(batch).__name__}, not an Arrow record batch"
    return Exception(f'connector "{connector_type}" delivered {what}, which the contract does not allow')
