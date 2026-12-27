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

    `only(table)` gives a condition on a base table where only the makers that meet it are asked for, or None to leave its
    uses out. `aggregates` are the names of aggregate functions sqlglot may not know."""
    known = {c: exp.null() if v is None else exp.Literal.string(str(v)) for c, v in (known or {}).items()}
    query = query.copy()
    tables = list(query.find_all(exp.Table))
    for n, table in enumerate(tables):
        table.meta["use"] = n
    out = []
    for n in sorted(mark(query, {})):
        condition = only(bare(tables[n])) if only else None
        if not only or condition is not None:
            q = Follow(n, tables[n], place, condition, aggregates).query(query, {}, known)
            out += [Use(n, bare(tables[n]), q)] if q is not None else []
    return out


def mark(q, reach):
    """Notes at each query inside `q` which uses of base tables its rows may be made from, and returns those of `q`.
    `reach` has them for the names of a WITH outside."""
    reach, found, todo = dict(reach), set(), []
    for k, v in q.args.items():
        if k != "with_":
            todo += [e for e in (v if isinstance(v, list) else [v]) if isinstance(e, exp.Expression)]
        elif v:
            for cte in v.expressions:
                reach[cte.alias] = mark(cte.this, reach)
    while todo:
        n = todo.pop()
        if isinstance(n.parent, exp.Except) and n.arg_key == "expression":
            continue
        if absent(n):
            todo += [n.this] if isinstance(n, exp.In) else []
        elif isinstance(n, exp.Query):
            found |= mark(n, reach)
        else:
            if isinstance(n, exp.Table) and isinstance(n.this, exp.Identifier):
                found |= reach[n.name] if not n.db and n.name in reach else {n.meta["use"]}
            todo += n.iter_expressions()
    q.meta["uses"] = frozenset(found)
    return found


def absent(node):
    """NOT IN, NOT EXISTS and their like."""
    return isinstance(node, (exp.Exists, exp.In, exp.Any, exp.All)) and bool(
        isinstance(node.parent, exp.Not) or node.args.get("negate"))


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

    def __init__(self, use, table, place, condition, aggregates):
        self.use, self.aggregates, self.n = use, aggregates, 0
        # the place inside, where a system column can be read
        self.base = exp.select(exp.Star(), aliased(place(bare(table)), PLACE)).from_(bare(table))
        self.none = exp.select(place(bare(table))).from_(bare(table)).where(exp.false())
        if condition is not None:
            self.base = self.base.where(condition)

    def fresh(self, prefix):
        self.n += 1
        return f"_{prefix}{self.n}"

    def query(self, q, ctes, known):
        """`ctes` has for every name of a WITH in reach a function of what is known that gives the name of the rewritten
        one, or None. `known` has the values of columns of `q`."""
        if self.use not in q.meta.get("uses", (self.use,)):
            return None
        if isinstance(q, exp.Subquery) and not q.alias:
            return self.query(q.this, ctes, known)
        if with_ := q.args.get("with_"):
            return self.within(q, with_, ctes, known)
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

    def within(self, q, with_, ctes, known):
        """A query with a WITH. Each of its queries is rewritten once for each set of values known where it is read,
        after those that read it, and stands beside the original: flat, however long the chain."""
        if with_.args.get("recursive"):
            raise Unsupported("WITH RECURSIVE")
        ctes, each = dict(ctes), []
        for cte in with_.expressions:
            wanted = {}

            def ask(known, cte=cte, wanted=wanted):
                if self.use not in cte.this.meta["uses"]:
                    return None
                return wanted.setdefault(tuple(sorted((c, v.sql()) for c, v in known.items())), (self.fresh("w"), known))[0]
            each.append((cte, dict(ctes), wanted))
            ctes[cte.alias] = ask
        q.set("with_", None)
        rest = q.copy()
        q.set("with_", with_)
        if (out := self.query(rest, ctes, known)) is None:
            return None
        both, read = [], {t.name for t in out.find_all(exp.Table)}
        for cte, reach, wanted in reversed(each):
            for new, values in wanted.values():
                if (plus := self.query(cte.this, reach, values)) is None:  # in reach, but no row is made from it
                    plus = exp.select(exp.Star(), aliased(self.none.copy().subquery(), PLACE)).from_(
                        exp.Table(this=name(cte.alias))).where(exp.false())
                both.append(exp.CTE(this=plus, alias=exp.TableAlias(this=name(new)), materialized=False))
                read |= {t.name for t in plus.find_all(exp.Table)}
            if cte.alias in read:
                both.append(cte.copy())
                read |= {t.name for t in cte.find_all(exp.Table)}
        own = out.args.get("with_")
        out.set("with_", exp.With(expressions=both[::-1] + (own.expressions if own else [])))
        return out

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

        given = {e.alias_or_name: e.unalias() for e in q.expressions}
        if shared is None:
            out = []
            for plain, place in self.parts(q, ctes, [(e, known[n]) for n, e in given.items() if n in known]):
                plain.set("expressions", plain.expressions + [aliased(place, PLACE)])
                out.append(plain)
            return united(out)
        alike = {}  # windows often differ in the partition alone: one reading for all that know the same
        for keys in shared:
            # a known value holds for the makers too where the column is one they have in common
            mine = {k.sql("postgres") for k, its in keys if k is its} if not limited or q.args.get("offset") else {
                e.sql("postgres") for e in given.values()}
            same = [n for n, e in given.items() if n in known and e.sql("postgres") in mine and not sets(group)]
            alike.setdefault(tuple(same), []).append(keys)
        return united([self.joined(q, plain, place, many, known) for same, many in alike.items()
                       for plain, place in self.parts(q, ctes, [(given[n], known[n]) for n in same])])

    def joined(self, q, plain, place, many, known):
        """The rows of `q` with the places of `plain`, its rewritten plain form, joined on each of `many` lists of keys."""
        o, p, original, group = self.fresh("o"), self.fresh("p"), q.copy(), q.args.get("group")
        added, its_keys, matches = [], [], []
        gs = [self.fresh("g") for _ in many[0]] if sets(group) else []
        for keys in many:
            ks = [(self.fresh("k"), record(e), record(its)) for e, its in (
                [zip(*keys)] if keys and not gs else [([e], [its]) for e, its in keys])]
            match = [exp.EQ(this=column(o, k), expression=column(p, k)) for k, _, _ in ks]
            added += [aliased(e, k) for k, e, _ in ks]
            its_keys += [aliased(e, k) for k, _, e in ks]
            if gs:  # a row of one grouping set has only the columns of that set in common
                added += [aliased(exp.Anonymous(this="GROUPING", expressions=[k.copy()]), g) for g, (k, _) in zip(gs, keys)]
                match = [exp.paren(exp.or_(exp.EQ(this=column(o, g), expression=exp.Literal.number(1)), m))
                         for g, m in zip(gs, match)]
            matches.append(exp.and_(*match) if match else exp.true())
        # DISTINCT over the added keys returns a row per partition; together they have the same makers
        original.set("expressions", original.expressions + added)
        plain.set("expressions", its_keys + [aliased(place.copy(), PLACE)])
        a = self.fresh("a")
        rows = exp.select(exp.Star()).from_(original.subquery(name(a)))
        for n in named(q):
            if n in known:
                rows = rows.where(equal(column(a, n), known[n]))
        out = united([exp.select(*[aliased(column(o, n), n) for n in named(q)], column(p, PLACE)).from_(
            exp.Table(this=name(o))).join(exp.Table(this=name(p)), on=match) for match in matches])
        out.set("with_", exp.With(expressions=[exp.CTE(this=e, alias=exp.TableAlias(this=name(n))) for n, e in (
            (o, rows), (p, plain))]))
        return out

    def parts(self, q, ctes, same):
        """The plain form of `q` once for each of its parts the use is in, with that part rewritten, and its place.
        `same` has expressions over the parts whose value is known."""
        plain = q.copy()
        for k in ("group", "having", "distinct", "order", "limit", "offset", "fetch", "windows"):
            plain.set(k, None)
        for e, v in same:
            if not e.find(exp.Query, exp.AggFunc, exp.Window):
                plain = plain.where(equal(exp.paren(e.copy()), v), copy=False)
        below = learned(plain)
        for i, s in enumerate(sources(plain)):
            new, alias = None, s.alias_or_name
            if isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier):
                if not s.db and s.name in ctes:
                    if (plus := ctes[s.name](below.get(alias, {}))) is not None:
                        new = exp.Table(this=name(plus), alias=exp.TableAlias(this=name(alias)))
                        new.set("joins", s.args.get("joins"))
                elif s.meta.get("use") == self.use:
                    new = self.base.copy().subquery(name(alias))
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
            if absent(node) or (plus := self.query(inner, ctes, {})) is None:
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


def equal(e, value):
    return (exp.Is if isinstance(value, exp.Null) else exp.EQ)(this=e, expression=value.copy())


def conjuncts(e):
    e = e.unnest() if e else None
    return [x.unnest() for x in e.flatten()] if isinstance(e, exp.And) else [e] if e else []


def learned(q):
    """What the WHERE and the ON of a SELECT say of the columns of its parts: {part: {column: value}}. The rows with
    other values can be left out of the part, and the rows of the SELECT are the same."""
    sure, fits, pairs = {}, {}, []  # sure: every row has the value; fits: or the part was not joined to it
    where = q.args.get("where")
    for e in conjuncts(where.this if where else None):
        if not isinstance(e, (exp.EQ, exp.Is)) or e.args.get("negate"):  # sqlglot 30 has IS NOT NULL as a negated IS
            continue
        left, right = e.this.unnest(), e.expression.unnest()
        if isinstance(left, exp.Column) and isinstance(right, exp.Column):
            pairs += [(left, right, "", None)] * isinstance(e, exp.EQ)
        elif isinstance(left, exp.Column) and (isinstance(right, exp.Null) if isinstance(e, exp.Is) else not list(
                right.find_all(exp.Column, exp.Query, exp.Null, exp.Anonymous))):
            sure[left.table, left.name] = right
    for join in q.args.get("joins") or []:
        for e in conjuncts(join.args.get("on")):
            if isinstance(e, exp.EQ) and isinstance(e.this.unnest(), exp.Column) and isinstance(e.expression.unnest(), exp.Column):
                pairs.append((e.this.unnest(), e.expression.unnest(), join.side, join.this.alias_or_name))
    fits.update(sure)
    size = None
    while size != (size := (len(sure), len(fits))):
        for a, b, side, joined in pairs:
            for one, other in ((a, b), (b, a)):
                x, y = (one.table, one.name), (other.table, other.name)
                if isinstance(fits.get(x), (exp.Null, type(None))):
                    continue
                if side and (one.table == joined) == (other.table == joined):
                    continue
                # an outer join keeps the rows of one side without a partner: those say nothing of the other's value
                optional = side == "FULL" or side and (one.table == joined) == (side == "LEFT")
                if x in sure and (not side or optional and side != "FULL"):
                    sure.setdefault(y, sure[x])
                if x in sure or not optional:
                    fits.setdefault(y, fits[x])
    out = {}
    for (part, c), value in fits.items():
        out.setdefault(part, {})[c] = value
    return out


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
    if len(queries) < 2:
        return queries[0] if queries else None
    return exp.union(*[q.subquery() if q.args.get("with_") else q for q in queries], distinct=False)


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
