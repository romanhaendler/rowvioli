"""The rest connector: expects `url` and, optionally, `token` (sent as a Bearer header). A table is an endpoint: the
option `path` is appended to `url`, `columns` names every column with a type (text, int8, float8, bool, date, timestamp,
timestamptz) and `page` names a query parameter that counts from 1 until a page comes back empty; a page equal to the one
before fails the run. Each response is a JSON array of flat objects and becomes one batch; with the option `rows` the
array sits in a field of a JSON object instead, `rows = "data"` or `rows = "result.items"` (names joined by dots), and a
page ends the paging when the array in the field is empty. A column that no object of the whole read has fails the run."""
from urllib.parse import urlsplit

import httpx
import pyarrow as pa

from ..contract import column, known_options, version

# the reader's version, so that columns another one delivers are recorded as by = reader (decision 54)
driver_version = version("httpx")
catalog = "definition"  # an API has no catalog: the columns are those named under `columns` (decision 54)

TYPES = {"text": pa.string(), "int8": pa.int64(), "float8": pa.float64(), "bool": pa.bool_(), "date": pa.date32(),
         "timestamp": pa.timestamp("us"), "timestamptz": pa.timestamp("us", tz="UTC")}


def read(connection, table, options):
    known_options("rest", table, options, ("path", "columns", "page", "rows"))
    for option in ("path", "columns"):
        if option not in options:
            raise Exception(f"{table}: the option {option} is missing")
    if "rows" in options and not (isinstance(options["rows"], str) and options["rows"]):
        raise Exception(f"{table}: the option rows must be a field name")
    columns = options["columns"]
    for name, type in columns.items():
        if type not in TYPES:
            raise Exception(f"{table}: column {name}: {type} is not a type, use {', '.join(TYPES)}")
    schema = pa.schema([(name, TYPES[type]) for name, type in columns.items()])
    if not connection.get("token", "").isascii():  # httpx's own error would show the character
        raise Exception(f"{table}: the token holds a character outside ASCII")
    headers = {"Authorization": f"Bearer {connection['token']}"} if connection.get("token") else {}
    path, paged, page, previous, nowhere = options["path"], "page" in options, 1, None, list(columns)
    address, shown = connection["url"] + path, urlsplit(path).path  # a query string may hold a secret
    try:  # Python's ValueError, `Port out of range 0-65535`, a reason would withhold as a value's
        here = (u := urlsplit(connection["url"])).scheme, u.hostname, u.port
    except ValueError:
        raise Exception(f"{table}: the connection's url has a port or host that cannot be read; give it as "
                        "http(s)://host:port with a port from 0 to 65535, in the connection block") from None
    there = urlsplit(address)
    # the token goes to the connection's host only: `.evil.com/x` or `@host/x` would move it
    if not path.startswith("/") or here != (there.scheme, there.hostname, there.port):
        raise Exception(f"{table}: the option path must start with / and stay on the connection's host")
    # one client for every page: its connection, and over TLS its handshake, are made once; max_seconds bounds the run
    with httpx.Client(headers=headers, timeout=None) as client:
        while True:
            response = client.get(address, params={options["page"]: page} if paged else None)
            if not response.is_success:
                raise Exception(f"{table}: {shown} answered {response.status_code}")
            try:
                rows = response.json()
            except ValueError:
                rows = None
            for field in options["rows"].split(".") if "rows" in options else []:
                rows = rows.get(field) if isinstance(rows, dict) else None
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise Exception(f"{table}: {shown} must answer a JSON array of flat objects"
                                + (f" in the field {options['rows']} (option rows)" if "rows" in options else ""))
            if paged and not rows:
                if page == 1:  # an empty table still needs its columns
                    yield pa.RecordBatch.from_pylist([], schema=schema)
                break
            if rows == previous:  # an API that ignores the page would otherwise be asked until max_seconds
                raise Exception(f"{table}: {shown} answered page {page} like page {page - 1}, so it does not page")
            previous = rows
            nowhere = [name for name in nowhere if not any(name in r for r in rows)]
            arrays = []  # a column absent from a row is null, as an API that leaves out null fields means it
            for field in schema:
                try:
                    arrays.append(column(rows, field, left_out=True))
                except Exception:
                    raise Exception(f"{table}: column {field.name} is not {columns[field.name]} in every row; change "
                                    "the value at the source, or its type under columns") from None
            yield pa.RecordBatch.from_arrays(arrays, schema=schema)
            if not paged:
                break
            page += 1
    if nowhere and previous:  # misspelt, or renamed by the source: the mirror's values would become null in one run
        what, them = ("column", ("its name", "it")) if len(nowhere) == 1 else ("columns", ("their names", "them"))
        raise Exception(f"{table}: {what} {', '.join(nowhere)} {'is' if len(nowhere) == 1 else 'are'} in no object that "
                        f"{shown} answered; correct {them[0]} under columns, or take {them[1]} out")
