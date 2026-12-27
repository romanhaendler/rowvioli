"""Why does this row say this? The rows of the base tables it was made from, proven, and the changes of them that moved
it, each with its run. And the other way round: what does this row of a base table touch? (Decision 66.)

The views in the database and the models of a dbt project are put together to one query from the base tables to the row.
That query is run three ways: rewritten, which gives the makers (`makers`); over the makers alone, which must give the
same row again and is the proof; and over the base tables as they were after each run, from rowvioli's change logs,
which shows the run that moved the row. Everything is asked in one read-only transaction, and nothing is written."""
import contextlib
import json
import re
import time
from decimal import Decimal

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.schema import MappingSchema

from .makers import PLACE, Unsupported, makers, name, numbered, sets, value

SHOWN = 20    # changed rows of one change that are listed, and tried alone
MATCHED = 1000  # rows that may match in the past
KEYS = 100_000  # makers of one table that are listed; the count has them all
BYTES = 10_000_000  # of their keys, which the proof takes as constants; above, the database finds them again
ROWS = 10     # rows explained at once; more are refused, each has its own makers and past
MOMENTS = 200  # publishes looked at, the newest

# to_regclass finds a name as the session does; a primary key is what names a row, and what rowvioli gives a mirror
RELATION = """SELECT jsonb_build_object('schema', n.nspname, 'name', c.relname, 'kind', c.relkind,
  'columns', (SELECT jsonb_agg(jsonb_build_array(attname, format_type(atttypid, atttypmod)) ORDER BY attnum)
                FROM pg_attribute WHERE attrelid = c.oid AND attnum > 0 AND NOT attisdropped),
  'key', (SELECT jsonb_agg(a.attname ORDER BY k.n) FROM pg_index i, unnest(i.indkey::int2[]) WITH ORDINALITY k(attnum, n),
                 pg_attribute a WHERE i.indrelid = c.oid AND i.indisprimary AND a.attrelid = c.oid AND a.attnum = k.attnum),
  'above', (SELECT jsonb_agg(inhparent::regclass::text) FROM pg_inherits WHERE inhrelid = c.oid),
  'comments', (SELECT jsonb_object_agg(attname, col_description(attrelid, attnum)) FROM pg_attribute WHERE attnum > 0
                AND col_description(attrelid, attnum) IS NOT NULL
                AND attrelid = to_regclass(format('%I.%I', n.nspname, c.relname || '__log'))),
  'logged', (SELECT jsonb_agg(attname) FROM pg_attribute WHERE attnum > 0 AND NOT attisdropped
                AND attrelid = to_regclass(format('%I.%I', n.nspname, c.relname || '__history'))
                AND to_regclass(format('%I.%I', n.nspname, c.relname || '__log')) IS NOT NULL))::text
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = to_regclass({})"""


class Unknown(Exception):
    """What was asked for is not there, or cannot be read as asked. The message says what to do."""


def why(connection, relation, where=None, since=None, manifest=None):
    """The answer as a dict that json can write (docs/lineage.md has its form).

    `connection` is any DB-API connection to the database (psycopg, ADBC with autocommit) that is in no transaction: it
    would be ended.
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
    if getattr(getattr(connection, "info", None), "transaction_status", 0):  # psycopg's; ours would end it, unsaved
        raise Unknown("the connection is in a transaction, which the question would end: commit it, or give another")
    with connection.cursor() as cursor:
        if hasattr(cursor, "row_factory"):  # psycopg's: dicts would lose columns of one name
            from psycopg.rows import tuple_row
            cursor.row_factory = tuple_row
        def execute(query, fetch=False):
            start = time.monotonic()
            try:
                cursor.execute(query)
                return cursor.fetchall() if fetch else None  # ADBC raises some errors only here
            except Exception as e:
                # a cancel, which is Ctrl+C under ADBC, and a timeout are one SQLSTATE; a timeout takes its time
                e.canceled = getattr(e, "sqlstate", None) == "57014" and not 0 < limit <= time.monotonic() - start + 0.05
                raise

        def ask(query):
            return execute(query, fetch=True)
        # one snapshot for all, so that the makers are those of the row; fails in a transaction that asked something
        cursor.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        try:
            # the planner takes a row's makers for one row, and would compute the query again for each of them
            cursor.execute("SET LOCAL enable_nestloop = off")
            cursor.execute("SET LOCAL jit = off")
            # so that the catalog writes SQL in one way: other settings quote the names of types and double a backslash
            cursor.execute("SET LOCAL quote_all_identifiers = off")
            cursor.execute("SET LOCAL standard_conforming_strings = on")
            cursor.execute("SELECT setting::int FROM pg_settings WHERE name = 'statement_timeout'")
            limit = cursor.fetchone()[0] / 1000
            yield Question(ask, execute, manifest)
        except RecursionError:
            raise Unknown("the SQL is nested too deeply to be followed") from None
        finally:
            cursor.execute("ROLLBACK")


class Refused(Exception):
    """What the database said to a step that can be left out."""

    def __init__(self, error):
        super().__init__(short(error))
        self.late = getattr(error, "sqlstate", None) == "57014"  # a statement_timeout: asked again it comes again


class Question:
    def __init__(self, ask, execute, manifest):
        self.ask, self.execute = ask, execute
        self.relations, self.bodies, self.leaves, self.notes = {}, {}, {}, []
        nodes = [n for n in (manifest or {}).get("nodes", {}).values() if n["resource_type"] in ("model", "test")]
        self.snapshots = [n["name"] for n in (manifest or {}).get("nodes", {}).values() if n["resource_type"] == "snapshot"]
        self.aggregates = frozenset(name for name, in ask("SELECT DISTINCT proname FROM pg_proc WHERE prokind = 'a'"))
        [(self.database,)] = ask("SELECT current_database()")
        self.named = {}
        for n in nodes:
            self.named.setdefault(n["name"], []).append(n)
        self.names, self.texts = {}, {}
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
                r["sql"], r["incremental"] = compiled(node), node.get("config", {}).get("materialized") == "incremental"
            self.relations[text] = r
        return self.relations[text]

    def start(self, text):
        """(what `text` names, a relation or the SQL of a test or model; the SQL for what the database has of it)."""
        nodes = self.named.get(text) or [n for (s, t), n in self.built.items() if f"{s}.{t}" == text]
        if len(nodes) > 1:
            raise Unknown(f"{text} is the name of {len(nodes)} nodes of the dbt project: give schema.table")
        if nodes:
            return self.start_of(nodes[0])
        if (r := self.relation(text)) is None:
            raise Unknown(f"{text} is no table or view that this role sees, and no model or test "
                          + ("of the dbt project" if self.named else "is known without dbt's manifest.json"))
        return r, f"SELECT * FROM {quoted(r)}" if "sql" in r else None

    def start_of(self, node):
        if node["resource_type"] == "test":
            return parse(compiled(node), node["name"]), compiled(node).strip().rstrip(";")
        r = self.relation(quoted({"schema": node["schema"], "name": node.get("alias") or node["name"]}))
        if r is None:  # ephemeral, or not built yet
            return parse(compiled(node), node["name"]), None
        return r, f"SELECT * FROM {quoted(r)}" if "sql" in r else None

    def together(self, start):
        """One query from the base tables to `start`: what has a definition goes into WITH, in the order it is needed;
        the base tables are the leaves, which `whole` gives a content."""
        if isinstance(start, dict) and "sql" not in start:
            start = exp.select("*").from_(exp.to_table(quoted(start), dialect="postgres"))
        q, reads = self.body(start, ()) if isinstance(start, dict) else self.read(start, ())
        q, ready, self.leaves, self.stale = q.copy(), {}, {}, isinstance(start, dict) and start.get("incremental")

        def gather(reads):
            for full, r in reads.items():
                if "sql" not in r:
                    self.leaves[full] = r
                elif full not in ready:
                    self.stale = self.stale or r.get("incremental")
                    body, below = self.body(r, ())
                    gather(below)
                    ready[full] = body
        gather(reads)
        own = q.args.get("with_")
        q.set("with_", exp.With(expressions=[
            exp.CTE(this=body.copy(), alias=exp.TableAlias(this=name(self.short(full))), materialized=False)
            for full, body in ready.items()] + (own.expressions if own else []),
            **{k: own.args.get(k) for k in ("recursive", "search", "cycle") if own}) if ready or own else None)
        for select in q.find_all(exp.Select):
            self.dependent(select)
        unread(q)
        return q

    def body(self, r, path):
        """`read` of the definition of a relation, once for all who ask."""
        full = f"{r['schema']}.{r['name']}"
        if full in path:
            raise Unknown(f"the compiled SQL of {full} reads {full} itself, as an incremental model's does: "
                          "`dbt compile --full-refresh` writes the SQL that builds it whole")
        if full not in self.bodies:
            try:
                self.bodies[full] = self.read(parse(r["sql"], full), (*path, full))
            except (Unknown, SqlglotError) as e:
                self.bodies[full] = e
        if isinstance(self.bodies[full], Exception):
            raise self.bodies[full]
        return self.bodies[full]

    def short(self, full):
        """The name of a relation in the query put together: Postgres cuts a name after 63 bytes."""
        return self.names.setdefault(full, f"_rowvioli_{len(self.names) + 1}")

    def read(self, q, path):
        """(`q` with its tables looked up and its columns named by table, {schema.name: relation} of what it reads)."""
        prepared(q)
        tables = [node for scope in traverse_scope(q) for node, source in scope.selected_sources.values()
                  if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)]
        found, schema = {}, {}
        for node in tables:
            if node.args.get("only") or node.args.get("sample") or isinstance(node.parent, exp.TableSample):
                raise Unknown(f"the SQL reads a part of {node.name} by ONLY or TABLESAMPLE, which is not followed")
            if node.catalog and node.catalog != self.database:
                raise Unknown(f"the SQL reads {node.catalog}.{node.db}.{node.name}, but this is the database {self.database}: "
                              "take the manifest.json that dbt wrote for this one")
            text = exp.Table(**{k: node.args[k].copy() for k in ("this", "db") if node.args.get(k)}
                             ).sql("postgres")
            if (r := self.relation(text)) is None:
                raise Unknown(f"{text}, which the SQL reads, is no table or view that this role sees")
            node.set("this", name(r["name"]))
            node.set("db", name(r["schema"]))
            node.set("catalog", None)
            found[f"{r['schema']}.{r['name']}"] = r
            schema.setdefault(r["schema"], {})[r["name"]] = dict(r["columns"] or [])
        # the catalog's names are as they are: normalized, "Name" would become name
        q = qualify(q, schema=MappingSchema(schema, dialect="postgres", normalize=False), dialect="postgres",
                    validate_qualify_columns=False, quote_identifiers=True)
        settled(q, lambda t: [c for c, _ in found.get(f"{t.db}.{t.name}", {}).get("columns") or []])
        for node in list(q.find_all(exp.Table)):
            if node.db:
                full = f"{node.db}.{node.name}"
                if full not in found:
                    raise Unknown(f"{full} is read in a way that is not followed, such as (a join b) as c")
                node.set("this", name(self.short(full) if "sql" in found[full] else full))
                node.set("db", None)
        for r in found.values():
            if "sql" in r:
                self.body(r, path)
        return q, found

    def dependent(self, select):
        """Adds to a GROUP BY that has the primary key of a leaf the leaf's other columns the SELECT uses. Postgres
        allows them without, but not of the leaf in a WITH, which has no key."""
        if not (group := select.args.get("group")) or sets(group):
            return
        by = {(c.table, c.name) for c in group.expressions if isinstance(c, exp.Column)}
        for t in select.find_all(exp.Table):
            leaf, alias = self.leaves.get(t.name), t.alias_or_name
            if t.parent_select is not select or not leaf or not leaf["key"] or not {(alias, k) for k in leaf["key"]} <= by:
                continue
            for part in [*select.expressions, *(select.args.get(k) for k in ("having", "order"))]:
                for c in part.find_all(exp.Column) if part else ():
                    if c.table == alias and (alias, c.name) not in by and c.name in dict(leaf["columns"]):
                        by.add((alias, c.name))
                        group.append("expressions", exp.column(name(c.name), table=name(alias)))

    # the query over other contents of the leaves

    def whole(self, query, contents=None):
        """The text of `query` with each leaf in its WITH: the table, or the SELECT `contents` has for it."""
        if id(query) not in self.texts:  # asked for each publish again
            self.texts[id(query)] = query, *self.text(query)
        _, short, recursive, rest, main = self.texts[id(query)]
        leaves = ", ".join(f"{quote(new)} AS {'' if '#' in n else 'NOT '}MATERIALIZED "
                           f"({(contents or {}).get(n) or self.table(n)})" for n, new in short.items())
        both = ", ".join(filter(None, [leaves, rest]))
        return (f"WITH {recursive}{both} " if both else "") + main

    def text(self, query):
        """({leaf: its short name}, RECURSIVE or nothing, the text of the WITH of `query`, that of the rest)."""
        q, short = query.copy() if query is self.query else query, {}  # the others are made for this
        for t in q.find_all(exp.Table):
            if not t.db and (t.name in self.leaves or "#" in t.name):
                t.set("this", name(short.setdefault(t.name, f"_rowvioli_base{len(short) + 1}")))
        own = q.args.get("with_")
        q.set("with_", None)
        rest = ", ".join(c.sql("postgres") for c in own.expressions) if own else ""
        for k in ("search", "cycle"):  # they belong to the last
            if own and own.args.get(k):
                rest += " " + own.args[k].sql("postgres")
        return short, "RECURSIVE " if own and own.args.get("recursive") else "", rest, q.sql("postgres")

    def table(self, leaf):
        r = self.leaves[leaf]
        return f"SELECT *{'' if r['key'] else ', tableoid::regclass::text AS _table, ctid::text AS _ctid'} FROM {quoted(r)}"

    def place(self, leaf, alias=None):
        """What names a row of a leaf: its primary key, or where it lies."""
        key = self.leaves[leaf]["key"]
        t = f"{alias}." if alias else ""
        return "jsonb_build_object({})".format(", ".join(f"{literal(k)}, {t}{quote(k)}" for k in key) if key else
                                               f"'_table', {t}_table, '_ctid', {t}_ctid")

    def among(self, leaf, found, one):
        """That a row `t` of a leaf is one of the places in `found`, of which `one` is an example; by the key's own types,
        which are faster and have the index."""
        r = self.leaves[leaf]
        types = dict(map(tuple, r["columns"]))
        # ->> writes arrays, composites and what else is no scalar in json otherwise than their type reads it
        if not r["key"] or any(types[k] == "jsonb" or isinstance(v, (dict, list)) for k, v in loads(one).items()):
            return f"{self.place(leaf, 't')} IN (SELECT {PLACE} FROM {found})"
        return "({}) IN (SELECT {} FROM {})".format(
            ", ".join(f"t.{quote(k)}" for k in r["key"]),
            ", ".join(f"({PLACE} ->> {literal(k)})::{types[k]}" for k in r["key"]), found)

    def rows(self, contents=None, limit=None):
        """The rows asked for over `contents`, as texts of json."""
        return {r for r, in self.ask(f"SELECT DISTINCT {ROW} FROM ({self.whole(self.query, contents)}) z {self.cond}"
                                     + (f" LIMIT {limit}" if limit else ""))}

    def found(self, use, contents=None):
        """The rows asked for as `row`, once for each maker from one use of a table, its place, which an outer
        join leaves null."""
        columns = ", ".join(f"z.{quote(c)}" for c in self.columns)
        return (f"SELECT DISTINCT (SELECT to_json(r.*) FROM (SELECT {columns}) r)::text AS row, z.{PLACE} FROM "
                f"({self.whole(use.query, contents)}) z {self.cond}")

    def places_of(self, leaf, contents):
        """The places of a leaf's rows that are makers over `contents`."""
        return " UNION ALL ".join(f"SELECT {PLACE} FROM ({self.found(u, contents)}) f"
                                  for u in self.uses if u.table.name == leaf)

    # the answer

    def answer(self, relation, where, since):
        start, shown = self.start(relation)
        try:
            self.query = self.together(start)
        except SqlglotError as e:
            raise Unknown(f"the SQL behind {relation} cannot be read: {short(e)}") from None
        columns = self.query.named_selects
        if gone := [c for c in where if c not in columns]:
            raise Unknown(f"{relation} has no column {', '.join(gone)}; it has {', '.join(columns)}")
        self.cond = "WHERE " + " AND ".join(
            f"z.{quote(c)} " + ("IS NULL" if v is None else f"= {literal(v)}") for c, v in where.items()) if where else ""
        self.columns, self.where = columns, where
        try:
            with self.tried():
                now = sorted(self.rows(limit=ROWS + 1))
        except Refused as e:
            raise Unknown(f"the question about {relation} does not run: {e}") from None
        if len(now) > ROWS:
            raise Unknown(f"more than {ROWS} rows of {relation} match: pick with column=value, the first is {now[0]}")
        self.uses = self.followed(where) if now or since is not None else []
        out = {"relation": relation, "where": where, "rows": []}
        for row in now:
            out["rows"].append({"row": loads(row), **self.made_of(row)})
        if shown:
            # a query can have two columns of one name, a relation cannot
            self.compare(relation, f"({shown}\n) z" + ("" if isinstance(start, dict) else f"({', '.join(map(quote, columns))})"), out)
        if since is not None:
            out["changes"] = self.changes(set(now), since)
        return {**out, "notes": self.notes}

    def compare(self, relation, shown, out):
        """What the database itself says of the rows. The proof cannot see where we misread the SQL, this does; and a
        table on the way may have been built before a change below it."""
        try:
            with self.tried():
                there = [loads(r) for r, in self.ask(f"SELECT DISTINCT {ROW} FROM {shown} {self.cond} LIMIT {ROWS + 1}")]
        except Refused as e:
            self.notes.append(f"{relation} itself cannot be compared: {e}")
            return
        true = [r["row"] for r in out["rows"]]
        if any(r not in true for r in there) or any(r not in there for r in true):
            out["stored"] = [r for r in there if r not in true]
            if self.stale:
                self.notes.append("an incremental model is on the way: `dbt compile --full-refresh` writes the SQL that "
                                  "builds it whole")

    @contextlib.contextmanager
    def tried(self):
        """A step whose failure in the database leaves the transaction as it was, and raises Refused."""
        self.execute("SAVEPOINT tried")
        try:
            yield
        except (Unknown, Unsupported, SqlglotError):
            self.execute("ROLLBACK TO SAVEPOINT tried")
            raise
        except Exception as e:  # of any driver
            if getattr(e, "canceled", False):
                raise
            self.execute("ROLLBACK TO SAVEPOINT tried")  # which fails, and says so, where the connection is lost
            raise Refused(e) from None
        self.execute("RELEASE SAVEPOINT tried")

    def followed(self, known, wide=False):
        """The uses of the leaves with the queries for their makers, None where a rule is missing."""
        try:
            return makers(self.query, self.place_of, known, aggregates=self.aggregates, wide=wide)
        except Unsupported as e:
            return self.untold(f"no rule for {e}")

    def untold(self, why):
        self.notes.append(f"the rows it was made from cannot be told: {why}")

    def made_of(self, row):
        """The makers of a row, and whether they prove it."""
        for last in (False, True):
            if self.uses is None:
                break
            try:
                with self.tried():
                    out = self.proof(row)
                if out["proven"] or last:
                    return out
                # a value may be equal in one type and not in another, and a running total need the rows after it
                self.uses = self.followed({}, wide=True)
            except Refused as e:
                # or not fit where it is taken to, as 37.5 not the integer side of a union
                self.uses = self.untold(str(e)) if last or e.late or not self.where else self.followed({})
        return {"proven": False, "made_of": None}

    def place_of(self, table):
        return parse_one(self.place(table.name), read="postgres")

    def proof(self, row):
        found = [(u, f"SELECT {PLACE} FROM ({self.found(u)}) f WHERE row = {literal(row)} AND {PLACE} IS NOT NULL") for u in self.uses]
        by_use, by_leaf = {}, {}
        if found:
            made = ", ".join(f"_made{u.number} AS MATERIALIZED ({sql})" for u, sql in found)
            each = " UNION ALL ".join(f"SELECT {u.number} AS use, {literal(u.table.name)} AS leaf, {PLACE}::text AS place "
                                      f"FROM _made{u.number}" for u, _ in found)
            for use, leaf, place, count in self.ask(
                    f"WITH {made}, _all AS MATERIALIZED ({each}) SELECT use, leaf, place, count FROM (SELECT *, count(*) OVER "
                    f"(PARTITION BY use) AS count, row_number() OVER (PARTITION BY use) AS n FROM _all) a WHERE n <= {KEYS} "
                    "UNION ALL SELECT NULL, leaf, NULL, count(DISTINCT place) FROM _all GROUP BY leaf"):
                if use is None:
                    by_leaf[leaf] = count, []
                else:
                    by_use.setdefault(use, (leaf, count, []))[2].append(place)
        # the same query, where each use of a table has the makers of that use and no other row; each row on its own,
        # as among the makers of another a missing one would go unseen
        alone, contents, sql = self.query.copy(), {}, {u.number: sql for u, sql in found}
        reached = numbered(self.query)[2]
        for n, t in enumerate(list(alone.find_all(exp.Table))):
            if t.name in self.leaves and n in reached:  # one asked for what is absent is read whole
                leaf, own = t.name, f"{t.name}#{n}"
                t.set("this", name(own))
                _, count, places = by_use.get(n, (leaf, 0, []))
                # as constants: of a query's result the planner thinks that it is one row, and computes sums in a loop
                contents[own] = f"SELECT * FROM ({self.table(leaf)}) t WHERE " + ("false" if not count else self.among(
                    leaf, f"({sql[n]}) m" if count > len(places) or sum(map(len, places)) > BYTES
                    else f"unnest({array(places)}::jsonb[]) AS m({PLACE})", places[0]))
        proven = bool(self.ask(f"SELECT 1 FROM (SELECT {ROW} AS row FROM ({self.whole(alone, contents)}) z {self.cond}) p "
                               f"WHERE row = {literal(row)} LIMIT 1"))
        for leaf, _, places in by_use.values():
            by_leaf[leaf][1].extend(places)
        return {"proven": proven, "made_of": [{"table": leaf, "count": count, "rows": [
            loads(place) for place in sorted(set(places))[:KEYS]]} for leaf, (count, places) in sorted(by_leaf.items())]}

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
        if leaf["above"]:
            self.notes.append(f"{full} is a partition or child of {', '.join(leaf['above'])}: what is made from that is "
                              "found by asking about it")
        if self.snapshots:
            self.notes.append(f"dbt's snapshots are not looked at: {', '.join(self.snapshots)}")
        for kind, text, start in self.above(quoted(leaf)):
            self.cond = ""
            try:
                with self.tried():
                    self.query = self.together(start())
                    if full not in self.leaves:
                        continue
                    self.columns = self.query.named_selects
                    uses = makers(self.query, self.place_of, aggregates=self.aggregates, only=lambda t: parse_one(
                        cond, read="postgres") if t.name == full else None)
                    if rows := uses:
                        rows = self.ask(f"SELECT row, count(*) OVER () FROM ({' UNION '.join(map(self.touched_by, uses))}) t "
                                        f"ORDER BY 1 LIMIT {ROWS}")
            except (Unknown, Unsupported, SqlglotError, Refused, RecursionError) as e:
                self.notes.append(f"{text} is not looked at: " + ("no rule for " if isinstance(e, Unsupported) else "") + short(e))
                continue
            if rows:
                out.append({"relation": text, "kind": kind, "count": rows[0][1], "rows": [loads(r) for r, _ in rows]})
        return {"table": table, "where": where, "count": count, "touches": out, "notes": self.notes}

    def touched_by(self, use):
        return f"SELECT DISTINCT row FROM ({self.found(use)}) f WHERE {PLACE} IS NOT NULL"

    def above(self, table):
        """(kind, name, function that gives its start) of what may be made from a table: the models and tests of dbt, and the views."""
        for nodes in self.named.values():
            for node in nodes:
                if node.get("config", {}).get("materialized") != "ephemeral":  # those are inside the others
                    test = node["resource_type"] == "test"
                    text = node["name"] if test else f"{node['schema']}.{node.get('alias') or node['name']}"
                    yield node["resource_type"], text, lambda node=node: self.start_of(node)[0]
        for schema, view in self.ask(f"""WITH RECURSIVE above(oid) AS (
                SELECT {literal(table)}::regclass::oid UNION SELECT r.ev_class FROM above a JOIN pg_depend d
                    ON d.refobjid = a.oid AND d.refclassid = 'pg_class'::regclass AND d.classid = 'pg_rewrite'::regclass
                  JOIN pg_rewrite r ON r.oid = d.objid)
                SELECT n.nspname, c.relname FROM above a JOIN pg_class c ON c.oid = a.oid JOIN pg_namespace n
                    ON n.oid = c.relnamespace WHERE c.relkind IN ('v', 'm') ORDER BY 1, 2"""):
            if (schema, view) not in self.built:
                yield "view", f"{schema}.{view}", lambda text=quoted({"schema": schema, "name": view}): self.relation(text)

    # the past

    def changes(self, now, since):
        """The publishes since `since` that changed the rows asked for, newest first."""
        ago = re.fullmatch(r"(\d+) ?([a-z]+)", str(since))  # 7d, 7 days
        ago = f"now() - '{ago[1]} {'min' if ago[2] == 'm' else ago[2]}'::interval" if ago else f"{literal(since)}::timestamptz"
        [(start,)] = self.ask(f"SELECT {MOMENT.format(ago)}")
        self.logs = {n: r for n, r in self.leaves.items() if r["logged"] and r["key"]}
        if silent := sorted(set(self.leaves) - set(self.logs)):
            self.notes.append(f"without a change log, so taken as {'it is' if not silent[1:] else 'they are'} now: "
                              + ", ".join(silent))
        # further back a log knows nothing, or lacks rows without a sign, and a past put together from it would be wrong
        begins = [(first, n, "has its first row then") for n in self.logs for first, in self.ask(
            f"SELECT {MOMENT.format('min(_loaded_at)')} FROM {self.log(n)}") if first]
        begins += [(first, n, "forgets what ended before (log_keep)") for n, first in self.forgotten().items()]
        begins += [(first, n, does) for n in self.logs for first, does in self.broken(n)]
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
            try:
                with self.tried():
                    before = self.rows(self.state(before_it), MATCHED + 1)
            except Refused as e:
                self.notes.append(f"over the rows before {moment} the SQL does not run: {e}; not looked at further back")
                break
            if len(before) > MATCHED:
                self.notes.append(f"more than {MATCHED} rows matched before {moment}: not looked at further back")
                break
            if before != after:
                out.append(self.change(moment, before_it, moments[moment], before, after))
            after = before
        return out

    def forgotten(self):
        """{leaf: the moment before which its change log is not complete}, for the leaves with `log_keep`."""
        if not self.allowed():
            if self.logs:
                self.notes.append("this role may not read _rowvioli.tables: where a table has log_keep, changes before "
                                  "it may be missing")
            return {}
        out = {}
        for schema, table, first in self.ask(
                f"SELECT target_schema, target_table, {MOMENT.format('coalesce(now() - log_keep, pruned_at)')} "
                "FROM _rowvioli.tables WHERE log_keep IS NOT NULL OR pruned_at IS NOT NULL"):
            if (n := f"{schema}.{table}") in self.logs:
                # log_keep may have been shorter: a key whose first row is an update has lost the one before
                key = ", ".join(map(quote, self.leaves[n]["key"]))
                [(lost,)] = self.ask(f"SELECT {MOMENT.format('max(_loaded_at)')} FROM (SELECT DISTINCT ON ({key}) _op, "
                                     f"_loaded_at FROM {self.log(n)} ORDER BY {key}, _loaded_at) f WHERE _op = 'U'")
                out[n] = max(first, lost or first)
        return out

    def allowed(self):
        """Whether this role may read _rowvioli.tables. Asked of the catalog: an error would end the transaction."""
        return bool(self.ask("SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE "
                             "n.nspname = '_rowvioli' AND c.relname = 'tables' AND "
                             "has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT')"))

    def broken(self, leaf):
        """[(moment, what)] from which on the history of a leaf has its rows and values under today's key and types."""
        r, out = self.leaves[leaf], []
        for column, text in (r["comments"] or {}).items():
            try:
                said = json.loads(text)
            except ValueError:  # a person's
                continue
            if column == "_op" and isinstance(said, list) and isinstance(said[-1], dict) and said[-1].get("from"):
                [(moment,)] = self.ask(f"SELECT {MOMENT.format(literal(said[-1]['from']) + '::timestamptz')}")
                out.append((moment, "got its key then"))
            elif isinstance(said, dict) and said.get("retired") in dict(r["columns"]) and (run := re.search(r"__(\d+)$", column)):
                [(moment,)] = self.ask(f"SELECT {MOMENT.format('min(_loaded_at)')} FROM {self.log(leaf)} WHERE _run >= {run[1]}")
                out += [(moment, f"has its column {said['retired']} in the type of today since then")] if moment else []
        return out

    def log(self, leaf):
        r = self.leaves[leaf]
        return f"{quote(r['schema'])}.{quote(r['name'] + '__log')}"

    def state(self, moment, moved=None, then=None):
        """The leaves as they were right after `moment`, but the rows `moved`, {leaf: SQL that gives places}, as they
        were after `then`."""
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
            if moved and n in moved:
                mine = f"{self.place(n)} IN ({moved[n]})"
                body = (f"SELECT * FROM ({body}) b WHERE NOT ({mine}) UNION ALL "
                        f"SELECT {typed} FROM {history} WHERE {at(then)} AND {mine}")
            out[n] = body
        return out

    def change(self, moment, before_it, runs, before, after):
        """What one publish did to the rows asked for, and the changed rows of the leaves that did it."""
        def places(rows):
            out = {}
            for n, place, _ in rows:
                out.setdefault(n, []).append(f"({literal(place)}::jsonb)")
            return {n: "VALUES " + ", ".join(those) for n, those in out.items()}

        def together(moved):
            """The rows asked for when, of this publish, only the rows `moved` had come. None where the SQL does not run
            over that, which never was: two rows may be the current one."""
            try:
                with self.tried():
                    return self.rows(self.state(before_it, moved, moment))
            except Refused as e:
                if e.late:
                    raise

        def listing(among):
            """([(table, place, row)] of the changed rows, how many there are by table); `among` the makers, as SQL."""
            listed, counts = [], {}
            for n in runs:
                if among is None or n in among:
                    rows = self.logged(n, moment, f"AND {self.place(n, 'l')} IN ({among[n]})" if among else "")
                    counts[n] = rows[0][4] if rows else 0
                    listed += [(n, row[1], changed(*row[:4])) for row in rows]
            return listed, counts

        def of_makers():
            """The listing of those that are makers before or after, None where that is not all there is to it: one whose
            absence counted is no maker (NOT EXISTS)."""
            among = {n: " UNION ALL ".join(self.places_of(n, self.state(m)) for m in (before_it, moment))
                     for n in runs if any(u.table.name == n for u in self.uses or ())}
            try:
                with self.tried():
                    if among and together(among) == after:
                        return listing(among)
            except Refused as e:
                if e.late:
                    raise

        def causes(listed, counts):
            """Of the listing of all changed rows what can be told to have done it."""
            if (total := sum(counts.values())) > SHOWN:
                if some := of_makers():
                    listed, counts = some
                else:
                    self.notes.append(f"which of the {total:,} changed rows did it at {moment} is not known: it is none of the "
                                      "makers, as with NOT EXISTS")
            # which of them did it: each alone, on what was before; and those that did, together, must give what came after
            if len(listed) == sum(counts.values()) > 1:
                did = []
                for one in listed:
                    alone = together(places([one]))
                    if alone is not None:
                        one[2]["alone"] = [loads(r) for r in sorted(alone - before)]
                    if alone != before:
                        did.append(one)
                if did and (len(did) == len(listed) or together(places(did)) == after):
                    listed, counts = did, {n: sum(leaf == n for leaf, _, _ in did) for n in runs}
                elif not did and (some := of_makers()):  # none alone, as with a threshold
                    listed, counts = some
                if len(listed) == 1:
                    listed[0][2].pop("alone", None)  # what came after says it
            return listed, counts
        listed, counts = listing(None)
        try:
            listed, counts = causes(listed, counts)
        except Refused as e:  # the time ran out: then any of them may be it
            for _, _, row in listed:
                row.pop("alone", None)
            self.notes.append(f"which of the {sum(counts.values()):,} changed rows did it at {moment} is not known: {e}")
        return {"at": moment, "before": [loads(r) for r in sorted(before - after)],
                "after": [loads(r) for r in sorted(after - before)],
                "by": [{"table": n, "run": run, "count": counts[n], "rows": [row for leaf, _, row in listed if leaf == n]}
                       for n, run in runs.items() if counts.get(n)]}

    def logged(self, leaf, moment, condition=""):
        """Rows a publish wrote to a change log: what, the place, the row after and before, and how many there are."""
        r = self.leaves[leaf]
        history = f"{quote(r['schema'])}.{quote(r['name'] + '__history')}"
        return self.ask(
            f"SELECT l._op, {self.place(leaf, 'l')}::text, (to_jsonb(l.*) - '{{_run,_op,_loaded_at}}'::text[])::text, "
            f"(SELECT to_jsonb(h.*) - '{{_valid_from,_valid_to}}'::text[] FROM {history} h WHERE "
            f"{' AND '.join(f'h.{quote(k)} = l.{quote(k)}' for k in r['key'])} AND h._valid_to = l._loaded_at LIMIT 1)::text, "
            f"count(*) OVER () FROM {self.log(leaf)} l WHERE l._loaded_at = {literal(moment)} {condition} "
            f"ORDER BY 2 LIMIT {SHOWN}")


ROW = "to_json(z.*)::text"  # the order of the columns stays; without .* a column named z would be meant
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


def prepared(q):
    """Names the columns a query leaves without a name as Postgres does: SELECT count(*) gives count. A table whose alias
    names columns, orders o(a, b), becomes a subquery, whose columns can be renamed."""
    for select in q.find_all(exp.Select):
        for e in list(select.expressions):
            if not isinstance(e, (exp.Alias, exp.Aliases, exp.Column, exp.Star)):
                e.replace(exp.alias_(e.copy(), name(figured(e) or "?column?")))
        apart(select)
    for t in list(q.find_all(exp.Table)):
        if isinstance(t.this, exp.Identifier) and t.args.get("alias") and t.args["alias"].args.get("columns"):
            alias, joins = t.args["alias"], t.args.get("joins")
            t.set("alias", None), t.set("joins", None)
            t.replace(exp.Subquery(this=exp.select("*").from_(t.copy()), alias=alias, joins=joins))


def apart(select):
    """Gives the second of two columns of one name another: id, id_2. Nothing can have asked for it by its name."""
    names = [e.alias_or_name for e in select.expressions]
    for i, e in enumerate(select.expressions):
        if e.is_star or names[i] not in names[:i]:
            continue
        n = 2
        while (new := f"{names[i]}_{n}") in names:
            n += 1
        names[i] = new
        e.replace(exp.alias_(value(e).copy(), name(new)))


def settled(q, columns):
    """What `qualify` leaves in a form that cannot be rewritten: whole rows, `to_jsonb(o)`, are spelled out, for which
    `columns(table)` names those of a base table; a subquery that is grouped by is there once, not twice; and of the
    columns `*` stands for no two have one name."""
    first = q
    while isinstance(first, (exp.SetOperation, exp.Subquery)):
        first = first.this
    if isinstance(first, exp.Select):
        apart(first)
    for scope in traverse_scope(q):
        select, parts = scope.expression, {}
        if not isinstance(select, exp.Select):
            continue
        for alias, (node, source) in scope.selected_sources.items():
            if not isinstance(source, exp.Table):
                parts[alias] = source.expression.named_selects
            elif isinstance(source.this, exp.Identifier):
                parts[alias] = columns(source)
        outer = any(j.side for j in select.find_all(exp.Join))
        for c in list(select.find_all(exp.TableColumn, exp.Column)):
            row = c.table if isinstance(c.this, exp.Star) else c.name if not isinstance(c, exp.Column) or not c.table else None
            if not parts.get(row) or c.parent_select is not select and row in shadowed(c, select):
                continue
            its = [exp.column(name(n), table=name(row)) for n in parts[row]]
            whole = exp.select(exp.TableColumn(this=name("_rowvioli_row"))).from_(exp.select(
                *[exp.alias_(i.copy(), name(n)) for i, n in zip(its, parts[row])]).subquery(name("_rowvioli_row"))).subquery()
            # the row an outer join did not find is null, and not a row of nulls
            c.replace(exp.Case(ifs=[exp.If(this=exp.Is(this=exp.Anonymous(this="ROW", expressions=its), expression=exp.null()),
                                           true=exp.null())], default=whole) if outer else whole)
        if group := select.args.get("group"):
            for e in list(group.find_all(exp.Subquery)):
                for i, shown in enumerate(select.expressions, 1):
                    if isinstance(e.parent, (exp.Group, exp.Rollup, exp.Cube, exp.GroupingSets)) and value(shown) == value(e):
                        e.replace(exp.Literal.number(i))
                        break


def unread(q):
    """Empties the columns with a window that nothing above them reads: its partition would make rows it has no part in."""
    asked = {}
    for scope in reversed(traverse_scope(q)):  # who reads before what is read
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        if id(select) in asked and not isinstance(select.parent, exp.SetOperation) and not any(
                select.args.get(k) for k in ("distinct", "limit", "offset", "fetch")):
            for e in select.expressions:
                if e.alias_or_name not in asked[id(select)] and e.find(exp.Window):
                    e.replace(exp.alias_(exp.null(), name(e.alias_or_name)))
        for alias, source in scope.sources.items():
            if not isinstance(source, exp.Table):
                asked.setdefault(id(source.expression), set()).update(
                    c.name for c in select.find_all(exp.Column) if c.table == alias or not c.table)


def shadowed(node, select):
    """The names of what the queries between a node and `select` read, which hide those out there."""
    out, inside = set(), node.parent_select
    while inside is not None and inside is not select:
        out |= {t.alias_or_name for t in inside.find_all(exp.Table, exp.Subquery) if t.parent_select is inside}
        inside = inside.parent_select
    return out


def figured(e):
    """The name Postgres figures for an expression (FigureColname in its parser), None for ?column?."""
    if isinstance(e, exp.Column):
        return e.name
    if isinstance(e, exp.Dot):  # a field of a composite, (address).city
        return e.name
    if isinstance(e, exp.Paren):
        return figured(e.this)
    if isinstance(e, exp.Cast):
        return figured(e.this) or e.to.sql("postgres").lower()
    if isinstance(e, exp.Case):
        return e.args.get("default") and figured(e.args["default"]) or "case"
    if isinstance(e, exp.Subquery):
        first = e.this.selects[0] if e.this.selects else None
        return first.alias or figured(first) if first else None
    f = re.match(r"([A-Za-z_]\w*)\(", e.sql("postgres"))
    return f and f[1].lower()


def short(e):
    """The first line of an error, without what a driver puts before the server's message."""
    return re.sub(r"^.*?ERROR:\s+", "", (str(e).strip() or type(e).__name__).splitlines()[0])


def compiled(node):
    if not (text := node.get("compiled_code")):
        if node.get("language") == "python":
            raise Unknown(f"the dbt model {node['name']} is written in Python, which has no SQL to follow")
        raise Unknown(f"dbt's manifest.json has no compiled SQL of {node['name']}: dbt writes that of what "
                      "it ran last, and `dbt compile` that of all")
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


def array(texts):
    """The literal of an array of texts."""
    return literal("{" + ",".join('"' + t.replace("\\", "\\\\").replace('"', '\\"') + '"' for t in texts) + "}")


def literal(value):
    """A value as text in quotes, which Postgres reads as the type it is compared with."""
    text = str(value).replace("'", "''")
    return f"E'{text}'".replace("\\", "\\\\") if "\\" in text else f"'{text}'"
