"""Why does this row say this? The rows of the base tables it was made from, proven, and the changes of them that moved
it, each with its run. And the other way round: what does this row of a base table touch? (Decision 66.)

The views in the database and the models of a dbt project are put together to one query from the base tables to the row.
That query is run three ways: rewritten, which gives the makers (`makers`); over the makers alone, which must give the
same row again and is the proof; and over the base tables as they were after each run, from rowvioli's change logs,
which shows the run that moved the row. Everything is asked in one read-only transaction, and nothing is written."""
import contextlib
import json
import re
from decimal import Decimal

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from .makers import PLACE, Unsupported, makers, name

SHOWN = 20    # changed rows of one change that are listed, and tried alone
ROWS = 10     # rows explained at once; more are refused, each has its own makers and past
MOMENTS = 200  # publishes looked at, the newest

# to_regclass finds a name as the session does; a primary key is what names a row, and what rowvioli gives a mirror
RELATION = """SELECT jsonb_build_object('schema', n.nspname, 'name', c.relname, 'kind', c.relkind,
  'columns', (SELECT jsonb_agg(jsonb_build_array(attname, format_type(atttypid, atttypmod)) ORDER BY attnum)
                FROM pg_attribute WHERE attrelid = c.oid AND attnum > 0 AND NOT attisdropped),
  'key', (SELECT jsonb_agg(a.attname ORDER BY k.n) FROM pg_index i, unnest(i.indkey::int2[]) WITH ORDINALITY k(attnum, n),
                 pg_attribute a WHERE i.indrelid = c.oid AND i.indisprimary AND a.attrelid = c.oid AND a.attnum = k.attnum),
  'logged', (SELECT jsonb_agg(attname) FROM pg_attribute WHERE attnum > 0 AND NOT attisdropped
                AND attrelid = to_regclass(format('%I.%I', n.nspname, c.relname || '__history'))
                AND to_regclass(format('%I.%I', n.nspname, c.relname || '__log')) IS NOT NULL))::text
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = to_regclass({})"""


class Unknown(Exception):
    """What was asked for is not there, or cannot be read as asked. The message says what to do."""


def why(connection, relation, where=None, since=None, manifest=None):
    """The answer as a dict that json can write (docs/lineage.md has its form).

    `connection` is any DB-API connection to the database (psycopg, ADBC) that is in no transaction of its own.
    `relation` is a table or view, `schema.name`, or the name of a model or test in `manifest`, the dict read from dbt's
    target/manifest.json. `where` picks the row, {column: value}. `since`, a moment as Postgres reads one, or a time
    ago such as 7d, asks for the changes from then on."""
    with asked(connection, manifest) as question:
        return question.answer(relation, where or {}, since)


def touches(connection, table, where, manifest=None):
    """What the rows of a base table with the values `where` are makers of, as a dict that json can write: the rows of
    every view above the table, and with dbt's `manifest` of every model and test. A test's rows are its failures."""
    with asked(connection, manifest) as question:
        return question.touched(table, where)


@contextlib.contextmanager
def asked(connection, manifest):
    """A Question in a read-only transaction of its own."""
    with connection.cursor() as cursor:
        def ask(query):
            cursor.execute(query)
            return cursor.fetchall()
        # one snapshot for all, so that the makers are those of the row; fails in a transaction that asked something
        cursor.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        try:
            # the planner takes a row's makers for one row, and would compute the query again for each of them
            cursor.execute("SET LOCAL enable_nestloop = off")
            cursor.execute("SET LOCAL jit = off")
            # so that the catalog writes SQL in one way: other settings quote the names of types and double a backslash
            cursor.execute("SET LOCAL quote_all_identifiers = off")
            cursor.execute("SET LOCAL standard_conforming_strings = on")
            yield Question(ask, cursor.execute, manifest)
        finally:
            cursor.execute("ROLLBACK")


class Question:
    def __init__(self, ask, execute, manifest):
        self.ask, self.execute = ask, execute
        self.relations, self.leaves, self.models, self.notes = {}, {}, {}, []
        nodes = [n for n in (manifest or {}).get("nodes", {}).values() if n["resource_type"] in ("model", "test")]
        self.named = {}
        for n in nodes:
            self.named.setdefault(n["name"], []).append(n)
        self.built = {(n["schema"], n.get("alias") or n["name"]): n for n in nodes if n["resource_type"] == "model"}

    # what a name stands for

    def relation(self, text):
        """What the catalog knows of a table or view, None where there is none."""
        if text not in self.relations:
            found = self.ask(RELATION.format(literal(text)))
            r = json.loads(found[0][0]) if found else None
            if r and r["kind"] in "vm":
                # without a search path the definition names every schema
                [(path,)] = self.ask("SELECT current_setting('search_path')")
                self.execute("SET LOCAL search_path = ''")
                [(r["sql"],)] = self.ask(f"SELECT pg_get_viewdef({literal(quoted(r))}::regclass)")
                self.execute(f"SELECT set_config('search_path', {literal(path)}, true)")
            elif r and (node := self.built.get((r["schema"], r["name"]))):
                r["sql"] = compiled(node)
            self.relations[text] = r
        return self.relations[text]

    def start(self, text):
        """(the query that gives what `text` names, the table it is stored in or None)."""
        nodes = self.named.get(text, [])
        if len(nodes) > 1:
            raise Unknown(f"{text} is the name of {len(nodes)} nodes of the dbt project: give schema.table")
        if nodes and nodes[0]["resource_type"] == "test":
            return parse(compiled(nodes[0]), text), None
        if nodes:
            text = f"{quote(nodes[0]['schema'])}.{quote(nodes[0].get('alias') or text)}"
        if (r := self.relation(text)) is None and nodes:  # ephemeral, or not built yet
            return parse(compiled(nodes[0]), text), None
        if r is None:
            raise Unknown(f"{text} is no table or view that this role sees, and no model or test "
                          + ("of the dbt project" if self.named else "is known without dbt's manifest.json"))
        return exp.select("*").from_(exp.to_table(quoted(r), dialect="postgres")), r if r["kind"] != "v" else None

    def together(self, query):
        """`query` with its tables looked up: those with a definition are put into WITH, in the order they need each
        other; the others are the leaves, which `whole` gives a content."""
        ready, path = [], []

        def need(q):
            tables = [node for scope in traverse_scope(q) for node, source in scope.selected_sources.values()
                      if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)]
            found = []
            for node in tables:
                text = exp.Table(**{k: node.args[k].copy() for k in ("this", "db", "catalog") if node.args.get(k)}
                                 ).sql("postgres")
                if (r := self.relation(text)) is None:
                    raise Unknown(f"{text}, which the SQL reads, is no table or view that this role sees")
                node.set("this", name(r["name"]))
                node.set("db", name(r["schema"]))
                node.set("catalog", None)
                found.append((r["schema"], r["name"], r))
            schema = {}
            for s, n, r in found:
                schema.setdefault(s, {})[n] = dict(r["columns"] or [])
            # the catalog's names are as they are: normalized, "Name" would become name
            q = qualify(q, schema=MappingSchema(schema, dialect="postgres", normalize=False), dialect="postgres",
                        validate_qualify_columns=False, quote_identifiers=True)
            for node in list(q.find_all(exp.Table)):
                if not node.db:
                    continue
                full = f"{node.db}.{node.name}"
                r = next(r for s, n, r in found if (s, n) == (node.db, node.name))
                if "sql" not in r:
                    self.leaves[full] = r
                elif full in path:
                    raise Unknown(f"the compiled SQL of {full} reads {full} itself, as an incremental model's does: "
                                  "`dbt compile --full-refresh` writes the SQL that builds it whole")
                elif full not in [n for n, _ in ready]:
                    path.append(full)
                    ready.append((full, need(parse(r["sql"], full))))
                    path.pop()
                node.set("this", name(full))
                node.set("db", None)
            return q
        q = need(query)
        # `ready` appends a definition after those it needs
        own = q.args.get("with_")
        q.set("with_", exp.With(expressions=[
            exp.CTE(this=body, alias=exp.TableAlias(this=name(n)), materialized=False) for n, body in ready
        ] + (own.expressions if own else [])) if ready or own else None)
        return q

    # the query over other contents of the leaves

    def whole(self, query, contents=None):
        """The text of `query` with each leaf in its WITH: the table, or the SELECT `contents` has for it."""
        leaves = ", ".join(f"{quote(n)} AS {'' if '#' in n else 'NOT '}MATERIALIZED ({body})"
                           for n, body in {**{n: self.table(n) for n in self.leaves}, **(contents or {})}.items())
        q = query.copy()
        own = q.args.get("with_")
        q.set("with_", None)
        rest = ", ".join(c.sql("postgres") for c in own.expressions) if own else ""
        both = ", ".join(filter(None, [leaves, rest]))
        return (f"WITH {both} " if both else "") + q.sql("postgres")

    def table(self, leaf):
        r = self.leaves[leaf]
        return f"SELECT *{'' if r['key'] else ', tableoid::regclass::text AS _table, ctid::text AS _ctid'} FROM {quoted(r)}"

    def place(self, leaf, alias=None):
        """What names a row of a leaf: its primary key, or where it lies."""
        key = self.leaves[leaf]["key"]
        t = f"{alias}." if alias else ""
        return "jsonb_build_object({})".format(", ".join(f"{literal(k)}, {t}{quote(k)}" for k in key) if key else
                                               f"'_table', {t}_table, '_ctid', {t}_ctid")

    def among(self, leaf, found):
        """That a row `t` of a leaf is one of the places in `found`; by the key's own types, which are faster and have
        the index."""
        r = self.leaves[leaf]
        types = dict(map(tuple, r["columns"]))
        if not r["key"]:
            return f"{self.place(leaf, 't')} IN (SELECT {PLACE} FROM {found})"
        return "({}) IN (SELECT {} FROM {})".format(
            ", ".join(f"t.{quote(k)}" for k in r["key"]),
            ", ".join(f"({PLACE} ->> {literal(k)})::{types[k]}" for k in r["key"]), found)

    def rows(self, contents=None, limit=None):
        """The rows asked for over `contents`, as texts of json."""
        return {r for r, in self.ask(f"SELECT DISTINCT {ROW} FROM ({self.whole(self.query, contents)}) z {self.cond}"
                                     + (f" LIMIT {limit}" if limit else ""))}

    def found(self, use, contents=None):
        """The rows asked for as `row`, once for each maker from one use of a table, its `_place`, which an outer
        join leaves null."""
        columns = ", ".join(f"z.{quote(c)}" for c in self.columns)
        return (f"SELECT DISTINCT (SELECT to_json(r) FROM (SELECT {columns}) r)::text AS row, z.{PLACE} FROM "
                f"({self.whole(use.query, contents)}) z {self.cond}")

    def places_of(self, leaf, contents):
        """The places of a leaf's rows that are makers over `contents`."""
        return " UNION ALL ".join(f"SELECT {PLACE} FROM ({self.found(u, contents)}) f"
                                  for u in self.uses if u.table.name == leaf)

    # the answer

    def answer(self, relation, where, since):
        query, table = self.start(relation)
        try:
            self.query = self.together(query)
        except SqlglotError as e:
            raise Unknown(f"the SQL behind {relation} cannot be read: {str(e).splitlines()[0]}") from None
        columns = self.query.named_selects
        if gone := [c for c in where if c not in columns]:
            raise Unknown(f"{relation} has no column {', '.join(gone)}; it has {', '.join(columns)}")
        self.cond = "WHERE " + " AND ".join(
            f"z.{quote(c)} " + ("IS NULL" if v is None else f"= {literal(v)}") for c, v in where.items()) if where else ""
        self.columns, self.where = columns, where
        now = sorted(self.rows(limit=ROWS + 1))
        if len(now) > ROWS:
            raise Unknown(f"more than {ROWS} rows of {relation} match: pick with column=value, the first is {now[0]}")
        made = self.made_of()
        out = {"relation": relation, "where": where, "rows": [{"row": loads(row), **made(row)} for row in now]}
        if table and "sql" in table:
            stored = {r for r, in self.ask(f"SELECT DISTINCT {ROW} FROM {quoted(table)} z {self.cond} LIMIT {ROWS + 1}")}
            stored, true = [loads(r) for r in sorted(stored)], [r["row"] for r in out["rows"]]
            if any(r not in true for r in stored) or any(r not in stored for r in true):
                out["stored"] = [r for r in stored if r not in true]  # built before the last change below it, or by another SQL
        if since is not None:
            out["changes"] = self.changes(set(now), since)
        return {**out, "notes": self.notes}

    def made_of(self):
        """A function that gives for a row its makers and whether they prove it."""
        try:
            self.uses = makers(self.query, lambda t: parse_one(self.place(t.name), read="postgres"), self.where)
        except Unsupported as e:
            self.uses = []
            self.notes.append(f"the rows it was made from cannot be told: no rule for {e}")
            return lambda row: {"proven": False, "made_of": None}
        # the proof: the same query, where each use of a table has the makers of that use and no other row
        alone, contents = self.query.copy(), {}
        followed = {u.number for u in self.uses}
        for n, t in enumerate(list(alone.find_all(exp.Table))):
            if t.name in self.leaves:
                leaf, own = t.name, f"{t.name}#{n}"
                t.set("this", name(own))
                contents[own] = f"SELECT * FROM ({self.table(leaf)}) t WHERE " + (
                    self.among(leaf, f"_made{n}") if n in followed else "false")
        proof = f"SELECT {ROW} AS row FROM ({self.whole(alone, contents)}) z {self.cond}"

        def made(row):  # each on its own: among the makers of another row a missing one would go unseen
            found = "".join(f"_made{u.number} AS MATERIALIZED (SELECT * FROM ({self.found(u)}) f WHERE row = {literal(row)} "
                            f"AND {PLACE} IS NOT NULL), " for u in self.uses)
            by_leaf, proven = {}, False
            for leaf, place in self.ask(f"WITH {found} _proof AS MATERIALIZED ({proof}) SELECT DISTINCT NULL, NULL FROM "
                                        f"_proof WHERE row = {literal(row)}" + "".join(
                                            f" UNION ALL SELECT {literal(u.table.name)}, {PLACE}::text FROM _made{u.number}"
                                            for u in self.uses)):
                if leaf is None:
                    proven = True
                else:
                    by_leaf.setdefault(leaf, set()).add(place)
            return {"proven": proven, "made_of": [
                {"table": leaf, "count": len(places), "rows": [loads(p) for p in sorted(places)]}
                for leaf, places in sorted(by_leaf.items())]}
        return made

    # the other way round

    def touched(self, table, where):
        leaf = self.relation(table)
        if leaf is None or "sql" in leaf:
            raise Unknown(f"{table} is " + ("made by SQL: ask about a row of a table it is made from" if leaf else
                                            "no table that this role sees"))
        if gone := [c for c in where if c not in dict(leaf["columns"])]:
            raise Unknown(f"{table} has no column {', '.join(gone)}")
        full = f"{leaf['schema']}.{leaf['name']}"
        cond = " AND ".join(f"{quote(c)} " + ("IS NULL" if v is None else f"= {literal(v)}") for c, v in where.items())
        if not cond:
            raise Unknown("say which row as column=value")
        [(count,)] = self.ask(f"SELECT count(*) FROM {quoted(leaf)} WHERE {cond}")
        out = []
        for kind, text, query in self.above(quoted(leaf)):
            self.leaves, self.cond = {}, ""
            try:
                self.query = self.together(query() if callable(query) else query)
                if full not in self.leaves:
                    continue
                uses = makers(self.query, lambda t: parse_one(self.place(t.name), read="postgres"),
                              only=lambda t: parse_one(cond if t.name == full else "false", read="postgres"))
            except (Unknown, Unsupported, SqlglotError) as e:
                self.notes.append(f"{text} is not looked at: " + ("no rule for " if isinstance(e, Unsupported) else "")
                                  + str(e).splitlines()[0])
                continue
            self.columns = self.query.named_selects
            if rows := [u for u in uses if u.table.name == full]:
                rows = self.ask(f"SELECT row, count(*) OVER () FROM ({' UNION '.join(self.touched_by(u) for u in rows)}) t "
                                f"ORDER BY 1 LIMIT {ROWS}")
            if rows:
                out.append({"relation": text, "kind": kind, "count": rows[0][1], "rows": [loads(r) for r, _ in rows]})
        return {"table": table, "where": where, "count": count, "touches": out, "notes": self.notes}

    def touched_by(self, use):
        return f"SELECT row FROM ({self.found(use)}) f WHERE {PLACE} IS NOT NULL"

    def above(self, table):
        """(kind, name, query) of what may be made from a table: the models and tests of dbt, and the views."""
        for nodes in self.named.values():
            for node in nodes:
                if node.get("config", {}).get("materialized") != "ephemeral":  # those are inside the others
                    test = node["resource_type"] == "test"
                    text = node["name"] if test else f"{node['schema']}.{node.get('alias') or node['name']}"
                    yield node["resource_type"], text, lambda node=node, text=text: parse(compiled(node), text)
        for schema, view in self.ask(f"""WITH RECURSIVE above(oid) AS (
                SELECT {literal(table)}::regclass::oid UNION SELECT r.ev_class FROM above a JOIN pg_depend d
                    ON d.refobjid = a.oid AND d.refclassid = 'pg_class'::regclass AND d.classid = 'pg_rewrite'::regclass
                  JOIN pg_rewrite r ON r.oid = d.objid)
                SELECT n.nspname, c.relname FROM above a JOIN pg_class c ON c.oid = a.oid JOIN pg_namespace n
                    ON n.oid = c.relnamespace WHERE c.relkind IN ('v', 'm') ORDER BY 1, 2"""):
            if (schema, view) not in self.built:
                yield "view", f"{schema}.{view}", exp.select("*").from_(
                    exp.to_table(quoted({"schema": schema, "name": view}), dialect="postgres"))

    # the past

    def changes(self, now, since):
        """The publishes since `since` that changed the rows asked for, newest first."""
        ago = re.fullmatch(r"\d+ ?(s|m|min|h|d|w)", str(since))
        ago = f"now() - {literal(re.sub(r'm$', 'min', str(since)))}::interval" if ago else f"{literal(since)}::timestamptz"
        [(start,)] = self.ask(f"SELECT {MOMENT.format(ago)}")
        self.logs = {n: r for n, r in self.leaves.items() if r["logged"] and r["key"]}
        if silent := sorted(set(self.leaves) - set(self.logs)):
            self.notes.append(f"without a change log, so taken as {'it is' if not silent[1:] else 'they are'} now: "
                              + ", ".join(silent))
        # further back a log knows nothing, or lacks rows without a sign, and a past put together from it would be wrong
        begins = [(first, n, "has its first row then") for n in self.logs for first, in self.ask(
            f"SELECT {MOMENT.format('min(_loaded_at)')} FROM {self.log(n)}") if first]
        begins += [(first, n, "forgets what ended before (log_keep)") for n, first in self.forgotten().items()]
        if begins and max(begins)[0] > start:
            start, n, does = max(begins)
            self.notes.append(f"changes are known from {start} on: the change log of {n} {does}")
        moments = {}
        for n in self.logs:
            for moment, run in self.ask(f"SELECT DISTINCT {MOMENT.format('_loaded_at')}, _run FROM {self.log(n)} "
                                        f"WHERE _loaded_at > {literal(start)}"):
                moments.setdefault(moment, {})[n] = run
        order = sorted(moments)
        if len(order) > MOMENTS:
            self.notes.append(f"{len(order)} publishes since then, the newest {MOMENTS} are looked at")
            order = order[-MOMENTS - 1:]
            start = order.pop(0)
        self.moved = {n: self.ask(f"SELECT DISTINCT {', '.join(quote(k) + '::text' for k in r['key'])} "
                                  f"FROM {self.log(n)} WHERE _loaded_at > {literal(start)} LIMIT 1001")
                      for n, r in self.logs.items()}
        out, after = [], now
        for moment, before_it in zip(reversed(order), reversed([start, *order[:-1]])):
            before = self.rows(self.state(before_it))
            if before != after:
                out.append(self.change(moment, before_it, moments[moment], before, after))
            after = before
        return out

    def forgotten(self):
        """{leaf: the moment before which its change log is not complete}, for the leaves with `log_keep`."""
        # asked of the catalog first: an error would end the transaction
        [(allowed,)] = self.ask("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE "
                                "n.nspname = '_rowvioli' AND c.relname = 'tables' AND "
                                "has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')")
        if not allowed:
            if self.logs:
                self.notes.append("this role may not read _rowvioli.tables: where a table has log_keep, changes before "
                                  "it may be missing")
            return {}
        return {n: first for s, t, first in self.ask(
            f"SELECT target_schema, target_table, {MOMENT.format('now() - log_keep')} FROM _rowvioli.tables "
            "WHERE log_keep IS NOT NULL") if (n := f"{s}.{t}") in self.logs}

    def log(self, leaf):
        r = self.leaves[leaf]
        return f"{quote(r['schema'])}.{quote(r['name'] + '__log')}"

    def state(self, moment, moved=(), then=None):
        """The leaves as they were right after `moment`, but the rows `moved`, (leaf, place), as they were after `then`."""
        out = {}
        for n, r in self.logs.items():
            history = f"{quote(r['schema'])}.{quote(r['name'] + '__history')}"
            typed = ", ".join(f"{quote(c)}::{type} AS {quote(c)}" if c in r["logged"] else f"NULL::{type} AS {quote(c)}"
                              for c, type in r["columns"])

            def at(m):
                return f"_valid_from <= {literal(m)} AND (_valid_to > {literal(m)} OR _valid_to IS NULL)"
            types = dict(map(tuple, r["columns"]))
            if len(self.moved[n]) > 1000:
                body = f"SELECT {typed} FROM {history} WHERE {at(moment)}"
            else:  # the mirror has the rows that never changed since the start, the view is asked for the others' keys
                key = ", ".join(quote(k) for k in r["key"])
                values = ", ".join("(" + ", ".join(f"{literal(v)}::{types[k]}" for k, v in zip(r["key"], row)) + ")"
                                   for row in self.moved[n])
                body = f"SELECT {', '.join(quote(c) for c, _ in r['columns'])} FROM {quoted(r)}"
                if values:
                    body += (f" WHERE ({key}) NOT IN ({values}) UNION ALL "
                             f"SELECT {typed} FROM {history} WHERE {at(moment)} AND ({key}) IN ({values})")
            if places := [place for leaf, place in moved if leaf == n]:
                mine = f"{self.place(n)} IN ({', '.join(literal(place) + '::jsonb' for place in places)})"
                body = (f"SELECT * FROM ({body}) b WHERE NOT ({mine}) UNION ALL "
                        f"SELECT {typed} FROM {history} WHERE {at(then)} AND {mine}")
            out[n] = body
        return out

    def change(self, moment, before_it, runs, before, after):
        """What one publish did to the rows asked for, and the changed rows of the leaves that did it."""
        listed, counts = [], {}
        for n in runs:
            [(count,)] = self.ask(f"SELECT count(*) FROM {self.log(n)} WHERE _loaded_at = {literal(moment)}")
            makers_only = ""
            if count > SHOWN and any(u.table.name == n for u in self.uses):
                makers_only = (f"AND {self.place(n, 'l')} IN ({self.places_of(n, self.state(before_it))} UNION ALL "
                               f"{self.places_of(n, self.state(moment))})")
            rows = self.logged(n, moment, makers_only)
            if not rows and makers_only:  # one whose absence counted is no maker (NOT EXISTS): it may be any
                rows = self.logged(n, moment)
            counts[n] = rows[0][4] if rows else 0
            listed += [(n, row[1], changed(*row[:4])) for row in rows]
        # which of them did it: each alone, on what was before; and those that did, together, must give what came after
        if len(listed) == sum(counts.values()) > 1:
            did = []
            for n, place, row in listed:
                alone = self.rows(self.state(before_it, [(n, place)], moment))
                row["alone"] = [loads(r) for r in sorted(alone - before)]
                if alone != before:
                    did.append((n, place, row))
            if did and (len(did) == len(listed) or self.rows(
                    self.state(before_it, [(n, place) for n, place, _ in did], moment)) == after):
                listed, counts = did, {n: sum(leaf == n for leaf, _, _ in did) for n in runs}
            if len(listed) == 1:
                del listed[0][2]["alone"]  # what came after says it
        return {"at": moment, "before": [loads(r) for r in sorted(before - after)],
                "after": [loads(r) for r in sorted(after - before)],
                "by": [{"table": n, "run": run, "count": counts[n], "rows": [row for leaf, _, row in listed if leaf == n]}
                       for n, run in runs.items() if counts[n]]}

    def logged(self, leaf, moment, condition=""):
        """Rows a publish wrote to a change log: what, the place, the row after and before, and how many there are."""
        r = self.leaves[leaf]
        history = f"{quote(r['schema'])}.{quote(r['name'] + '__history')}"
        return self.ask(
            f"SELECT l._op, {self.place(leaf, 'l')}::text, (to_jsonb(l) - '{{_run,_op,_loaded_at}}'::text[])::text, "
            f"(SELECT to_jsonb(h) - '{{_valid_from,_valid_to}}'::text[] FROM {history} h WHERE "
            f"{' AND '.join(f'h.{quote(k)} = l.{quote(k)}' for k in r['key'])} AND h._valid_to = l._loaded_at LIMIT 1)::text, "
            f"count(*) OVER () FROM {self.log(leaf)} l WHERE l._loaded_at = {literal(moment)} {condition} "
            f"ORDER BY 2 LIMIT {SHOWN}")


ROW = "to_json(z)::text"  # keeps the order of the columns
MOMENT = "to_char(({}) AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"


def changed(op, key, new, old):
    """A row of the change log: for an update only the columns that differ."""
    key, new, old = loads(key), loads(new), loads(old) if old else None
    if op == "D":
        return {"op": op, "key": key, "before": new, "after": None}
    if old is None:
        return {"op": op, "key": key, "before": None, "after": new}
    differ = [c for c in new if new[c] != old.get(c)]
    return {"op": op, "key": key, "before": {c: old.get(c) for c in differ}, "after": {c: new[c] for c in differ}}


def compiled(node):
    if not (text := node.get("compiled_code")):
        if node.get("language") == "python":
            raise Unknown(f"the dbt model {node['name']} is written in Python, which has no SQL to follow")
        raise Unknown(f"dbt's manifest.json has no compiled SQL of {node['name']}: `dbt compile` writes it")
    return text


def parse(text, what):
    try:
        return parse_one(text, read="postgres")
    except SqlglotError as e:
        raise Unknown(f"the SQL of {what} cannot be read: {str(e).splitlines()[0]}") from None


def loads(text):
    return json.loads(text, parse_float=Decimal)


def quote(text):
    return '"' + text.replace('"', '""') + '"'


def quoted(relation):
    return f"{quote(relation['schema'])}.{quote(relation['name'])}"


def literal(value):
    """A value as text in quotes, which Postgres reads as the type it is compared with."""
    text = str(value).replace("'", "''")
    return f"E'{text}'".replace("\\", "\\\\") if "\\" in text else f"'{text}'"
