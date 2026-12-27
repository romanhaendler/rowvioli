"""Which table feeds which, as OpenLineage events: from the sources over the mirrors to the views, dbt's models and its
exposures (decision 68). Tables only; the rows are `why`'s. The mirrors come from `_rowvioli.tables`, the views from the
catalog, the rest from dbt's manifest.json, which needs no compiled SQL for this."""
import uuid
from datetime import datetime, timezone

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from .question import asked

VIEWS = """SELECT DISTINCT bn.nspname, b.relname, vn.nspname, v.relname
  FROM pg_rewrite r JOIN pg_class v ON v.oid = r.ev_class JOIN pg_namespace vn ON vn.oid = v.relnamespace
    JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid AND d.refclassid = 'pg_class'::regclass
    JOIN pg_class b ON b.oid = d.refobjid AND b.oid <> v.oid JOIN pg_namespace bn ON bn.oid = b.relnamespace
  WHERE v.relkind IN ('v', 'm') AND b.relkind IN ('r', 'p', 'f', 'v', 'm') AND vn.nspname NOT IN ('_rowvioli', 'information_schema')
    AND vn.nspname !~ '^pg_' AND bn.nspname <> 'information_schema' AND bn.nspname !~ '^pg_'
    AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_class'::regclass AND e.objid = v.oid AND e.deptype = 'e')"""


def openlineage(connection, server, manifest=None):
    """{"events": [...], "notes": [...]}, which json can write: an event for each mirror, view, model, seed, snapshot and
    exposure, with what it reads. `server` is the host:port the target's tables are named by; `connection` and `manifest`
    as for `why`."""
    with asked(connection, manifest) as question:
        here, feeds = (f"postgres://{server}", question.database), {}

        def ours(schema, name):
            return here[0], f"{here[1]}.{schema}.{name}"
        views = [(ours(s, n), ours(vs, vn)) for s, n, vs, vn in question.ask(VIEWS)]
        # a mirror's change log and history are the mirror's own: who reads them reads it
        logs = {v[1][:-9] for b, v in views if v[1].endswith("__history") and b[1] == v[1][:-9] + "__log"}
        its = {(here[0], x + end): (here[0], x) for x in logs for end in ("__log", "__history")}
        for base, view in views:
            if view not in its:
                feeds.setdefault(view[1], ([view], set()))[1].add(its.get(base, base))
        for name, table, reads in built(manifest or {}, *here):
            # dbt's word on a view of its own is the wider one: it knows the models that are no relation
            feeds[name] = ([table] if table else [], {its.get(r, r) for r in reads})
        if question.allowed():
            for source, table, schema, name in question.ask(
                    "SELECT source, source_table, target_schema, target_table FROM _rowvioli.tables WHERE enabled"):
                # the server of a source is part of its connection, which only a worker's key opens
                feeds[ours(schema, name)[1]] = ([ours(schema, name)], {(source, table)})
        else:
            question.notes.append("this role may not read _rowvioli.tables, or there is none: the sources of the mirrors "
                                  "are missing")
        return {"events": [event(name, reads - set(made), made) for name, (made, reads) in sorted(feeds.items())],
                "notes": question.notes}


def event(name, reads, made):
    """A finished run, though nothing ran: the events OpenLineage has for that, OpenMetadata, Google and Amazon leave out."""
    def named(tables):
        return [{"namespace": n, "name": t} for n, t in sorted(tables)]
    return {"eventType": "COMPLETE", "eventTime": datetime.now(timezone.utc).isoformat(), "run": {"runId": str(uuid.uuid4())},
            "job": {"namespace": "rowvioli", "name": name}, "inputs": named(reads), "outputs": named(made),
            "producer": "https://github.com/romanhaendler/rowvioli",
            "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"}


def built(manifest, namespace, database):
    """(name, its table or None, the tables it reads) of what dbt builds and of its exposures. An ephemeral model is no
    table: who reads it reads what it reads."""
    nodes = {**manifest.get("nodes", {}), **manifest.get("sources", {})}

    def called(n):
        name = n.get("identifier") or n.get("alias") or n["name"]
        return namespace, f"{n.get('database') or database}.{n['schema']}.{name}"

    def ephemeral(n):
        return n.get("config", {}).get("materialized") == "ephemeral"

    def read(n):
        out = set()
        for parent in n.get("depends_on", {}).get("nodes", []):
            if (p := nodes.get(parent)) is not None:
                out |= read(p) if ephemeral(p) else {called(p)}
        try:  # a table named in the SQL without ref() or source()
            tables = parse_one(n.get("compiled_code") or "SELECT 1", read="postgres").find_all(exp.Table)
        except SqlglotError:
            tables = ()
        for t in tables:
            if isinstance(t.this, exp.Identifier) and t.db and not t.db.lower().startswith(("pg_", "information_schema")):
                name = ".".join(i.name if i.args.get("quoted") else i.name.lower() for i in (t.args["db"], t.this))
                out.add((namespace, f"{t.catalog or database}.{name}"))
        return out
    for n in nodes.values():
        if n["resource_type"] in ("model", "seed", "snapshot") and not ephemeral(n):
            yield called(n)[1], called(n), read(n)
    for n in manifest.get("exposures", {}).values():
        yield n.get("label") or n["name"], None, read(n)
