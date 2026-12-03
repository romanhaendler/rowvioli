"""The file connector: expects `path`, a directory or an `s3://bucket/prefix` address (with `key_id`, `secret`, `region`
and `endpoint`; without a key DuckDB's credential chain); a table is a file name in it, or a pattern with `*` or `?`
(`orders_*.csv`) that reads every matching file as one table; they must be of one kind, and a column one of them
lacks is empty in its rows.
Every file must lie inside `path`, also through a symbolic link. Reads CSV, Excel, Parquet and JSON through DuckDB by
extension (`.json`, `.jsonl` and `.ndjson` hold one object per row). Parquet keeps its own types (a struct or a map
becomes jsonb, as a nested JSON value); CSV and Excel
arrive as text and JSON as jsonb, a column per key, except the columns the option `columns` names with a DuckDB type
(a JSON value is cast from its text, so `"Anna"` loses its quotes); one it names that no file has is empty. Every other option is a named parameter of
DuckDB's reader, such as `sep`, `skip` or `sheet`; a name that belongs to rowvioli, such as `parallel`, reaches no
connector. A CSV skips no line before its header unless `skip` says so, and one that splits into a single column
fails unless `sep` is given: that is how DuckDB reads lines with different numbers of fields. An empty file fails."""
import fnmatch
import functools
import glob
import itertools
import posixpath
import re
from pathlib import Path

import duckdb
import pyarrow as pa

from ..contract import OWN_TYPE, version
from ..target import quote

# the reader's version, so that columns another one delivers are recorded as by = reader (decision 54)
driver_version = version("duckdb")
catalog = "data"  # a file has no catalog: a column one file or one run lacks is empty (decision 54)

READERS = {".csv": "read_csv", ".xlsx": "read_xlsx", ".parquet": "read_parquet", ".json": "read_json",
           ".jsonl": "read_json", ".ndjson": "read_json"}
# a type name with an optional precision, since it is written into the query: `integer`, `decimal(10,2)`
TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_ ]*(\(\d+(,\s*\d+)?\))?")
# the files of a pattern DuckDB reads at once; at most so many are open
FILES_PER_READ = 50
# a cast that fails: DuckDB's own error, or Arrow's with its message once batches are read
CONVERSION = (duckdb.ConversionException, OSError)


def remote(path):
    """Whether `path` is in object storage; another scheme would be read as a directory of that name."""
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", path) and not path.startswith("s3://"):
        raise Exception(f"path {path}: the file connector reads object storage from s3:// only")
    return path.startswith("s3://")


def opened(connection):
    """A DuckDB connection; for an `s3://` path with a secret that lives in it only, from the connection's `key_id`,
    `secret`, `region` and `endpoint` (decision 56), else from DuckDB's credential chain. A connection it would
    misread, which could end in the machine's credentials, fails."""
    db = duckdb.connect()
    if remote(connection["path"]):
        for k in connection.keys() - {"path", "key_id", "secret", "region", "endpoint"}:
            raise Exception(f"the connection value {k} is not one of the file connector's for s3://; it knows path, "
                            "key_id, secret, region and endpoint")
        if ("key_id" in connection) != ("secret" in connection):
            has, lacks = ("key_id", "secret") if "key_id" in connection else ("secret", "key_id")
            raise Exception(f"the connection has {has} without {lacks}; give both, or neither for the machine's "
                            "credentials")
        if not connection.get("endpoint", "http://").startswith(("http://", "https://")):
            raise Exception("endpoint must start with http:// or https://")
        given = {k: connection[k.lower()] for k in ("KEY_ID", "SECRET", "REGION", "ENDPOINT") if k.lower() in connection}
        parts = ["TYPE s3"] + ([] if "KEY_ID" in given else ["PROVIDER credential_chain"]) \
            + [f"{k} ?" for k in given] + (["URL_STYLE 'path'"] if "ENDPOINT" in given else [])
        try:
            db.execute(f"CREATE SECRET ({', '.join(parts)})", list(given.values()))
        except duckdb.Error as e:  # the chain's own words name a file of ~/.aws, not what is missing
            if "KEY_ID" in given or "Secret Validation Failure" not in str(e):
                raise
            raise Exception("the connection has no key_id and secret, and this machine offers no credentials to "
                            "DuckDB's credential chain") from None
    return db


def objects(db, base, table):
    """The names under the s3 address `base` that `table` (a name or a pattern) means, sorted, and their sizes. DuckDB's
    glob has no `?` and returns a name without a wildcard unchecked, so a pattern is listed with `*` and cut here."""
    # a key is a string: nothing resolves a `..`; a store may read a backslash as a slash
    if "\\" in table or any(part in ("", ".", "..") for part in table.split("/")):
        raise Exception(f"{table}: a table must be a file inside {base}")
    if "*" in table or "?" in table:
        found = [f[len(base) + 1:] for (f,) in db.sql("SELECT file FROM glob(?)", params=[
            glob.escape(base) + "/" + table.replace("?", "*")]).fetchall() if f.startswith(base + "/")]
        names = sorted(n for n in found if fnmatch.fnmatchcase(n, table))
    else:
        names = [table]
    if not names:
        raise Exception(f"{table}: no file in {base} matches")
    try:  # the size of an object without reading it
        sizes = dict(db.sql("SELECT filename, size FROM read_blob(?)",
                            params=[[glob.escape(f"{base}/{n}") for n in names]]).fetchall())
    except duckdb.IOException as e:
        if "404" not in str(e) or names != [table]:
            raise
        sizes = {}
    for name in names:  # a 404, or a name with [ or \ that DuckDB's glob matched to nothing
        if f"{base}/{name}" not in sizes:
            raise Exception(f"{name}: no such file in {base}")
    return names, {n: sizes[f"{base}/{n}"] for n in names}


def read(connection, table, options):
    db = opened(connection)
    base = connection["path"]
    if remote(base):
        base = base.rstrip("/")
        names, sizes = objects(db, base, table)
        for name in names:
            if posixpath.splitext(name)[1].lower() not in READERS:
                raise Exception(f"{name}: the file connector reads {', '.join(READERS)} files")
            if not sizes[name]:  # else DuckDB reads it as a CSV of one column
                raise Exception(f"{name}: the file is empty")
        paths = [glob.escape(f"{base}/{n}") for n in names]
        suffixes = [posixpath.splitext(n)[1].lower() for n in names]
    else:
        base = Path(base)
        # a pattern is expanded here, not by DuckDB, so that every file it matches is checked like a single one
        names = sorted(glob.glob(table, root_dir=base)) if "*" in table or "?" in table else [table]
        if not names:
            raise Exception(f"{table}: no file in {connection['path']} matches")
        files = [(base / name).resolve() for name in names]
        for name, file in zip(names, files):
            if not file.is_relative_to(base.resolve()):
                raise Exception(f"{table}: a table must be a file inside {connection['path']}"
                                + (f"; {name} is not" if name != table else ""))
            if file.suffix.lower() not in READERS:
                raise Exception(f"{name}: the file connector reads {', '.join(READERS)} files")
            if not file.is_file():
                raise Exception(f"{name}: no such file in {connection['path']}")
            if not file.stat().st_size:  # else DuckDB reads it as a CSV of one column
                raise Exception(f"{name}: the file is empty")
        # escaped, since DuckDB would expand *, ? and [ in a name once more and read a file nobody checked
        paths = [glob.escape(str(f)) for f in files]
        suffixes = [f.suffix.lower() for f in files]
    if len({READERS[x] for x in suffixes}) > 1:
        raise Exception(f"{table}: matches {' and '.join(sorted(set(suffixes)))} files; "
                        "a table reads files of one kind")
    reader = READERS[suffixes[0]]
    options = dict(options)
    columns = options.pop("columns", {})
    if reader in ("read_csv", "read_xlsx"):
        options["all_varchar"] = True
    if reader == "read_csv":  # else DuckDB drops the lines before the first one whose fields it likes, the header too
        options.setdefault("skip", 0)
    json = reader == "read_json"
    if json:  # every value as written: types guessed from the first rows could flip between two runs
        options.update(maximum_depth=1, records="true")
        options.setdefault("sample_size", -1)  # else a key that first appears late fails the run
    for name in options:
        if not name.isidentifier():
            raise Exception(f"{table}: {name} is not an option of DuckDB's {reader}")
    for column, type in columns.items():
        if not TYPE.fullmatch(type):
            raise Exception(f"{table}: {type} is not a column type")
        if type.strip().lower() in ("uhugeint", "uint128"):  # DuckDB hands it to Arrow as a signed decimal, wrapped
            raise Exception(f"{table}: column {column} as uhugeint would arrive wrapped above 2^127 - 1; use "
                            "hugeint, or text for more than 38 digits")

    def text(c, t):
        """What a column under `columns` is cast from. A JSON value's text, as in a CSV: "Anna" without the quotes. An
        Excel cell's date and time where it holds a number: Excel keeps a date as the days since 1899-12-30 (up to
        9999-12-31), the time as their fraction, to the millisecond, and a format the text DuckDB reads leaves out."""
        if json:
            return f"{quote(c)}->>'$'"
        if reader == "read_xlsx" and re.match(r"\s*(date|timestamp)", t, re.IGNORECASE):
            days = f"TRY_CAST({quote(c)} AS DOUBLE)"
            return (f"CASE WHEN {days} BETWEEN 0 AND 2958466 THEN strftime(TIMESTAMP '1899-12-30' + "
                    f"to_milliseconds(round({days} * 86400e3)::BIGINT), '%Y-%m-%d %H:%M:%S.%f') ELSE {quote(c)} END")
        return quote(c)
    casts = ", ".join(f'CAST({text(c, t)} AS {t}) AS {quote(c)}' for c, t in columns.items())

    def relation(path, **extra):
        named = {**options, **extra}
        try:
            return db.sql(f"SELECT * FROM {reader}(?" + "".join(f", {name} = ?" for name in named) + ")",
                          params=[path, *named.values()])
        except duckdb.InvalidInputException as e:  # what DuckDB's sniffer read
            raise encoding(e) from None
        except duckdb.ConversionException:  # where DuckDB reads the sample while it binds; its message holds a row
            raise Exception(f"{table}: a value in the file does not convert to the type its column is read as") \
                from None

    def encoding(e):
        """DuckDB's message for a CSV that is not UTF-8 names a line, and its next line quotes it: the way out instead."""
        return Exception(f'{table}: the file is not UTF-8; give its encoding to the table, such as encoding = "latin-1"') \
            if "is not utf-8 encoded" in str(e) else e
    # each file's columns; its relation goes at once, since it holds the file open
    shapes = {path: dict(zip(part.columns, map(str, part.types))) for path, part in zip(paths, map(relation, paths))}
    first = {}  # the columns of all files, in the order they first appear; a file without one has it empty
    for name, path in zip(names, paths):  # DuckDB reads a decimal of more than 38 digits as a double, rounded
        if reader == "read_parquet" and (wide := db.sql("SELECT name, precision FROM parquet_schema(?) WHERE "
                                                        "precision > 38 LIMIT 1", params=[path]).fetchall()):
            raise Exception(f"{name}: column {wide[0][0]} is a decimal of {wide[0][1]} digits, more than the 38 DuckDB "
                            "reads exactly; write it into the file as text or as a decimal of at most 38 digits")
    for name, shape in zip(names, shapes.values()):
        for column, type in shape.items():
            if first.setdefault(column, type) != type:
                raise Exception(f"{table}: {name} has the column {column} as {type}, an earlier file as "
                                f"{first[column]}")
    if reader == "read_csv" and len(first) == 1 and not {"sep", "delim", "delimiter"} & options.keys():
        raise Exception(f"{table}: no separator splits every line into the same number of fields; fix the lines, "
                        "or set sep (also for a file of one column) and skip (for lines before the header)")
    for column in [c for c in columns if c not in first]:  # named and in no file: empty, as in REST (decision 54)
        first[column] = "JSON" if json else "VARCHAR"

    # a struct or a map, also in a list, and a list of lists have no type the driver writes into the target: jsonb, as
    # the JSON reader gives a nested value
    nested = ", ".join(f"to_json({quote(c)}) AS {quote(c)}" for c, t in first.items()
                       if c not in columns and re.search(r"\b(STRUCT|MAP)\(|\]\[", t))

    def order(present):
        return ", ".join(quote(c) if c in present else f"NULL::{t} AS {quote(c)}" for c, t in first.items())

    def rows(group, cast=True):  # the columns by name, not by position, then the casts
        if reader == "read_xlsx":  # its reader takes no list
            part = functools.reduce(lambda a, b: a.union(b), (relation(p).project(order(shapes[p])) for p in group))
        else:
            present = {c for p in group for c in shapes[p]}
            # else the read of the list would drop or null one file's other columns
            by_name = {"union_by_name": True} if any(shapes[p].keys() != present for p in group) else {}
            part = relation(group, **by_name).project(order(present))
        part = part.project(f"* REPLACE ({nested})") if nested else part
        return part.project(f"* REPLACE ({casts})") if casts and cast else part

    def uncast(e):
        """DuckDB's message for a value a cast does not take holds the value, which would end up in the status view
        and the log: the reason names the column instead, found by trying each cast whatever the message says. Any
        other error as it is."""
        if "is not utf-8 encoded" in str(e):  # read after the sniffer's lines
            return encoding(e)
        for group in groups:
            part = rows(group, cast=False)
            for c, t in columns.items():
                if part.filter(f"{text(c, t)} IS NOT NULL AND TRY_CAST({text(c, t)} AS {t}) IS NULL").limit(1) \
                        .fetchall():
                    return Exception(f"{table}: column {c} is not {t} in every row; change the value in the file, or "
                                     "its type under columns")
        if isinstance(e, OSError) and not str(e).startswith("Conversion Error"):  # not a cast's, such as a lost file
            return e
        return Exception(f"{table}: a value in the file does not convert to the type its column is read as")
    # a few files per read, one read after the other: DuckDB opened up to 600 files of one list at once, and a
    # union of more than 333 files is too deep for it
    groups = [paths[i:i + FILES_PER_READ] for i in range(0, len(paths), FILES_PER_READ)]
    result = rows(groups[0])
    try:
        batches = result.to_arrow_reader()
    except CONVERSION as e:
        raise uncast(e) from None
    # DuckDB hands JSON over as text; as Arrow's json it becomes jsonb. Not by arrow_lossless_conversion: that
    # turns a hugeint into bytes and a boolean into a number
    fields = [f.with_type(pa.json_()) if str(t) == "JSON" else f for f, t in zip(batches.schema, result.types)]
    # a Parquet file's JSON is its own type too
    schema = pa.schema([f.with_metadata(OWN_TYPE) if reader == "read_parquet" and f.name not in columns else f
                        for f in fields])

    def keep_open():  # the reader needs the connection until the last batch
        try:
            for group in itertools.chain([batches], (rows(g).to_arrow_reader() for g in groups[1:])):
                for batch in group:
                    yield batch.cast(schema)
        except CONVERSION as e:
            raise uncast(e) from None
        finally:
            db.close()
    return pa.RecordBatchReader.from_batches(schema, keep_open())


def tables(connection):
    """The readable files of the directory or the prefix, without keys."""
    if remote(connection["path"]):
        base = connection["path"].rstrip("/")
        found = [f[len(base) + 1:] for (f,) in opened(connection).sql("SELECT file FROM glob(?)", params=[
            glob.escape(base) + "/*"]).fetchall() if f.startswith(base + "/")]
        return {n: None for n in sorted(found) if posixpath.splitext(n)[1].lower() in READERS}
    return {p.name: None for p in sorted(Path(connection["path"]).iterdir()) if p.suffix.lower() in READERS}
