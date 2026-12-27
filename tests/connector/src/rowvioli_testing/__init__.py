"""Delivers the option `rows` (or `columns`, as it arrives) as a table with one column `n`, or `records`, objects, a
column per key. With the option `fail` it raises with the connection,
its values and the password of its URL (and of an ODBC `string`) in the message: `at_once` when called, `deep` from
a nested call while the batches are read; `unreadable` raises an exception whose text cannot be read; with the option
`said` it raises with that text, as a connector of one's own may quote a value. With the option
`odd` it delivers what the contract does not allow: `list` a list for a batch, `schemas` two batches of two schemas, `again` the same batch twice.
With the option `print` it writes the connection to stderr, as a chatty driver might, and a progress bar to stdout, as DuckDB does. With the option `threads` it writes the thread that calls it,
reads each batch and closes it to the file it names. With the option `days` it delivers them as dates, days since 1970,
in each of 1000 batches, each a day
later. With the option `meta` the column `n` carries it as its Arrow field's metadata, as the
contract's `rowvioli:type` and `rowvioli:infinity`."""
import os
import re
import threading
from urllib.parse import unquote

import pyarrow as pa

driver_version = os.environ.get("ROWVIOLI_TEST_DRIVER_VERSION")  # what the contract's optional `driver_version` reports
if "ROWVIOLI_TEST_DRIVER_VERSION_INT" in os.environ:  # one that is no text
    driver_version = int(os.environ["ROWVIOLI_TEST_DRIVER_VERSION_INT"])
catalog = os.environ.get("ROWVIOLI_TEST_CATALOG")  # what the contract's optional `catalog` says


def read(connection, table, options):
    if options.get("print"):
        os.write(2, f"connecting with {connection}\n".encode())
        print("\r 98% ▕████▏", end="", flush=True)
    if options.get("fail") == "at_once":
        leak(connection)
    if options.get("fail") == "empty":  # an exception whose message is empty
        raise KeyError
    if options.get("fail") == "unreadable":
        raise Unreadable()
    if "said" in options:
        raise RuntimeError(options["said"])
    if "columns" in options:  # delivered as rows, to show how the option arrived
        options = {**options, "rows": options["columns"]}
    if options.get("nothing"):  # not even a batch with the columns
        return iter(())
    if "threads" in options:
        said(options["threads"], "read")
        return watched(options["threads"])
    if "days" in options:  # one before 4713 BC is a value the target refuses
        return (pa.record_batch({"n": pa.array([d + i for d in options["days"]], pa.date32())})
                for i in range(1000))
    return batches(connection, options)


def batches(connection, options):
    if options.get("odd") == "list":  # what the contract does not allow: no batch
        yield [1, 2, 3]
    if options.get("odd") == "schemas":  # a second batch of another schema
        yield pa.record_batch({"n": [1]})
        yield pa.record_batch({"n": ["x"]})
    if options.get("odd") == "again":  # a source that answers every page alike
        yield pa.record_batch({"n": [1, 2, 3]})
        yield pa.record_batch({"n": [1, 2, 3]})
        return
    if "records" in options:  # objects, a column per key
        yield pa.RecordBatch.from_pylist(options["records"])
        return
    if "meta" in options:  # the column with its Arrow field's metadata
        n = pa.array(options.get("rows", [1, 2, 3]))
        yield pa.record_batch([n], schema=pa.schema([pa.field("n", n.type, metadata=options["meta"])]))
        return
    yield pa.record_batch({"n": options.get("rows", [1, 2, 3])})
    if options.get("fail") == "deep":
        leak(connection)


def watched(path):
    try:
        for n in range(3):
            said(path, "batch")
            yield pa.record_batch({"n": [n]})
    finally:
        said(path, "closed")


def said(path, what):
    with open(path, "a") as f:
        f.write(f"{what} {threading.current_thread().name}\n")


def leak(connection):
    password = unquote(re.match(r"\w+://[^:]*:(.*)@", connection["url"], re.S)[1])  # urlsplit drops a newline
    odbc = re.search(r"PWD\s*=\s*\{?([^;}]*)", connection.get("string", ""), re.I)  # unbraced, as a driver may
    raise RuntimeError(f"cannot connect with {connection} as {password}, token {connection['token']}"
                       + (f", password {odbc[1]}" if odbc else ""))


class Unreadable(Exception):
    def __str__(self):  # as a binding's exception may, whose text is read from a handle already closed
        raise RuntimeError("the handle is closed")
