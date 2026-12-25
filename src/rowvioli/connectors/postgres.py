"""The postgres connector: expects `url` and knows no option; reads the whole table through ADBC as a stream of batches."""
import re

import pyarrow as pa
import pyarrow.compute as pc

from ..contract import INFINITY, TYPE, known_options, version
from ..target import literal, quote, sql, unquoted

# the reader's version, so that columns another one delivers are recorded as by = reader (decision 54)
driver_version = version("adbc-driver-postgresql")
# a timestamp's infinity as the driver reads it: Postgres's largest number moved to Arrow's epoch, wrapped around. It
# cannot write it again ("Error occurred writing COPY data"), so Arrow's largest timestamp stands in for it and the run
# sets it back (contract.INFINITY); -infinity, which it reads as LOW, and a date's infinity it writes as they were. A
# moment from the placeholder on it reads wrapped too, below LOW
WRAPPED, PLACEHOLDER, LOW = -2**63 + 946_684_800_000_000 - 1, 2**63 - 1, -2**63 + 946_684_800_000_000
# what the source's server, database or role may set must not change what arrives: ISO output without touching the
# order of input, the rest as Postgres ships it. TimeZone stays the role's, since a view of the source may compute with it
PINNED = "SELECT " + ", ".join(f"set_config('{name}', '{value}', false)" for name, value in {
    "DateStyle": "ISO", "IntervalStyle": "postgres", "extra_float_digits": "1", "standard_conforming_strings": "on",
    # the driver reads text as UTF8: a LATIN1 database's Müller arrived as bytes the target refused
    "client_encoding": "UTF8"}.items())
# the types Postgres brings whose text the driver cannot read and whose equality is identity, with an ordering, so that
# the diff and a table without a key can compare them: they go through text with their type, as does an array of them.
# bit and varbit go as bit varying without a length: a cast to bit, which is bit(1), would cut (docs/connectors.md)
NAMED = {**{n: n for n in ("inet", "cidr", "macaddr", "macaddr8", "timetz", "tsvector", "tsquery", "pg_lsn", "xid8")},
         **{r + k: r + k for r in ("int4", "int8", "num", "ts", "tstz", "date") for k in ("range", "multirange")},
         "bit": "bit varying", "varbit": "bit varying"}
# the type the driver's ingest makes of the item of a list, which an array's text is cast to in the target, so that a
# mirror's array column keeps its type; json as jsonb, as staging makes it (stage.JSONB)
ITEM = {"int16": "smallint", "int32": "integer", "int64": "bigint", "float": "real", "double": "double precision",
        "bool": "boolean", "date32[day]": "date", "time64[us]": "time", "timestamp[us]": "timestamp",
        "timestamp[us, tz=UTC]": "timestamptz", "month_day_nano_interval": "interval", "binary": "bytea",
        "string": "text", "extension<arrow.uuid>": "uuid", "extension<arrow.json>": "jsonb"}
# per column: whether it is an array (int2vector and oidvector are read as lists too, but are none), the name of its
# type or its element's where pg_catalog has it (nothing a person created), and that type with its modifier. A domain
# is its base type, with the domain's modifier, an array of one or a domain over an array too (ticket arrays/03). An
# array of a domain over an array stops at the inner array, whose texts are its items
CATALOGUE = """WITH RECURSIVE c(name, is_array, type, typmod, num) AS (
                   SELECT attname::text, false, atttypid, atttypmod, attnum FROM pg_attribute
                    WHERE attrelid = $1::regclass AND attnum > 0 AND NOT attisdropped
                   UNION ALL
                   SELECT name, is_array OR d.typtype <> 'd', coalesce(nullif(d.typbasetype, 0), e.oid),
                          CASE WHEN typmod = -1 THEN d.typtypmod ELSE typmod END, num
                     FROM c JOIN pg_type d ON d.oid = c.type LEFT JOIN pg_type e ON e.typarray = d.oid
                    WHERE d.typtype = 'd' OR e.oid IS NOT NULL AND NOT is_array)
               SELECT name, is_array, CASE WHEN b.typnamespace = 'pg_catalog'::regnamespace THEN b.typname::text END,
                      format_type(b.oid, typmod)
                 FROM c JOIN pg_type b ON b.oid = c.type
                WHERE b.typtype <> 'd' AND (is_array OR NOT EXISTS (SELECT FROM pg_type e WHERE e.typarray = b.oid))
                ORDER BY num"""


def refused(url):
    """The sentence that refuses a `url` that is no URL, without connecting, or None. libpq reads a password with a
    space in a keyword/value string as two words and quotes the second in its refusal."""
    if not url.startswith(("postgresql://", "postgres://")):
        return ("the url of a postgres source must be a URL, postgresql://user:password@host:port/database, not a "
                "keyword/value string (host=... dbname=...)")


def _connect(url):
    if sentence := refused(url):
        raise Exception(sentence)
    conn = unquoted(url)
    sql(conn, PINNED)
    return conn


def _name(table):
    """The table as a statement names it: each dotted part quoted, where a part in double quotes, as `list` writes one
    that holds a dot, may hold dots ("" for a quote in it)."""
    parts = [p[1:-1].replace('""', '"') if re.fullmatch(r'"(?:[^"]|"")*"', p) else p
             for p in re.findall(r'(?:^|\.)("(?:[^"]|"")*"(?=\.|$)|[^.]*)', table)]
    return ".".join(quote(p) for p in parts)


def read_changes(connection, table, options, column, since):
    return read(connection, table, options, (column, since))


def read(connection, table, options, changes=None):
    known_options("postgres", table, options)
    conn = _connect(connection["url"])
    name = _name(table)
    try:
        catalogue = {n: rest for n, *rest in sql(conn, CATALOGUE, [name])}
    except Exception as e:
        # an unquoted name whose dot may be one of the name: three parts read as database.schema.table, of another
        # database (0A000), two as a schema that does not exist (3F000)
        state, schema, rest = getattr(e, "sqlstate", None), *table.partition(".")[::2]
        if '"' in table or (state, table.count(".") > 1) not in (("0A000", True), ("3F000", False)):
            raise
        # the source's name is not known here: a typo of the schema is the likelier cause, and comes first
        raise Exception(f'{table} names another database; a name that holds a dot is written in double quotes, as '
                        f'rowvioli list writes it: {schema}."{rest}"' if state == "0A000" else
                        f"{table}: the schema {schema} does not exist in the source; rowvioli list with the source's "
                        "name shows its tables, and a table whose name holds a dot in double quotes, as the "
                        "definition takes it") from None
    cur = conn.cursor()
    # the schema without running the query; each column is read as the type that arrives faithfully. An array of a
    # type the driver cannot name is read as text all the same (_read_as): asked as itself, it gave the name of a domain
    # over the type unescaped into JSON, and one with a double quote or a backslash failed the schema
    fields = cur.adbc_execute_schema("SELECT " + ", ".join(f"{quote(n)}::text AS {quote(n)}" if array and type in NAMED
                                                           else quote(n) for n, (array, type, _) in catalogue.items())
                                     + " FROM " + name)
    where = ""
    if changes:  # `since` as ISO text with its offset, which the column's own type reads
        column, since = changes
        if column not in catalogue:
            raise Exception(f"{table} has no column {column}, which changed_at names")
        if not pa.types.is_temporal(type := fields.field(column).type) or pa.types.is_time(type):
            raise Exception(f"{table}: changed_at names {column}, which is no date, timestamp or timestamptz")
        where = f" WHERE {quote(column)} >= {literal(since.isoformat())} OR {quote(column)} IS NULL"
    read_as = [_read_as(f, *catalogue[f.name]) for f in fields]
    cur.execute(f"SELECT {', '.join(column for column, _ in read_as)} FROM {name}{where}")
    # the driver manager's own reader: an error while rows arrive keeps Postgres's SQLSTATE and fields, which decide
    # what of its message a reason shows (decision 54, item 8); fetch_record_batch() gives Arrow's, with the text alone,
    # which a reason would show. A private attribute: pyproject.toml keeps the driver manager below 2
    reader = cur._results.reader
    schema = pa.schema([pa.field(r.name, r.type, metadata={TYPE: type}) if type else
                        r.with_metadata({**(r.metadata or {}), **INFINITY})
                        if pa.types.is_timestamp(r.type) else r for r, (_, type) in zip(reader.schema, read_as)])

    def batches():
        try:
            for b in reader:
                yield pa.record_batch([_finite(table, c, f) if pa.types.is_timestamp(c.type) else c
                                       for c, f in zip(b.columns, schema)], schema=schema)
        finally:
            cur.close()
            conn.close()
    return pa.RecordBatchReader.from_batches(schema, batches())


def _finite(table, column, field):
    """A timestamp's column with the placeholder for infinity, or the run fails naming it: a moment from the
    placeholder on would be taken for infinity, or arrive wrapped."""
    n = column.view(pa.int64())
    if pc.any(pc.or_(pc.equal(n, PLACEHOLDER), pc.and_(pc.less(n, LOW), pc.not_equal(n, WRAPPED)))).as_py():
        raise Exception(f"{table}: column {field.name} has a moment of 294247-01-10 04:00:54.775807"
                        f"{' UTC' if column.type.tz else ''} or later, which the driver cannot read; cast it in a view "
                        "of the source")
    infinite = pc.equal(n, WRAPPED)
    return pc.if_else(infinite, pa.scalar(PLACEHOLDER), n).view(column.type) if pc.any(infinite).as_py() else column


def tables(connection):
    """Every table outside the system schemas as `schema.table`, with its primary key in key order or None."""
    with _connect(connection["url"]) as conn:
        return dict(sql(conn, r"""
            SELECT (SELECT string_agg(CASE WHEN p ~ '^"|\.' THEN '"' || replace(p, '"', '""') || '"' ELSE p END, '.'
                                      ORDER BY i)  -- a part with a dot in quotes, as read() takes it
                      FROM unnest(ARRAY[n.nspname::text, c.relname::text]) WITH ORDINALITY u(p, i)),
                   (SELECT array_agg(a.attname::text ORDER BY k.ord)
                      FROM pg_index i, unnest(i.indkey) WITH ORDINALITY k(attnum, ord), pg_attribute a
                     WHERE i.indrelid = c.oid AND i.indisprimary AND a.attrelid = c.oid AND a.attnum = k.attnum)
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
               AND n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\_%'
             ORDER BY 1"""))


def _read_as(field, array, name, written):
    """The column in the select list, and the type the target makes of its text where it is read as text (decision 54
    and docs/connectors.md "Types"). An array is read as its text, which keeps its dimensions and lower bounds, as the
    type the driver's list made of it. `numeric` is read as text, with its precision and scale where the target takes
    them (a negative scale or one above the precision needs Postgres 15); `money`, which the driver delivers as cents,
    as `numeric`; `oid` and `regproc`, which it reads as a signed 32-bit integer, as `bigint`. A type the driver cannot
    name arrives as its wire bytes (Arrow's opaque over binary), so it is read as text, typed where it is one of NAMED.
    Every other type is read as it is (measured in tests/test_run.py). A domain as its base type, whose name the
    catalogue gives."""
    column = quote(field.name)
    item = field.type.value_type if pa.types.is_list(field.type) else field.type
    brackets = "[]" if array else ""
    if array and written.endswith("[]"):  # no type holds an array of arrays: the driver failed, the target takes texts
        return f"{column}::text AS {column}", "text[]"
    if name in ("numeric", "money"):
        m = re.match(r"numeric(\((\d+),(\d+)\))", written)  # a negative scale Postgres 14 cannot have
        typmod = m[1] if m and int(m[3]) <= int(m[2]) else ""
        money = f"::numeric{brackets}" if name == "money" else ""
        return f"{column}{money}::text AS {column}", f"numeric{typmod}{brackets}"
    if name in ("oid", "regproc") and not array:
        return f"{column}::bigint AS {column}", None
    if array and (type := "bigint" if name in ("oid", "regproc") else NAMED.get(name) or ITEM.get(str(item))):
        # a regproc's text is names: the text of its oids, which the driver read as before 0.10.0
        return f"{column}{'::oid[]' if name == 'regproc' else ''}::text AS {column}", type + "[]"
    # a composite, which the driver reads as a struct it cannot write, goes as its text too
    if (name in NAMED or isinstance(item, pa.OpaqueType) and pa.types.is_binary(item.storage_type)
            or pa.types.is_struct(item)):
        return f"{column}::text AS {column}", NAMED.get(name)
    return column, None
