"""Which rows made this row: for each use of a base table in a query, the query is rewritten so that every row it returns
carries the place of one of its makers, a row of that table it was made from (decision 66). SQL in, SQL out: no
connection, and nothing of rowvioli's, so another program can use it alone.

One rule per shape of a SELECT (Cui and Widom 2000, and Perm after them):

  plain        a row carries the place from the part it was joined from
  aggregated   the original beside its plain form, the same FROM and WHERE, joined on the group
  windowed     the same, joined on the partition of a window, and where the function looks only at the rows up to this
               one, as a running total does, on the order; for lag and lead by one on the row and that one
  limited      the same, joined on the row; under OFFSET every row counts
  UNION        the rows of the side that has the table
  RECURSIVE    the first rows, or those a step adds, with their place; the later steps carry it on
  a subquery in an expression is joined for its places; NOT IN, NOT EXISTS and EXCEPT have none, as they say what is
  absent

A part is asked only for the columns that are read above it, and equal rows are dropped before a join: a share of a
total has every row as a maker of every row, and would grow with their square.

One use at a time, because the makers of two sums side by side would come as every pair of them. What has no rule raises
Unsupported. That the rules are right is not taken on trust: `why` runs the query over the makers alone and compares."""
import re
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


def makers(query, place, known=None, only=None, aggregates=AGGREGATES, wide=False):
    """The uses of base tables in `query`, whose columns must name their tables (sqlglot's `qualify`), each with the
    query that gives the makers. A use whose rows make none, as in NOT EXISTS, is left out. `place(table)` gives the
    expression that identifies a row of a base table.

    `known` has values of columns, {column: text or None}, where only the rows with them are asked for. They are taken
    down to the tables as far as groups and windows let them, which makes the time one of the answer and not of the
    tables; the rows with other values are then not whole, so filter them out.

    `only(table)` gives a condition on a base table where only the makers that meet it are asked for, or None to leave its
    uses out. `aggregates` are the names of aggregate functions sqlglot may not know. `wide` gives a running total the rows
    after it too: where the order hangs on a sum, some of its rows alone may put it elsewhere."""
    known = {c: exp.null() if v is None else exp.Literal.string(str(v)) for c, v in (known or {}).items()}
    query, tables, reached = numbered(query)
    out = []
    for n in sorted(reached):
        condition = only(bare(tables[n])) if only else None
        if not only or condition is not None:
            q = Follow(n, tables[n], place, condition, aggregates, wide).query(query, {}, known, set(named(query)))
            out += [Use(n, bare(tables[n]), q)] if q is not None else []
    return out


def numbered(query):
    """(a copy of `query`, its tables, the numbers of those whose rows may make one of its rows). The others are only
    asked for what is absent."""
    query = query.copy()
    tables = list(query.find_all(exp.Table))
    for n, table in enumerate(tables):
        table.meta["use"] = n
    return query, tables, mark(query, {})


def mark(q, reach):
    """Notes at each query inside `q` which uses of base tables its rows may be made from, and returns those of `q`.
    Also whether `many` rows may make one of `q`. `reach` has what a name of a WITH outside stands for, {name: (its name
    from now on, its query)}. A name that is taken gets another: the rewritten queries stand beside the originals, where
    the two would meet."""
    reach, found, todo = dict(reach), set(), []
    many = any(q.args.get(k) for k in ("limit", "offset", "fetch"))
    if with_ := q.args.get("with_"):
        for cte in with_.expressions:
            new, itself = cte.alias, recursive(cte, with_)
            if not itself:
                mark(cte.this, reach)
            if new in reach:
                new = f"{PLACE}_{len(reach)}_{new}"[:60]
                while new in reach:
                    new = "_" + new[:59]
            if itself:  # inside, its name stands for the rows so far, whose places are carried on
                rows = exp.Select()
                rows.meta.update(uses=frozenset([itself]), many=False)
                mark(cte.this, {**reach, cte.alias: (new, rows)})
                cte.this.meta.update(uses=cte.this.meta["uses"] - {itself}, many=True, itself=itself)
            reach[cte.alias] = reach[new] = new, cte.this
            cte.args["alias"].set("this", name(new))
    for k, v in q.args.items():
        if k != "with_":
            todo += [(e, True) for e in (v if isinstance(v, list) else [v]) if isinstance(e, exp.Expression)]
    while todo:
        n, counts = todo.pop()
        if isinstance(n.parent, exp.Except) and n.arg_key == "expression":
            counts = False
        if absent(n):
            todo += [(e, counts and e.arg_key == "this" and isinstance(n, exp.In)) for e in n.iter_expressions()]
            continue
        if isinstance(n, exp.Query):
            uses = mark(n, reach)
            many = many or n.meta["many"]
        else:
            uses = set()
            many = many or isinstance(n, (exp.AggFunc, exp.Anonymous, exp.Group, exp.Window, exp.Distinct))
            if isinstance(n, exp.Table) and isinstance(n.this, exp.Identifier):
                if not n.db and n.name in reach:
                    new, body = reach[n.name]
                    uses, n.meta["many"] = body.meta["uses"], body.meta["many"]
                    many = many or n.meta["many"]
                    if new != n.name:
                        n.set("alias", n.args.get("alias") or exp.TableAlias(this=name(n.name)))
                        n.set("this", name(new))
                else:
                    uses = {n.meta["use"]}
            todo += [(e, counts) for e in n.iter_expressions()]
        found |= uses if counts else set()
    q.meta["uses"], q.meta["many"] = frozenset(found), many
    return found


def recursive(cte, with_):
    """A mark for the rows so far of a query of WITH RECURSIVE that reads itself, else None."""
    if with_.args.get("recursive") and any(t.name == cte.alias and not t.db for t in cte.this.find_all(exp.Table)):
        return f"{PLACE} {cte.alias}"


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


def value(e):
    """A column of a SELECT without its name, which a subquery has as its own."""
    if isinstance(e, exp.Subquery):
        e = e.copy()
        e.set("alias", None)
        return e
    return e.unalias()


def record(expressions):
    """The expressions as one value: two nulls in it are equal, and a hash join takes it (Postgres 14)."""
    # the cast, as Postgres compares two bare ROW(...) field by field, where a null equals nothing
    return exp.Cast(this=exp.Anonymous(this="ROW", expressions=[e.copy() for e in expressions]),
                    to=exp.DataType.build("record", dialect="postgres", udt=True))


def bare(table):
    return exp.Table(**{k: table.args[k].copy() for k in ("this", "db", "catalog") if table.args.get(k)})


class Follow:
    """Rewrites queries for one use of a table. Each method returns None where the use is not in reach."""

    def __init__(self, use, table, place, condition, aggregates, wide):
        self.use, self.aggregates, self.wide, self.n = use, aggregates, wide, 0
        # the place inside, where a system column can be read
        self.base = exp.select(exp.Star(), aliased(place(bare(table)), PLACE)).from_(bare(table))
        if condition is not None:
            self.base = self.base.where(condition)

    def fresh(self, prefix):
        self.n += 1
        return f"_rowvioli_{prefix}{self.n}"

    def query(self, q, ctes, known, need):
        """The columns of `q` that are in `need`, and the place. `ctes` has for every name of a WITH in reach a function
        of what is known and needed that gives the name of the rewritten one, or None. `known` has the values of columns
        of `q`."""
        if self.use not in q.meta.get("uses", (self.use,)):
            return None
        if len(set(every := named(q))) < len(every):  # the columns are told apart by their names
            raise Unsupported("two columns of one name")
        if isinstance(q, exp.Subquery) and not q.alias:
            return self.query(q.this, ctes, known, need)
        if with_ := q.args.get("with_"):
            return self.within(q, with_, ctes, known, need)
        if isinstance(q, exp.SetOperation) and any(q.args.get(k) for k in ("limit", "offset", "fetch")):
            whole = q.copy()
            for k in ("order", "limit", "offset", "fetch"):
                whole.set(k, None)
            return self.beside(q, whole, ctes, known, need)
        if isinstance(q, exp.Union):  # a chain of them at once: one by one takes the square of its length
            return self.typed(q, [(self.query(side, ctes, of(side, q, known), set(of(side, q, dict.fromkeys(need)))), side)
                                  for side in chain(q) if self.use in side.unnest().meta.get("uses", (self.use,))], need)
        if isinstance(q, (exp.Except, exp.Intersect)):  # the rows of EXCEPT are made by its left side alone
            return united([self.beside(q, side, ctes, of(side, q, known), need)
                           for side in (q.left, q.right)[:2 if isinstance(q, exp.Intersect) else 1]])
        if isinstance(q, exp.Select):
            return self.select(q, ctes, known, need)
        raise Unsupported(type(q).__name__.upper())

    def within(self, q, with_, ctes, known, need):
        """A query with a WITH. Each of its queries is rewritten once for each set of columns and values asked for,
        after those that read it, and stands beside the original: flat, however long the chain."""
        if with_.args.get("search") or with_.args.get("cycle"):
            raise Unsupported("SEARCH and CYCLE")
        ctes, each = dict(ctes), []
        for cte in with_.expressions:
            wanted = {}

            def ask(known, need, cte=cte, wanted=wanted):
                if self.use not in cte.this.meta["uses"]:
                    return None
                if "itself" in cte.this.meta:  # a value of a row says nothing of the rows it came from
                    known, need = {}, set(named(cte.this))
                asked = tuple(sorted((c, v.sql()) for c, v in known.items())), tuple(sorted(need))
                return wanted.setdefault(asked, (self.fresh("w"), known, need))[0]
            each.append((cte, dict(ctes), wanted))
            ctes[cte.alias] = ask
        q.set("with_", None)
        rest = q.copy()
        q.set("with_", with_)
        if (out := self.query(rest, ctes, known, need)) is None:
            return None
        both, read = [], {t.name for t in out.find_all(exp.Table)}
        for cte, reach, wanted in reversed(each):
            for new, values, columns in wanted.values():
                again = "itself" in cte.this.meta
                if (plus := self.recursion(cte, reach, new) if again else self.query(cte.this, reach, values, columns)) is None:
                    raise Unsupported(f"the way {cte.alias} is read")  # `mark` and the rules disagree
                both.append(exp.CTE(this=plus, alias=exp.TableAlias(this=name(new)), materialized=None if again else False))
                read |= {t.name for t in plus.find_all(exp.Table)}
            if cte.alias in read:
                both.append(cte.copy())
                read |= {t.name for t in cte.find_all(exp.Table)}
        own = out.args.get("with_")
        out.set("with_", exp.With(expressions=both[::-1] + (own.expressions if own else []),
                                  recursive=with_.args.get("recursive")))
        return out

    def recursion(self, cte, ctes, new):
        """The query `new` for a recursive one: the first rows with their places, and the rows a step adds with those of
        what it joins to the rows so far; every later step carries the place on."""
        q = cte.this.unnest()
        if not isinstance(q, exp.Union) or q.args.get("with_"):
            raise Unsupported("this form of WITH RECURSIVE")
        every, step = named(q), q.expression
        need, rows = set(every), exp.select(*[column(cte.alias, n) for n in every]).from_(exp.Table(this=name(cte.alias)))
        first = self.typed(rows, [(self.query(q.this, ctes, {}, need), q.this), (self.query(
            step, {**ctes, cte.alias: lambda known, need: None}, {}, set(named(step))), step)], need)
        use, self.use = self.use, cte.this.meta["itself"]
        try:
            carried = self.query(step, {**ctes, cte.alias: lambda known, need: new}, {}, set(named(step)))
        finally:
            self.use = use
        return exp.Union(this=first, expression=carried, distinct=q.args.get("distinct"))

    def typed(self, q, sides, need):
        """The rewritten `sides` of a set operation with the names and the types of its columns in `need`, or None."""
        def null(n):
            t = self.fresh("t")
            return over_(q.copy(), t, [column(t, n)]).where(exp.false(), copy=False)
        if not (sides := [(plus, side) for plus, side in sides if plus is not None]):
            return None
        t = self.fresh("t")
        # no row of the original goes first: the types come from it
        every = named(q)
        out = [over_(q.copy(), t, [*[column(t, n) for n in every if n in need], aliased(exp.null(), PLACE)]).where(
            exp.false(), copy=False)]
        for plus, side in sides:
            a, last = self.fresh("u"), side.unnest() if isinstance(side, exp.Subquery) else side
            # a bare NULL is a text once it is inside a subquery
            nulls = [isinstance(value(e), exp.Null) for e in last.expressions] if isinstance(last, exp.Select) else []
            out.append(over_(plus, a, [*[aliased(null(n).subquery(copy=False) if is_null else column(a, o), n) for n, o, is_null in zip(
                every, named(side), nulls or [False] * len(every)) if n in need], column(a, PLACE)]))
        return united(out)

    def beside(self, q, side, ctes, known, need):
        """The rows of `q` with the places of the equal rows of `side`, which has the same columns. Under OFFSET of every
        row of `side`, as what it skips counts too."""
        every, offset = named(q), q.args.get("offset")
        columns = set() if offset else set(every)
        if (plus := self.query(side, ctes, {} if offset else known, set(of(side, q, dict.fromkeys(columns))))) is None:
            return None
        o, a = self.fresh("o"), self.fresh("u")
        return over_(q.copy(), o, [*[aliased(column(o, n), n) for n in every if n in need], column(a, PLACE)]).join(
            self.typed(q, [(plus, side)], columns).subquery(name(a), copy=False), on=exp.true() if offset
            else exp.EQ(this=record([column(o, n) for n in every]), expression=record([column(a, n) for n in every])), copy=False)

    def select(self, q, ctes, known, need):
        def own(*kinds):
            return [n for n in q.find_all(*kinds) if n.parent_select is q]
        group, distinct, windows = q.args.get("group"), q.args.get("distinct"), own(exp.Window)
        in_window = {id(f) for w in windows for f in over(w)}
        aggregates = [a for a in own(exp.AggFunc, exp.Grouping, exp.Anonymous) if id(a) not in in_window and (
            not isinstance(a, exp.Anonymous) or a.name.lower() in self.aggregates)]
        aggregated = bool(group or aggregates or q.args.get("having"))
        limited = any(q.args.get(k) for k in ("limit", "offset", "fetch"))
        if aggregated and windows:
            return self.select(split(q, aggregates), ctes, known, need)
        on = distinct.args.get("on") if distinct else None
        # what is added to the original would be distinct too; and a key joins none of what OFFSET skips
        if limited and (aggregated or windows or on) and (distinct or q.args.get("offset")):
            whole = q.copy()
            for k in ("limit", "offset", "fetch"):
                whole.set(k, None)
            return self.beside(q, whole, ctes, known, need)
        # Postgres takes the name of a table for its whole row, which here would have the place in it; that of a function
        # such as generate_series is its value
        parts = {s.alias_or_name for s in sources(q) if isinstance(s, exp.Subquery)
                 or isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier)}
        for c in own(exp.Column, exp.TableColumn):
            if isinstance(c.this, exp.Star) or c.name in parts and not (isinstance(c, exp.Column) and c.table):
                raise Unsupported(f"a whole row, {c.table if isinstance(c.this, exp.Star) else c.name}")

        # what a row has in common with its makers: pairs of an expression over the row and one over the maker, and for
        # each window on its own, with the order in which the makers come before the row or after it
        if aggregated:
            shared = [([(e, e) for e in grouped(q)], None)]
        elif windows:
            named_windows = {w.name: w for w in q.args.get("windows") or []}
            shared = [one for w in windows for one in seen(w, named_windows, self.wide or q.meta.get("sets"))]
            shared = {(tuple(e.sql() for pair in pairs for e in pair), order and (order[0], *(e.sql() for e in order[1]))): (pairs, order)
                      for pairs, order in shared}.values()
        elif on:
            shared = [([(e, e) for e in (at(q, e) for e in (on.expressions if isinstance(on, exp.Tuple) else [on]))], None)]
        elif q.args.get("offset"):  # what it skips counts too
            shared = [([], None)]
        elif limited:  # as text: both sides compute it of the same row, and json has no equality
            row = text([value(e) for e in q.expressions])
            shared = [([(row, row)], None)]
        else:
            shared = None

        given = {e.alias_or_name: value(e) for e in q.expressions}
        if shared is None:
            wanted = [aliased(e.copy(), n) for n, e in given.items() if n in need]
            out = []
            for plain, place, apart in self.parts(q, ctes, [(e, known[n]) for n, e in given.items() if n in known], wanted,
                                                  len(wanted) < len(given)):
                out.append(self.across(plain, *apart) if apart else plain.select(aliased(place, PLACE), copy=False))
            return united(out)
        alike = {}  # windows often differ in the partition alone: one reading for all that know the same
        for keys, order in shared:
            # a known value holds for the makers too where the column is one they have in common
            mine = {k.sql("postgres") for k, its in keys if k is its} if not limited or q.args.get("offset") else {
                e.sql("postgres") for e in given.values()}
            same = [n for n, e in given.items() if n in known and e.sql("postgres") in mine and not sets(group)]
            alike.setdefault(tuple(same), []).append((keys, order))
        out = []
        for same, many in alike.items():
            ks = [[(self.fresh("k"), record(e), record(its)) for e, its in (
                [zip(*keys)] if keys and not sets(group) else [([e], [its]) for e, its in keys])] for keys, _ in many]
            # those of the order as they are, to be compared by their own type
            for one, (_, order) in zip(ks, many):
                one += [(self.fresh("k"), e.this, e.this) for e in (order[1] if order else [])]
            for plain, place, apart in self.parts(q, ctes, [(given[n], known[n]) for n in same],
                                                  [aliased(its.copy(), k) for one in ks for k, _, its in one], True):
                plain = self.across(plain, *apart) if apart else plain.select(
                    aliased(place, PLACE), copy=False).distinct(copy=False)
                out.append(self.joined(q, plain, many, ks, known, need))
        return united(out)

    def joined(self, q, plain, many, ks, known, need):
        """The rows of `q` with the places of `plain`, its rewritten plain form, joined on each of `many` lists of keys;
        `ks` has them as (name, over the row, over the maker)."""
        o, p, a, original, group = self.fresh("o"), self.fresh("p"), self.fresh("a"), q.copy(), q.args.get("group")
        added, matches = [aliased(e.copy(), k) for one in ks for k, e, _ in one], []
        for (keys, order), one in zip(many, ks):
            ordered = one[len(one) - len(order[1]):] if order else []
            match = [exp.EQ(this=column(o, k), expression=column(p, k)) for k, _, _ in one[:len(one) - len(ordered)]]
            if order:
                before, after = (p, o) if order[0] == "up to" else (o, p)
                match.append(upto([(column(before, k), column(after, k), e) for (k, _, _), e in zip(ordered, order[1])]))
            if sets(group):  # a row of one grouping set has only the columns of that set in common
                gs = [self.fresh("g") for _ in keys]
                added += [aliased(exp.Anonymous(this="GROUPING", expressions=[k.copy()]), g) for g, (k, _) in zip(gs, keys)]
                match = [exp.paren(exp.or_(exp.EQ(this=column(o, g), expression=exp.Literal.number(1)), m))
                         for g, m in zip(gs, match)]
            matches.append(exp.and_(*match) if match else exp.true())
        # DISTINCT over the added keys returns a row per partition; together they have the same makers
        original.set("expressions", original.expressions + added)
        every = named(q)
        read = [column(a, n) for n in [*(n for n in every if n in need), *(e.alias for e in added)]]
        rows = over_(original, a, read)
        for n in every:
            if n in known:
                rows.where(equal(column(a, n), known[n]), copy=False)
        if not need.issuperset(every):  # as text, since json has no equality
            rows = rows.distinct(text(read)) if read else rows.select("1 AS one").limit(1)
        out = united([exp.select(*[aliased(column(o, n), n) for n in every if n in need], column(p, PLACE)).from_(
            exp.Table(this=name(o))).join(exp.Table(this=name(p)), on=match) for match in matches])
        out.set("with_", exp.With(expressions=[exp.CTE(this=e, alias=exp.TableAlias(this=name(n))) for n, e in (
            (o, rows), (p, plain))]))
        return out

    def across(self, plain, part, on, columns):
        """The distinct rows of `plain`, each with every place that `part` has for the values `on`, its `columns`. Joined
        as they come, each row of a table would meet each place of a total."""
        d, s, p, k = (self.fresh(x) for x in "dspk")
        names = [e.alias for e in plain.expressions]
        plain = plain.select(aliased(text(on), k), copy=False)
        plain = plain.distinct(text([value(e) for e in plain.expressions]))
        part = exp.select(aliased(text([column(p, c) for c in columns]), k), column(p, PLACE)).distinct().from_(part.subquery(name(p)))
        return exp.select(*[column(d, n) for n in names], column(s, PLACE)).from_(plain.subquery(name(d))).join(
            part.subquery(name(s)), on=exp.EQ(this=column(d, k), expression=column(s, k)))

    def parts(self, q, ctes, same, wanted, few):
        """The plain form of `q` once for each of its parts the use is in: SELECT `wanted` with that part rewritten, its
        place, and None; or the plain form as it is, None, and the arguments `across` takes to join the part afterwards,
        which it does where `few` says that many rows may become one. `same` has expressions over the parts whose value
        is known."""
        plain = q.copy()
        plain.set("expressions", wanted)
        for k in ("group", "having", "distinct", "order", "limit", "offset", "fetch", "windows"):
            plain.set(k, None)
        for e, v in same:
            if not e.find(exp.Query, exp.AggFunc, exp.Window):
                plain = plain.where(equal(exp.paren(e.copy()), v), copy=False)
        below, read = learned(plain), columns_read(plain)
        for i, s in enumerate(sources(plain)):
            new, alias = None, s.alias_or_name
            need = read.get(alias, set()) | read.get("", set())
            if isinstance(s, exp.Table) and isinstance(s.this, exp.Identifier):
                if not s.db and s.name in ctes:
                    if (plus := ctes[s.name](below.get(alias, {}), need)) is not None:
                        new = exp.Table(this=name(plus), alias=exp.TableAlias(this=name(alias)))
                        new.set("joins", s.args.get("joins"))
                elif s.meta.get("use") == self.use:
                    new = self.base.copy().subquery(name(alias))
                    new.set("joins", s.args.get("joins"))
                if new is not None and s.args.get("alias") and s.args["alias"].args.get("columns"):
                    raise Unsupported(f"an alias with names for columns, {alias}(...)")
            elif isinstance(s.this, exp.Query):
                columns = s.args["alias"].args.get("columns")
                plus = self.query(s.this, ctes, {}, set(named(s.this))) if columns else self.query(
                    s.this, ctes, below.get(alias, {}), need & set(named(s.this)))
                if plus is None:
                    continue
                new = s.copy()
                new.set("this", plus.subquery() if isinstance(s, exp.Lateral) else plus)
                if columns:  # names for the columns: one for the place
                    new.args["alias"].set("columns", [c.copy() for c in columns] + [name(PLACE)])
            if new is None:
                continue
            variant = plain.copy()
            if few and len(sources(plain)) > 1 and "" not in read and (
                    s.this if isinstance(s, exp.Subquery) else s).meta.get("many") and not (
                    isinstance(s, exp.Lateral) or s.args.get("alias") and s.args["alias"].args.get("columns")):
                there, columns = self.fresh("t"), sorted(need)
                with_it = exp.select(exp.Star(), aliased(exp.Literal.number(1), there)).from_(
                    s.this.copy().subquery(name(there)) if isinstance(s, exp.Subquery) else exp.Table(this=s.this.copy())
                    ).subquery(name(alias))
                with_it.set("joins", s.copy().args.get("joins"))
                sources(variant)[i].replace(with_it)
                new.set("joins", None)
                yield variant.where(column(alias, there).is_(exp.null()).not_()), None, (
                    exp.select(exp.Star()).from_(new), [column(alias, c) for c in columns], columns)
                continue
            sources(variant)[i].replace(new)
            yield variant, column(alias, PLACE), None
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
                    exp.From, exp.Join, exp.Lateral, exp.Subquery, exp.Exists, exp.In, exp.Any, exp.All)) and not (
                    isinstance(node.parent, exp.In) and node.arg_key == "this"):
                continue  # a list, a source of its own, or the inside of a test that has its own turn
            if absent(node) or (plus := self.query(inner, ctes, {}, set(named(inner)) if isinstance(node, exp.In) else set())) is None:
                continue
            outside = {s.alias_or_name for s in sources(plain)} | {""}
            if not isinstance(node, exp.In) and not any(c.table in outside for c in inner.find_all(exp.Column)):
                yield plain.copy(), None, (plus, [], [])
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
            yield variant, column(a, PLACE), None


def columns_read(q):
    """{part: columns} that a SELECT reads of its parts, also from the subqueries inside it."""
    read, own = {}, {}
    for c in q.find_all(exp.Column):
        inside = c.parent_select
        while inside is not None and inside is not q:  # a part of the same name further in hides the one out here
            if id(inside) not in own:
                own[id(inside)] = {s.alias_or_name for s in inside.find_all(exp.Table, exp.Subquery, exp.Lateral, exp.Unnest, exp.Values)
                                   if s.parent_select is inside}
            if c.table in own[id(inside)]:
                break
            inside = inside.parent_select
        else:
            read.setdefault(c.table, set()).add(c.name)
    return read


def equal(e, value):
    return (exp.Is if isinstance(value, exp.Null) else exp.EQ)(this=e, expression=value.copy())


def conjuncts(e):
    e = e.unnest() if e else None
    return [x.unnest() for x in e.flatten()] if isinstance(e, exp.And) else [e] if e else []


def learned(q):
    """What the WHERE and the ON of a SELECT say of the columns of its parts: {part: {column: value}}. The rows with
    other values can be left out of the part, and the rows of the SELECT are the same."""
    sure, fits, pairs = {}, {}, []  # sure: every row has the value; fits: or the part was not joined to it
    joins, inside = [], q.args["from_"].this if q.args.get("from_") else None
    while inside is not None:  # Postgres writes the joins of a view in parentheses: FROM (a JOIN b ON ...)
        joins += inside.args.get("joins") or []
        inside = inside.this if isinstance(inside, exp.Subquery) and not inside.alias else None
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
    for join in joins + (q.args.get("joins") or []):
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


def text(expressions):
    """The expressions as one text: json has no equality."""
    return exp.cast(record(expressions), "text")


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
    return exp.union(*[q.subquery(copy=False) if q.args.get("with_") else q for q in queries], distinct=False, copy=False)


def over_(q, alias, columns):
    """SELECT `columns` FROM (`q`) `alias`. It takes `q` as it is: sqlglot would copy the whole query at each step."""
    return exp.Select(expressions=columns).from_(q.subquery(name(alias), copy=False), copy=False)


def named(q):
    return q.unnest().named_selects if isinstance(q, exp.Subquery) else q.named_selects


def at(q, e):
    """An expression of GROUP BY or DISTINCT ON, a number being the column of that place, and a name without a table that
    of a column of the result."""
    if isinstance(e, exp.Column) and not e.table:
        e = next((x for x in q.expressions if x.alias_or_name == e.name), e)
    return value(q.expressions[int(e.name) - 1]) if isinstance(e, exp.Literal) and e.is_int else value(e)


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


def upto(keys):
    """That a row comes before another in an order, or beside it; `keys` has the value of each and how it is ordered."""
    out = exp.true()
    for one, other, by in reversed(keys):
        less = (exp.GT if by.args.get("desc") else exp.LT)(this=one, expression=other)
        null, value = (one, other) if by.args.get("nulls_first") else (other, one)
        out = exp.or_(less, exp.and_(null.is_(exp.null()), value.is_(exp.null()).not_()),
                      exp.and_(exp.NullSafeEQ(this=one.copy(), expression=other.copy()), out))
    return exp.paren(out)


def seen(window, named_windows, wide):
    """What a row has in common with the rows a window function looks at, once for each way there is one: (pairs of
    expressions that are equal, None or ("up to" this row or "from" it on, the order))."""
    by = [(e, e) for e in partition(window, named_windows)]
    source = window if window.args.get("order") else named_windows.get(window.alias, window)
    f, order = window.this, source.args.get("order")
    # only for the next row: further away it is found by counting those between, which are then makers too
    if not order:
        return [(by, None)]
    if not isinstance(f, (exp.Lag, exp.Lead)) or (f.args.get("offset") or exp.Literal.number(1)).sql() != "1":
        *_, f = over(window)
        spec, how = source.args.get("spec"), "from" if isinstance(f, exp.Lead) else "up to"
        # a frame that ends at this row or before it, as the one that is not written does
        ends = not spec or str(spec.args.get("end") or "CURRENT ROW").upper() == "CURRENT ROW" or str(
            spec.args.get("end_side")).upper() == "PRECEDING"
        wide = wide or re.match(r"(ntile|percent_rank|cume_dist)\b", f.sql("postgres"), re.I) or not isinstance(
            f, (exp.Lag, exp.Lead)) and not ends
        order = [e if isinstance(e, exp.Ordered) else exp.Ordered(this=e) for e in order.expressions]
        # an offset is as a rule a positive number; of one that is not, nothing is known
        offset = f.args.get("offset") if isinstance(f, (exp.Lag, exp.Lead)) else None
        if wide or offset is not None and not (isinstance(offset, exp.Literal) and offset.is_int):
            return [(by, None)]
        return [(by, (how, order))]
    order = [e.this if isinstance(e, exp.Ordered) else e for e in order.expressions]

    def there(e):
        other = window.copy()
        other.set("this", type(f)(this=e.copy()))
        return other
    # by the order, so with the rows of the same rank
    return [(by + [(e, e) for e in order], None), (by + [(there(e), e) for e in order], None)]


def split(q, aggregates):
    """A SELECT that both groups and has windows, as two: the groups inside, the windows over them."""
    parts = {}
    for e in grouped(q) + aggregates:
        parts.setdefault(e.sql("postgres"), (f"_rowvioli_c{len(parts) + 1}", e))

    def moved(node):
        return column("_rowvioli_g", parts[node.sql("postgres")][0]) if node.sql("postgres") in parts and not (
            isinstance(node.parent, exp.Window) and node.arg_key == "this") else node
    inner, outer = q.copy(), q.copy()
    for k in ("distinct", "order", "limit", "offset", "fetch", "windows"):
        inner.set(k, None)
    inner.set("expressions", [aliased(e.copy(), n) for n, e in parts.values()])
    if group := inner.args.get("group"):  # a number would count the columns of the inner SELECT
        group.set("expressions", [at(q, e).copy() for e in q.args["group"].expressions])
    for k in ("from_", "joins", "laterals", "where", "group", "having"):
        outer.set(k, None)
    outer.set("expressions", [aliased(value(e).transform(moved), e.alias_or_name) for e in outer.expressions])
    for k in ("order", "windows", "distinct"):
        if isinstance(node := outer.args.get(k), list):
            outer.set(k, [n.transform(moved) for n in node])
        elif node:
            outer.set(k, node.transform(moved))
    outer.meta["sets"] = sets(q.args.get("group"))  # a row is part of a sum in each set, of some only in part
    return outer.from_(inner.subquery(name("_rowvioli_g")))
