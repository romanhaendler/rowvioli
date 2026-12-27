---
name: rowvioli-connector
description: Write a rowvioli connector, the function that reads a source rowvioli has no connector for (an HTTP API with its own paging or header, SQLite, a vendor's SDK), and mirror its tables into Postgres. Use when a source is to be loaded with rowvioli and postgres, odbc, file and rest do not fit.
---

# Write a rowvioli connector

A connector is one function that yields the rows of one table as Arrow batches. Everything else is rowvioli's.

## 1. Is one needed?

No, where a shipped type fits: `postgres`; `odbc` for a database with an ODBC driver; `file` for CSV, Excel, Parquet and JSON; `rest` for JSON arrays over HTTP with a Bearer token or none, paged by a number or not at all. For another header, a cursor, nested fields or times as numbers, write one.

## 2. The package

Three files. The name before `=` in the entry point is the `type` in the definition.

```toml
# connector/pyproject.toml
[project]
name = "rowvioli-shop"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["pyarrow", "httpx"]

[project.entry-points."rowvioli.connectors"]
shop = "rowvioli_shop"

[build-system]
requires = ["uv_build>=0.8"]
build-backend = "uv_build"
```

```python
# connector/src/rowvioli_shop/__init__.py
import time

import httpx
import pyarrow as pa
from rowvioli.contract import batch

UTC = pa.timestamp("us", tz="UTC")
TABLES = {  # from the source's documentation, never from the rows
    "orders": pa.schema([("id", pa.int64()), ("customer_id", pa.int64()), ("total", pa.decimal128(12, 2)),
                         ("created_at", UTC), ("cancelled_at", UTC)]),
    "customers": pa.schema([("id", pa.int64()), ("name", pa.string()), ("email", pa.string())]),
}
LEFT_OUT = {"cancelled_at"}  # fields that are not in every row, says the documentation; one that is null there is


def read(connection, table, options):
    if table not in TABLES:
        raise Exception(f"{table}: the shop connector knows {', '.join(TABLES)}")
    if options:
        raise Exception(f"{table}: the shop connector knows no option, but got {', '.join(options)}")
    return pages(connection, table)


def pages(connection, table):
    with httpx.Client(base_url=connection["url"], headers={"X-Api-Key": connection["key"]}, timeout=None) as client:
        cursor = None
        while True:
            answer = get(client, f"/v2/{table}", {"limit": 200, **({"cursor": cursor} if cursor else {})})
            yield batch([flat(row) for row in answer["data"]], TABLES[table], LEFT_OUT)  # an empty page too
            cursor = answer["next_cursor"]
            if not cursor:
                return


def flat(row):  # nested fields as columns of their own
    return {**row, "customer_id": row["customer"]["id"]} if "customer" in row else row


def get(client, path, params):
    while True:
        response = client.get(path, params=params)
        if response.status_code == 429:  # asked to wait; max_seconds of the table bounds a run, not `rowvioli read`
            time.sleep(int(response.headers.get("Retry-After", 5)))
            continue
        if response.status_code != 200:  # an error's body can look like an empty page
            raise Exception(f"{path} answered {response.status_code}")
        return response.json()
```

```toml
# sources/shop.toml
[shop]
type    = "shop"
max_age = "15m"

[shop.connection]
url = "$SHOP_URL"
key = "$SHOP_KEY"

[shop.tables]
orders    = { key = ["id"] }
customers = { key = ["id"] }
```

A database gives tuples: `batch([dict(zip(names, row)) for row in cursor.fetchmany(10_000)], schema)`.

## 3. The rules

A failed run is harmless: the mirror stays as it was and the next run tries again. Wrong rows are not. So whatever is not as the documentation says, raise.

- **Make every batch with `batch(rows, schema, left_out)`**, not with Arrow's `from_pylist` or `pa.array`: those fill a missing field with null, make 12 of 12.5 and cut times, without a word. `batch` raises. A null always passes; `left_out` is only for a field that is missing from a row, and one named there is never noticed when the source renames it. `batch` takes text for a date, a timestamp and a decimal, and seconds since 1970 for `pa.timestamp("s", tz="UTC")` (milliseconds for `"ms"`). A time without a zone counts as UTC in a column with one: where the source writes local time, give it its zone first (`.replace(tzinfo=ZoneInfo(...))`).
- **What you translate needs an else that raises**: `{"Y": True, "N": False}[value]`, not `value == "Y"`, which makes false of a value nobody knew.
- **Money is `pa.decimal128(p, s)`**, not a float.
- **Check the status of every answer** before its body, and end only where the documentation says the pages end. Where an answer says how many rows there are (`total`), count yours, and raise after the last page if you have fewer than its `total`. (More is no fault: rows can go while you read, and the key finds one that came twice.)
- **Yield one batch per page, or 10,000 rows, not the whole table**, and at least one, empty with the schema when there are no rows.
- **The source's own words stay out of your errors**, and so do a row's values and the connection's: name the table, the column, the status. Raise a plain `Exception`: the text of a `ValueError` is withheld.
- **Leave to the run what it does**: it refuses a key that is null or double, a source that answers with the same page again (these for a table with a key; without one, compare a page with the one before yourself), a table that is suddenly empty or half gone. Read the source once, not twice to compare, and do not collect the keys.

Beside `read`, a module may have `tables(connection)`, which returns `{"orders": ["id"], "notes": None}` (each table with its key) for `rowvioli list`; write it where the source has a catalog.

## 4. Try it

`rowvioli read` reads each table of the definition to its end as a run does and says what would arrive: rows, columns, types, nulls, whether the key holds. It writes nothing and needs no target. `max_seconds` does not end it: where it goes on and on, the source does not page; stop it with Ctrl+C. Install the package again after each change.

```sh
uv pip install --reinstall ./connector      # beside rowvioli; as a tool: uv tool install rowvioli --with ./connector
SHOP_URL=https://api.example.org SHOP_KEY=... rowvioli read shop
```

Compare the number of rows with what the source says it has, and look at every column that is `null in every row`: the source may name it otherwise. Then load it once with a target: `rowvioli apply`, `rowvioli run shop`, `rowvioli status`.

Done when `rowvioli read` ends with exit code 0, a second `rowvioli run shop` after a request changes nothing (`+0 ~0 -0`), and a wrong key makes `rowvioli read` fail.

The whole contract, with incremental reading (`read_changes`), types Arrow lacks and licences: https://github.com/romanhaendler/rowvioli/blob/main/docs/connector-guide.md
