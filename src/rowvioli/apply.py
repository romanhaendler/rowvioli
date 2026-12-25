"""Write the definition into the target. Needs no source and no driver for one."""
import base64
import json
import os
from importlib.resources import files

import adbc_driver_postgresql.dbapi as adbc

from . import definition, reason, seal, target


def apply(directory, key_file, init=False):
    sources, tables, digest = definition.read(directory, os.environ)
    project = definition.project(directory)
    try:
        public = seal.public_key(key_file)
    except OSError as e:
        raise SystemExit(f"public key {key_file}: {e.strerror}; `rowvioli key new` creates it, or pass --key <file>")
    except Exception:
        raise SystemExit(f"{key_file} holds no public key")
    for s in sources:
        s["connection"] = base64.b64encode(seal.seal(public, s["name"], s["connection"])).decode()
        s["key_id"] = seal.key_id(public)
    try:
        conn = target.connect()
    except SystemExit as e:
        if not init or e.code != target.NO_SCHEMA:
            raise
        conn = target.connect(init=True)
        print("the schema _rowvioli is ready in the target")
    # a changed target name moves nothing: say so, so that no stale mirror is left behind unknowingly
    rows = target.sql(conn, "SELECT source, source_table, target_schema, target_table, enabled FROM _rowvioli.tables")
    old = {(src, tbl): f"{schema}.{name}" for src, tbl, schema, name, _ in rows}
    changed = []
    for t in tables:
        was, now = old.get((t["source"], t["source_table"])), f"{t['target_schema']}.{t['target_table']}"
        if was not in (None, now):
            changed.append(f"{t['source']}: {t['source_table']}: target name changes from {was} to {now}; the old "
                           f"tables ({was}, its __log and __history) stay where they are")
    # a wrong or partial directory disables the rest and empties its connections: say what goes, names if few
    gone = [sorted({n for (n,) in target.sql(conn, "SELECT name FROM _rowvioli.sources WHERE enabled")}
                   - {s["name"] for s in sources}),
            sorted({f"{src}: {tbl}" for src, tbl, _, _, enabled in rows if enabled}
                   - {f"{t['source']}: {t['source_table']}" for t in tables})]
    if any(gone):
        changed.append("disabled, since no longer in the definition: " + " and ".join(
            f"{len(names)} {kind}" + (f" ({', '.join(names)})" if len(names) <= 5 else "")
            for kind, names in zip(("sources", "tables"), gone) if names))
    if project:  # somebody may have set another value by SQL, so each change is said
        running, keep = target.sql(conn, "SELECT max_running, extract(epoch FROM runs_keep)::bigint FROM _rowvioli.meta")[0]
        for k, was, now in (("max_running", running, project["max_running"]),
                            ("runs_keep", keep, definition.seconds(project["runs_keep"]))):
            if was != now:
                changed.append(f"{k} changes from " + " to ".join(
                    definition.duration(v) if k == "runs_keep" else str(v) for v in (was, now)))
    payload = json.dumps({"sources": sources, "tables": tables, "definition": digest, "project": project and project | {
        "runs_keep": definition.interval(project["runs_keep"], definition.PROJECT, "runs_keep")}}, default=str)
    try:
        target.transaction(conn, files(__package__).joinpath("sql/apply.sql").read_text(), [payload])
    except adbc.Error as e:  # Postgres names what it refused, for example a time zone it does not know
        raise SystemExit("the target refused the definition, nothing was changed: "
                         + reason.WRAPPER.sub("", str(e)).split("\n")[0])
    print(*map(reason.plain, changed), sep="\n", end="\n" if changed else "")  # an old name may hold a control character
    print(f"applied {len(sources)} sources with {len(tables)} tables")
