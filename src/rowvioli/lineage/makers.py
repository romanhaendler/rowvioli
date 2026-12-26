"""Which rows made this row: a query is rewritten so that every row it returns carries the places of its makers, the rows
of the base tables it was made from (decision 66). SQL in, SQL out: no connection, and nothing of rowvioli's, so another
program can use it alone.

The rewritten query returns the rows of the original, each as often as it has combinations of makers. One rule per shape
of a SELECT (Cui and Widom 2000, and Perm after them):

  plain        a row carries the places of the parts it was joined from
  aggregated   the original beside its plain form, the same FROM and WHERE, joined on the group
  windowed     the same, joined on the partition of each window
  limited      the same, joined on the row
  UNION        both sides, the places of the other side empty
  a subquery in an expression is joined for its places; NOT IN, NOT EXISTS and EXCEPT have none, as they say what is
  absent

What has no rule raises Unsupported. That the rules are right is not taken on trust: `why` runs the query over the makers
alone and compares."""
from sqlglot import exp


class Unsupported(Exception):
    """A shape of query without a rule. The message names it."""


def name(text):
    return exp.to_identifier(text, quoted=True)


def column(table, text):
    return exp.column(name(text), table=name(table))


def aliased(expression, text):
    return exp.alias_(expression, name(text))


def record(expressions):
    """The expressions as one value: two nulls in it are equal, and a hash join takes it (Postgres 14)."""
    return exp.Anonymous(this="ROW", expressions=[e.copy() for e in expressions])


def makers(query, place):
    """(the rewritten query, {column: base table}) of `query`, whose columns must name their tables (sqlglot's `qualify`).
    `place(table)` gives the expression, a jsonb, that identifies a row of a base table."""
    r = Rewriter(place)
    plus, places = r.query(query, {})
    return plus, {p: r.tables[p] for p in places}


class Rewriter:
    def __init__(self, place):
        self.place, self.n, self.tables = place, 0, {}

    def fresh(self, prefix):
        self.n += 1
        return f"_{prefix}{self.n}"

    def query(self, q, ctes):
        """The rewritten `q` and the names of its places. `ctes` has for every name of a WITH in reach its rewritten
        one and that one's places."""
        if isinstance(q, exp.Subquery) and not q.alias:
            return self.query(q.this, ctes)
        if with_ := q.args.get("with_"):
            if with_.args.get("recursive"):
                raise Unsupported("WITH RECURSIVE")
            ctes, both = dict(ctes), []
            for cte in with_.expressions:
                plus, places = self.query(cte.this, ctes)
                ctes[cte.alias] = (self.fresh("w"), places)
                both += [cte.copy(), exp.CTE(this=plus, alias=exp.TableAlias(this=name(ctes[cte.alias][0])),
                                             materialized=False)]  # so that a condition reaches the tables
            q = q.copy()
            q.set("with_", None)
            out, places = self.query(q, ctes)
            own = out.args.get("with_")
            out.set("with_", exp.With(expressions=both + (own.expressions if own else [])))
            return out, places
        if isinstance(q, exp.Union):
            return self.union(q, ctes)
        if isinstance(q, (exp.Except, exp.Intersect)):
            return self.compared(q, ctes)
        if isinstance(q, exp.Select):
            return self.select(q, ctes)
        raise Unsupported(type(q).__name__.upper())

    def union(self, q, ctes):
        if q.args.get("limit") or q.args.get("offset"):
            raise Unsupported("LIMIT over a UNION")
        (left, lp), (right, rp) = self.query(q.left, ctes), self.query(q.right, ctes)
        l, r, names = self.fresh("u"), self.fresh("u"), named(q)

        def side(alias, query, own, places):
            return exp.select(
                *[aliased(column(alias, o), n) for o, n in zip(own, names)],
                *[aliased(column(alias, p) if p in places else exp.cast(exp.null(), "jsonb"), p) for p in lp + rp]
            ).from_(query.subquery(name(alias)))
        return exp.union(side(l, left, names, lp), side(r, right, named(q.right), rp), distinct=False), lp + rp

    def compared(self, q, ctes):
        """EXCEPT: its rows are made by the left side. INTERSECT: by both."""
        o, names, out, all_places = self.fresh("o"), named(q), q.copy().subquery, []
        out = exp.select(*[aliased(column(o, n), n) for n in names]).from_(out(name(o)))
        for part in (q.left, q.right)[:2 if isinstance(q, exp.Intersect) else 1]:
            plus, places = self.query(part, ctes)
            a = self.fresh("u")
            out = out.join(plus.subquery(name(a)), on=exp.EQ(this=record([column(o, n) for n in names]),
                                                             expression=record([column(a, n) for n in named(part)])))
            out = out.select(*[aliased(column(a, p), p) for p in places])
            all_places += places
        return out, all_places

    def select(self, q, ctes):
        def own(kind):
            return [n for n in q.find_all(kind) if n.parent_select is q]
        group, distinct, windows = q.args.get("group"), q.args.get("distinct"), own(exp.Window)
        if group and group.find(exp.Rollup, exp.Cube, exp.GroupingSets):
            raise Unsupported("GROUP BY with ROLLUP, CUBE or GROUPING SETS")
        in_window = {id(f) for w in windows for f in over(w)}
        aggregates = [a for a in own(exp.AggFunc) if id(a) not in in_window]
        aggregated = bool(group or aggregates or q.args.get("having"))
        if aggregated and windows:
            return self.select(split(q, aggregates), ctes)
        on = distinct.args.get("on") if distinct else None
        limited = any(q.args.get(k) for k in ("limit", "offset", "fetch"))

        plain = q.copy()
        for k in ("group", "having", "distinct", "order", "limit", "offset", "fetch", "windows"):
            plain.set(k, None)
        places, carried = [], []
        for table, p in self.sources(plain, q, ctes):
            new = self.fresh("at")  # a WITH read twice brings its places twice: a name per use
            self.tables[new] = self.tables[p]
            places.append(new)
            carried.append(aliased(column(table, p), new))
        if not (aggregated or windows or on or limited):
            plain.set("expressions", plain.expressions + carried)
            return plain, places

        # the original beside its plain form, joined on what a row has in common with its makers
        if aggregated:
            shared = [group.expressions if group else []]
        elif windows:
            named_windows = {w.name: w for w in q.args.get("windows") or []}
            shared = [partition(w, named_windows) for w in windows]
        elif on:
            shared = [on.expressions if isinstance(on, exp.Tuple) else [on]]
        else:
            shared = [q.expressions]
        shared = {self.fresh("k"): [at(q, e) for e in es] for es in shared}
        o, p, original = self.fresh("o"), self.fresh("p"), q.copy()
        keys = [aliased(record(es), k) for k, es in shared.items() if es]
        # DISTINCT over the added keys returns a row per partition; together they have the same makers
        original.set("expressions", original.expressions + keys)
        plain.set("expressions", [k.copy() for k in keys] + carried or [exp.Literal.number(1)])
        # a window without a partition is made by every row
        match = exp.true() if len(keys) < len(shared) else exp.or_(
            *[exp.EQ(this=column(o, k), expression=column(p, k)) for k in shared])
        return exp.select(*[aliased(column(o, n), n) for n in named(q)], *[aliased(column(p, c), c) for c in places]) \
            .from_(original.subquery(name(o))).join(plain.subquery(name(p)), on=match, join_type="left"), places

    def sources(self, plain, q, ctes):
        """Puts what `plain` reads in its rewritten form; the places it brings, each with the alias it comes from."""
        places = []

        def visit(s):
            for join in s.args.get("joins") or []:  # inside parentheses a table has the joins
                visit(join.this)
            alias = s.alias_or_name
            if isinstance(s, exp.Table) and not s.db and s.name in ctes:
                plus, inner = ctes[s.name]
                s.set("this", name(plus))
                if not s.alias:
                    s.set("alias", exp.TableAlias(this=name(alias)))
                places.extend((alias, p) for p in inner)
            elif isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier):
                bare = exp.Table(**{k: v.copy() for k, v in s.args.items() if k in ("this", "db", "catalog") and v})
                p = self.fresh("at")
                self.tables[p] = bare
                # inside, where a system column can be read
                inside = exp.select(exp.Star(), aliased(self.place(bare), p)).from_(bare.copy()).subquery(name(alias))
                inside.set("joins", s.args.get("joins"))
                if columns := s.args["alias"].args.get("columns") if s.args.get("alias") else None:
                    raise Unsupported(f"an alias with names for columns, {alias} ({', '.join(c.name for c in columns)})")
                s.replace(inside)
                places.append((alias, p))
            elif isinstance(s, (exp.Subquery, exp.Lateral)) and s.alias and isinstance(s.this, exp.Query):
                plus, inner = self.query(s.this, ctes)
                s.set("this", plus.subquery() if isinstance(s, exp.Lateral) else plus)
                places.extend((alias, p) for p in inner)
            elif isinstance(s, exp.Subquery):  # parentheses around a join
                visit(s.this)
            elif not isinstance(s, (exp.Table, exp.Lateral, exp.Values, exp.Unnest)):  # these read no table
                raise Unsupported(f"{type(s).__name__.upper()} in FROM")

        for part in filter(None, [plain.args.get("from_"), *(plain.args.get("joins") or []),
                                  *(plain.args.get("laterals") or [])]):
            visit(part if isinstance(part, exp.Lateral) else part.this)
        for node in [n for n in q.find_all(exp.Subquery, exp.Exists, exp.In, exp.Any, exp.All) if n.parent_select is q]:
            tested = isinstance(node, (exp.Exists, exp.In, exp.Any, exp.All))
            inner = node.args.get("query") if isinstance(node, exp.In) else node.this
            inner = inner.unnest() if tested and isinstance(inner, exp.Subquery) else inner
            if not isinstance(inner, exp.Query) or isinstance(node.parent, (
                    exp.From, exp.Join, exp.Lateral, exp.Exists, exp.In, exp.Any, exp.All)):
                continue  # a list, a source of its own, or the inside of a test that has its own turn
            if tested and isinstance(node.parent, exp.Not):
                continue
            plus, inner_places = self.query(inner, ctes)
            a, on = self.fresh("s"), exp.true()
            if isinstance(node, exp.In):
                left = node.this.expressions if isinstance(node.this, exp.Tuple) else [node.this]
                on = exp.EQ(this=record(left), expression=record([column(a, n) for n in named(inner)]))
            plain.append("joins", exp.Join(this=exp.Lateral(this=plus.subquery(), alias=exp.TableAlias(this=name(a))),
                                           side="LEFT", on=on))
            places += [(a, p) for p in inner_places]
        return places


def named(q):
    return q.unnest().named_selects if isinstance(q, exp.Subquery) else q.named_selects


def at(q, e):
    """An expression of GROUP BY or DISTINCT ON, a number being the column of that place."""
    return q.expressions[int(e.name) - 1].unalias() if isinstance(e, exp.Literal) and e.is_int else e.unalias()


def over(window):
    """The function of a window, under its FILTER and IGNORE NULLS."""
    f = window.this
    while isinstance(f, (exp.Filter, exp.IgnoreNulls, exp.RespectNulls)):
        yield f
        f = f.this
    yield f


def partition(window, named_windows):
    """What a window is partitioned by, looked up through the names of a WINDOW clause."""
    if by := window.args.get("partition_by"):
        return by
    other = named_windows.get(window.alias)
    return partition(other, named_windows) if other is not None and other is not window else []


def split(q, aggregates):
    """A SELECT that both groups and has windows, as two: the groups inside, the windows over them."""
    group = q.args.get("group")
    parts = {}
    for e in [at(q, e) for e in (group.expressions if group else [])] + aggregates:
        parts.setdefault(e.sql("postgres"), (f"_c{len(parts) + 1}", e))

    def moved(node):
        return column("_g", parts[node.sql("postgres")][0]) if node.sql("postgres") in parts and not (
            isinstance(node.parent, exp.Window) and node.arg_key == "this") else node
    inner, outer = q.copy(), q.copy()
    for k in ("distinct", "order", "limit", "offset", "fetch", "windows"):
        inner.set(k, None)
    inner.set("expressions", [aliased(e.copy(), n) for n, e in parts.values()])
    for k in ("from_", "joins", "laterals", "where", "group", "having"):
        outer.set(k, None)
    outer.set("expressions", [aliased(e.unalias().transform(moved), e.alias_or_name) for e in outer.expressions])
    for k in ("order", "windows", "distinct"):
        if isinstance(node := outer.args.get(k), list):
            outer.set(k, [n.transform(moved) for n in node])
        elif node:
            outer.set(k, node.transform(moved))
    return outer.from_(inner.subquery(name("_g")))
