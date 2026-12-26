"""Which rows made this row: for each use of a base table in a query, the query is rewritten so that every row it returns
carries the place of one of its makers, a row of that table it was made from (decision 66). SQL in, SQL out: no
connection, and nothing of rowvioli's, so another program can use it alone.

One rule per shape of a SELECT (Cui and Widom 2000, and Perm after them):

  plain        a row carries the place from the part it was joined from
  aggregated   the original beside its plain form, the same FROM and WHERE, joined on the group
  windowed     the same, joined on the partition of a window; for lag and lead by one on the row and that one
  limited      the same, joined on the row; under OFFSET every row counts
  UNION        the rows of the side that has the table
  a subquery in an expression is joined for its places; NOT IN, NOT EXISTS and EXCEPT have none, as they say what is
  absent

One use at a time, because the makers of two sums side by side would come as every pair of them. What has no rule raises
Unsupported. That the rules are right is not taken on trust: `why` runs the query over the makers alone and compares."""
from typing import NamedTuple

from sqlglot import exp

PLACE = "_rowvioli_place"
# aggregates sqlglot knows only as functions; `makers` can be told of more
AGGREGATES = frozenset(("json_agg", "jsonb_agg", "json_object_agg", "jsonb_object_agg", "xmlagg", "range_agg", "mode"))


class Unsupported(Exception):
    """A shape of query without a rule. The message names it."""


class Use(NamedTuple):
    number: int        # which of query.find_all(exp.Table) it is
    table: exp.Table
    query: exp.Query   # the columns of the original and _place, a row for each maker, some more than once


def makers(query, place, known=None, only=None, aggregates=AGGREGATES):
    """The uses of base tables in `query`, whose columns must name their tables (sqlglot's `qualify`), each with the
    query that gives the makers. A use whose rows make none, as in NOT EXISTS, is left out. `place(table)` gives the
    expression that identifies a row of a base table.

    `known` has values of columns, {column: text or None}, where only the rows with them are asked for. They are taken
    down to the tables as far as groups and windows let them, which makes the time one of the answer and not of the
    tables; the rows with other values are then not whole, so filter them out.

    `only(table)` gives a condition on a base table where only the makers that meet it are asked for. `aggregates` are
    the names of aggregate functions sqlglot may not know."""
    known = {c: exp.null() if v is None else exp.Literal.string(str(v)) for c, v in (known or {}).items()}
    query = query.copy()
    tables = list(query.find_all(exp.Table))
    for n, table in enumerate(tables):
        table.meta["use"] = n
    found = ((n, Follow(n, place, only, aggregates).query(query, {}, known)) for n, t in enumerate(tables) if isinstance(t.this, exp.Identifier))
    return [Use(n, bare(tables[n]), q) for n, q in found if q is not None]


def name(text):
    return exp.to_identifier(text, quoted=True)


def column(table, text):
    return exp.column(name(text), table=name(table))


def aliased(expression, text):
    return exp.alias_(expression, name(text))


def record(expressions):
    """The expressions as one value: two nulls in it are equal, and a hash join takes it (Postgres 14)."""
    # the cast, as Postgres compares two bare ROW(...) field by field, where a null equals nothing
    return exp.Cast(this=exp.Anonymous(this="ROW", expressions=[e.copy() for e in expressions]),
                    to=exp.DataType.build("record", dialect="postgres", udt=True))


def bare(table):
    return exp.Table(**{k: table.args[k].copy() for k in ("this", "db", "catalog") if table.args.get(k)})


class Follow:
    """Rewrites queries for one use of a table. Each method returns None where the use is not in reach."""

    def __init__(self, use, place, only, aggregates):
        self.use, self.place, self.only, self.aggregates, self.n = use, place, only, aggregates, 0

    def fresh(self, prefix):
        self.n += 1
        return f"_{prefix}{self.n}"

    def query(self, q, ctes, known):
        """`ctes` has for every name of a WITH in reach a function of what is known that gives the rewritten one, or
        None. `known` has the values of columns of `q`."""
        if isinstance(q, exp.Subquery) and not q.alias:
            return self.query(q.this, ctes, known)
        if with_ := q.args.get("with_"):
            if with_.args.get("recursive"):
                raise Unsupported("WITH RECURSIVE")
            ctes, both = dict(ctes), []
            for cte in with_.expressions:
                both.append(cte.copy())
                if sum(t.name == cte.alias and not t.db for t in q.find_all(exp.Table)) == 1:  # it may be told what is known
                    ctes[cte.alias] = lambda known, body=cte.this, reach=dict(ctes): self.query(body, reach, known)
                elif (plus := self.query(cte.this, ctes, {})) is not None:  # once for all who read it
                    shared = self.fresh("w")
                    both.append(exp.CTE(this=plus, alias=exp.TableAlias(this=name(shared)), materialized=False))
                    ctes[cte.alias] = lambda known, shared=shared: exp.select("*").from_(exp.Table(this=name(shared)))
                else:
                    ctes[cte.alias] = lambda known: None
            q = q.copy()
            q.set("with_", None)
            if (out := self.query(q, ctes, known)) is not None:
                own = out.args.get("with_")
                out.set("with_", exp.With(expressions=both + (own.expressions if own else [])))
            return out
        if isinstance(q, exp.SetOperation) and any(q.args.get(k) for k in ("limit", "offset", "fetch")):
            whole = q.copy()
            for k in ("order", "limit", "offset", "fetch"):
                whole.set(k, None)
            return self.beside(q, self.query(whole, ctes, {} if q.args.get("offset") else known), whole)
        if isinstance(q, exp.Union):  # a chain of them at once: one by one takes the square of its length
            return self.typed(q, [(self.query(side, ctes, of(side, q, known)), side) for side in chain(q)])
        if isinstance(q, (exp.Except, exp.Intersect)):  # the rows of EXCEPT are made by its left side alone
            return united([self.beside(q, self.query(side, ctes, of(side, q, known)), side)
                           for side in (q.left, q.right)[:2 if isinstance(q, exp.Intersect) else 1]])
        if isinstance(q, exp.Select):
            return self.select(q, ctes, known)
        raise Unsupported(type(q).__name__.upper())

    def typed(self, q, sides):
        """The rewritten `sides` of a set operation with the names and the types of its columns, or None."""
        def null(n):
            t = self.fresh("t")
            return exp.select(column(t, n)).from_(q.copy().subquery(name(t))).where(exp.false())
        if not (sides := [(plus, side) for plus, side in sides if plus is not None]):
            return None
        t = self.fresh("t")
        # no row of the original goes first: the types come from it
        out = [exp.select(*[column(t, n) for n in named(q)], aliased(exp.null(), PLACE)).from_(
            q.copy().subquery(name(t))).where(exp.false())]
        for plus, side in sides:
            a, last = self.fresh("u"), side.unnest() if isinstance(side, exp.Subquery) else side
            # a bare NULL is a text once it is inside a subquery
            nulls = [isinstance(e.unalias(), exp.Null) for e in last.expressions] if isinstance(last, exp.Select) else []
            out.append(exp.select(
                *[aliased(null(n).subquery() if is_null else column(a, o), n) for n, o, is_null in zip(
                    named(q), named(side), nulls or [False] * len(named(q)))], column(a, PLACE)).from_(
                plus.subquery(name(a))))
        return united(out)

    def beside(self, q, plus, side):
        """The rows of `q` with the places of the equal rows of `side`, whose rewritten form is `plus`."""
        if plus is None:
            return None
        o, a = self.fresh("o"), self.fresh("u")
        return exp.select(*[aliased(column(o, n), n) for n in named(q)], column(a, PLACE)).from_(
            q.copy().subquery(name(o))).join(self.typed(q, [(plus, side)]).subquery(name(a)), on=exp.true() if q.args.get(
                "offset") else exp.EQ(this=record([column(o, n) for n in named(q)]), expression=record([column(a, n) for n in named(q)])))

    def select(self, q, ctes, known):
        def own(*kinds):
            return [n for n in q.find_all(*kinds) if n.parent_select is q]
        group, distinct, windows = q.args.get("group"), q.args.get("distinct"), own(exp.Window)
        in_window = {id(f) for w in windows for f in over(w)}
        aggregates = [a for a in own(exp.AggFunc, exp.Grouping, exp.Anonymous) if id(a) not in in_window and (
            not isinstance(a, exp.Anonymous) or a.name.lower() in self.aggregates)]
        aggregated = bool(group or aggregates or q.args.get("having"))
        if aggregated and windows:
            return self.select(split(q, aggregates), ctes, known)
        on = distinct.args.get("on") if distinct else None
        limited = any(q.args.get(k) for k in ("limit", "offset", "fetch"))
        if limited and distinct and (aggregated or windows):  # what is added to the original would be distinct too
            whole = q.copy()
            for k in ("limit", "offset", "fetch"):
                whole.set(k, None)
            return self.beside(q, self.query(whole, ctes, {} if q.args.get("offset") else known), whole)
        # Postgres takes the name of a table for its whole row, which here would have the place in it; that of a function
        # such as generate_series is its value
        parts = {s.alias_or_name for s in sources(q) if isinstance(s, exp.Subquery)
                 or isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier)}
        for c in own(exp.Column, exp.TableColumn):
            if isinstance(c.this, exp.Star) or c.name in parts and not (isinstance(c, exp.Column) and c.table):
                raise Unsupported(f"a whole row, {c.table if isinstance(c.this, exp.Star) else c.name}")

        # what a row has in common with its makers: pairs of an expression over the row and one over the maker, and for
        # each window on its own
        if aggregated:
            shared = [[(e, e) for e in grouped(q)]]
        elif windows:
            named_windows = {w.name: w for w in q.args.get("windows") or []}
            shared = [pairs for w in windows for pairs in seen(w, named_windows)]
            shared = {tuple(e.sql() for pair in pairs for e in pair): pairs for pairs in shared}.values()
        elif on:
            shared = [[(e, e) for e in (at(q, e) for e in (on.expressions if isinstance(on, exp.Tuple) else [on]))]]
        elif q.args.get("offset"):  # what it skips counts too
            shared = [[]]
        elif limited:  # as text: both sides compute it of the same row, and json has no equality
            row = exp.cast(record([e.unalias() for e in q.expressions]), "text")
            shared = [[(row, row)]]
        else:
            shared = None

        out, given = [], {e.alias_or_name: e.unalias() for e in q.expressions}
        for keys in [None] if shared is None else shared:
            # a known value holds for the makers too where the column is one they have in common
            mine = {k.sql("postgres") for k, its in keys or [] if k is its} if not limited or q.args.get("offset") else {
                e.sql("postgres") for e in given.values()}
            same = [(e, known[n]) for n, e in given.items() if n in known and (
                keys is None or e.sql("postgres") in mine and not sets(group))]
            for plain, place in self.parts(q, ctes, same):
                if keys is None:
                    plain.set("expressions", plain.expressions + [aliased(place, PLACE)])
                    out.append(plain)
                    continue
                o, p, original = self.fresh("o"), self.fresh("p"), q.copy()
                ks = [(self.fresh("k"), record(e), record(its)) for e, its in (
                    [zip(*keys)] if keys and not sets(group) else [([e], [its]) for e, its in keys])]
                match = [exp.EQ(this=column(o, k), expression=column(p, k)) for k, _, _ in ks]
                added = [aliased(e, k) for k, e, _ in ks]
                if sets(group):  # a row of one grouping set has only the columns of that set in common
                    gs = [self.fresh("g") for _ in keys]
                    added += [aliased(exp.Anonymous(this="GROUPING", expressions=[k.copy()]), g) for g, (k, _) in zip(gs, keys)]
                    match = [exp.paren(exp.or_(exp.EQ(this=column(o, g), expression=exp.Literal.number(1)), m))
                             for g, m in zip(gs, match)]
                # DISTINCT over the added keys returns a row per partition; together they have the same makers
                original.set("expressions", original.expressions + [a.copy() for a in added])
                plain.set("expressions", [aliased(e.copy(), k) for k, _, e in ks] + [aliased(place.copy(), PLACE)])
                out.append(exp.select(*[aliased(column(o, n), n) for n in named(q)], column(p, PLACE)).from_(
                    original.subquery(name(o))).join(plain.subquery(name(p)), on=exp.and_(*match) if match else exp.true()))
        return united(out)

    def parts(self, q, ctes, same):
        """The plain form of `q` once for each of its parts the use is in, with that part rewritten, and its place.
        `same` has expressions over the parts whose value is known."""
        plain = q.copy()
        for k in ("group", "having", "distinct", "order", "limit", "offset", "fetch", "windows"):
            plain.set(k, None)
        for e, v in same:
            if not e.find(exp.Query, exp.AggFunc, exp.Window):
                plain = plain.where(exp.Is(this=exp.paren(e.copy()), expression=v.copy()) if isinstance(v, exp.Null) else
                                    exp.EQ(this=exp.paren(e.copy()), expression=v.copy()), copy=False)
        below = {}  # what is known of the columns of each part; sqlglot 30 has IS NOT NULL as a negated IS
        for e in plain.args["where"].this.flatten() if isinstance(plain.args.get("where") and plain.args["where"].this,
                                                                  exp.And) else [w.this for w in [plain.args.get("where")] if w]:
            left, right = (e.this.unnest(), e.expression.unnest()) if isinstance(e, (exp.EQ, exp.Is)) and not e.args.get("negate") else (None, None)
            if isinstance(left, exp.Column) and (isinstance(right, exp.Null) if isinstance(e, exp.Is) else not list(
                    right.find_all(exp.Column, exp.Query, exp.Null, exp.Anonymous))):
                below.setdefault(left.table, {})[left.name] = right
        for i, s in enumerate(sources(plain)):
            new, alias = None, s.alias_or_name
            if isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier):
                if not s.db and s.name in ctes:
                    if (plus := ctes[s.name](below.get(alias, {}))) is not None:
                        new = plus.subquery(name(alias))
                        new.set("joins", s.args.get("joins"))
                elif s.meta.get("use") == self.use:
                    # inside, where a system column can be read
                    new = exp.select(exp.Star(), aliased(self.place(bare(s)), PLACE)).from_(bare(s))
                    new = (new.where(self.only(bare(s))) if self.only else new).subquery(name(alias))
                    new.set("joins", s.args.get("joins"))
                if new is not None and s.args.get("alias") and s.args["alias"].args.get("columns"):
                    raise Unsupported(f"an alias with names for columns, {alias}(...)")
            elif isinstance(s.this, exp.Query) and (plus := self.query(s.this, ctes, below.get(alias, {}))) is not None:
                new = s.copy()
                new.set("this", plus.subquery() if isinstance(s, exp.Lateral) else plus)
                if columns := s.args["alias"].args.get("columns"):  # names for the columns: one for the place
                    new.args["alias"].set("columns", [c.copy() for c in columns] + [name(PLACE)])
            if new is not None:
                variant = plain.copy()
                sources(variant)[i].replace(new)
                yield variant, column(alias, PLACE)
        for node in [n for n in q.find_all(exp.Query) if n.parent_select is q]:
            if not isinstance(node, exp.Subquery) and not isinstance(node.parent, (
                    exp.Subquery, exp.Exists, exp.In, exp.Any, exp.All, exp.Array, exp.SetOperation, exp.CTE, exp.Lateral)):
                raise Unsupported(f"a subquery in {type(node.parent).__name__.upper()}")
        for node in [n for n in q.find_all(exp.Subquery, exp.Exists, exp.In, exp.Any, exp.All, exp.Array)
                     if n.parent_select is q]:
            tested = isinstance(node, (exp.Exists, exp.In, exp.Any, exp.All))
            inner = node.args.get("query") if isinstance(node, exp.In) else node.this if not isinstance(
                node, exp.Array) else node.expressions[0] if node.expressions else None
            inner = inner.unnest() if tested and isinstance(inner, exp.Subquery) else inner
            if not isinstance(inner, exp.Query) or isinstance(node.parent, (
                    exp.From, exp.Join, exp.Lateral, exp.Subquery, exp.Exists, exp.In, exp.Any, exp.All)):
                continue  # a list, a source of its own, or the inside of a test that has its own turn
            if tested and (isinstance(node.parent, exp.Not) or node.args.get("negate")) or (plus := self.query(inner, ctes, {})) is None:
                continue
            a, on, variant = self.fresh("s"), exp.true(), plain.copy()
            if isinstance(node, exp.In):
                left = node.this.expressions if isinstance(node.this, exp.Tuple) else [node.this]
                on = exp.and_(*[exp.EQ(this=l.copy(), expression=column(a, n)) for l, n in zip(left, named(inner))])
            joins = variant.args.get("joins") or []
            if not any(j.side in ("RIGHT", "FULL") for j in joins):
                for join in joins:  # after a comma the ON of a later JOIN does not see what stands before it
                    if not (join.side or join.kind or join.args.get("on") or join.args.get("using") or join.method):
                        join.set("kind", "CROSS")
            variant.append("joins", exp.Join(this=exp.Lateral(
                this=plus.subquery(), alias=exp.TableAlias(this=name(a))), on=on))
            yield variant, column(a, PLACE)


def chain(q):
    """The sides of a chain of unions. One with a WITH or a LIMIT of its own is a side."""
    # shortcut: by recursion, when a union has a thousand sides walk it in a loop
    inner = q.unnest() if isinstance(q, exp.Subquery) else q
    if isinstance(inner, exp.Union) and not any(inner.args.get(k) for k in ("with_", "limit", "offset", "fetch")):
        return chain(inner.left) + chain(inner.right)
    return [q]


def of(side, q, known):
    """What is known of the columns of a set operation, by the names of one side."""
    return {o: known[n] for n, o in zip(named(q), named(side)) if n in known}


def sources(q):
    """What a SELECT reads, also inside the parentheses of a join."""
    out = []

    def visit(s):
        if isinstance(s, exp.Subquery):
            inner = s.this
            while isinstance(inner, exp.Subquery) and not inner.alias and not inner.args.get("joins"):
                inner = inner.this
            if isinstance(inner, (exp.Select, exp.SetOperation)):
                out.append(s)
            else:
                visit(s.this)
        elif isinstance(s, (exp.Table, exp.Lateral, exp.Values, exp.Unnest)):
            out.append(s)
        else:
            raise Unsupported(f"{type(s).__name__.upper()} in FROM")
        for join in s.args.get("joins") or []:
            visit(join.this)

    for part in [q.args.get("from_"), *(q.args.get("joins") or []), *(q.args.get("laterals") or [])]:
        if part is not None:
            visit(part if isinstance(part, exp.Lateral) else part.this)
    return out


def united(queries):
    queries = [q for q in queries if q is not None]
    # each in parentheses, for one that has a WITH of its own
    return exp.union(*queries, distinct=False) if len(queries) > 1 else queries[0] if queries else None


def named(q):
    return q.unnest().named_selects if isinstance(q, exp.Subquery) else q.named_selects


def at(q, e):
    """An expression of GROUP BY or DISTINCT ON, a number being the column of that place."""
    return q.expressions[int(e.name) - 1].unalias() if isinstance(e, exp.Literal) and e.is_int else e.unalias()


def sets(group):
    return bool(group and group.find(exp.Rollup, exp.Cube, exp.GroupingSets))


def grouped(q):
    """The expressions of GROUP BY, those inside ROLLUP, CUBE and GROUPING SETS too, each once."""
    out = {}

    def visit(e):
        if isinstance(e, (exp.Rollup, exp.Cube, exp.GroupingSets, exp.Tuple)):
            for inner in e.expressions:
                visit(inner)
        elif isinstance(e, exp.Paren):
            visit(e.this)
        else:
            e = at(q, e)
            out.setdefault(e.sql("postgres"), e)
    if group := q.args.get("group"):
        for e in [*group.expressions, *(x for k in ("rollup", "cube", "grouping_sets") for x in group.args.get(k) or [])]:
            visit(e)
    return list(out.values())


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


def seen(window, named_windows):
    """What a row has in common with the rows a window function looks at, once for each way there is one."""
    by = [(e, e) for e in partition(window, named_windows)]
    source = window if window.args.get("order") else named_windows.get(window.alias, window)
    f, order = window.this, source.args.get("order")
    # only for the next row: further away it is found by counting those between, which are then makers too
    if not isinstance(f, (exp.Lag, exp.Lead)) or not order or (f.args.get("offset") or exp.Literal.number(1)).sql() != "1":
        return [by]
    order = [e.this if isinstance(e, exp.Ordered) else e for e in order.expressions]

    def there(e):
        other = window.copy()
        other.set("this", type(f)(this=e.copy()))
        return other
    # by the order, so with the rows of the same rank
    return [by + [(e, e) for e in order], by + [(there(e), e) for e in order]]


def split(q, aggregates):
    """A SELECT that both groups and has windows, as two: the groups inside, the windows over them."""
    parts = {}
    for e in grouped(q) + aggregates:
        parts.setdefault(e.sql("postgres"), (f"_c{len(parts) + 1}", e))

    def moved(node):
        return column("_g", parts[node.sql("postgres")][0]) if node.sql("postgres") in parts and not (
            isinstance(node.parent, exp.Window) and node.arg_key == "this") else node
    inner, outer = q.copy(), q.copy()
    for k in ("distinct", "order", "limit", "offset", "fetch", "windows"):
        inner.set(k, None)
    inner.set("expressions", [aliased(e.copy(), n) for n, e in parts.values()])
    if group := inner.args.get("group"):  # a number would count the columns of the inner SELECT
        group.set("expressions", [at(q, e).copy() for e in q.args["group"].expressions])
    for k in ("from_", "joins", "laterals", "where", "group", "having"):
        outer.set(k, None)
    outer.set("expressions", [aliased(e.unalias().transform(moved), e.alias_or_name) for e in outer.expressions])
    for k in ("order", "windows", "distinct"):
        if isinstance(node := outer.args.get(k), list):
            outer.set(k, [n.transform(moved) for n in node])
        elif node:
            outer.set(k, node.transform(moved))
    return outer.from_(inner.subquery(name("_g")))
