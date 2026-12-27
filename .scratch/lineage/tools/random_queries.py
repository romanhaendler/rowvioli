"""Random nested queries, each checked: rows equal, per-row proof, needed rows are makers, touches = inverse."""
import random, sys, time, psycopg
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, "tests")  # from the root of the repository, with a Postgres that has the database fuzz
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from rowvioli.lineage import makers, Unsupported
from rowvioli.lineage.question import prepared, settled, unread
from rowvioli.lineage.makers import numbered
SKIP=[]
COLS={"base":{"orders":{"id":"int","customer_id":"int","amount":"numeric","day":"date"},"customers":{"id":"int","name":"text"},"events":{"what":"text","at":"date"}}}
class G:
    def __init__(s, r): s.r, s.n, s.ctes = r, 0, []
    def a(s): s.n += 1; return f"t{s.n}"
    # every relation has columns k (int), v (numeric), s (text)
    def rel(s, d):
        r=s.r
        if d<=0: return r.choice(["select customer_id as k, amount as v, day::text as s from base.orders","select id as k, id::numeric as v, name as s from base.customers",
            "select id as k, amount as v, null::text as s from base.orders where amount > 20","select length(what) as k, 1::numeric as v, what as s from base.events","select id % 3 as k, null::numeric as v, name as s from base.customers"])
        i=s.rel(d-1); a=s.a(); o=r.choice("filter agg agg2 having global win lag lead rank distinct diston limit union unionall except intersect join left right full exists notexists in notin scalar scalarc cte ctetwice lateral rollup aggwin self any quant case share cross offagg shadow twice subcol groupsub onalias colalias rec rec2 wholerow run run runpart moving lagtwo".split())
        s.ops=getattr(s,"ops",[])+[o]; f=f"({i}) {a}"
        if o in ("union","unionall","except","intersect","join","left","right","full","exists","notexists","in","notin","scalarc","lateral","any","quant","share","cross","subcol","groupsub"): b=s.a(); j=s.rel(r.randint(0,d-1)); g=f"({j}) {b}"
        k,v,t=f"{a}.k",f"{a}.v",f"{a}.s"
        T=f"{k} nulls last, {v} nulls first, {t} desc nulls last"
        return {
        "share":lambda:f"select k, sum(v) / nullif((select sum(abs({b}.v)) from {g}), 0) as v, min(s) as s from {f} group by k",
        "cross":lambda:f"select {a}.k, sum({a}.v) + max(x.t) as v, max({a}.s) as s from {f} cross join (select sum({b}.v) as t from {g}) x group by {a}.k",
        "offagg":lambda:f"select k, sum(v) as v, max(s) as s from {f} group by k order by k nulls last limit 3 offset 1",
        "shadow":lambda:f"with c as ({i}) select * from (with c as (select k, sum(v) as v, max(s) as s from c group by k) select k, v, s from c) x",
        "twice":lambda:f"with {a}c as ({i}), {a}d as (select k, sum(v) as w from {a}c group by k) select x.k, sum(x.v + y.w) as v, max(x.s) as s from {a}c x left join {a}d y on x.k = y.k group by x.k",
        "subcol":lambda:f"select k, (select max({b}.v) from {g}) as v, s from {f}",
        "groupsub":lambda:f"select (select max({b}.k) from {g} where {b}.k <= {a}.k) as k, sum(v) as v, max(s) as s from {f} group by 1",
        "onalias":lambda:f"select kk as k, v, s from (select distinct on (kk) k % 3 as kk, v, s from {f} order by kk nulls last, {v} nulls first, {t} desc nulls last) y",
        "colalias":lambda:f"select {a}.k, o.c as v, {a}.s from {f} join base.orders o(a, b, c) on o.b = {a}.k",
        "rec":lambda:f"with recursive {a}r as (select k, v, s from {f} where k <= 2 union all select {a}r.k + 1, {a}r.v + o.amount, {a}r.s from {a}r join base.orders o on o.customer_id = {a}r.k where {a}r.k < 4 and o.id < 12) select k, v, s from {a}r",
        "rec2":lambda:f"with recursive {a}r(k, v, s) as (select k, v, s from {f} union select o.customer_id, {a}r.v, {a}r.s from {a}r, base.orders o where o.id = {a}r.k) select k, sum(v) as v, max(s) as s from {a}r group by k",
        "wholerow":lambda:f"select {a}.k, {a}.v, md5(to_jsonb({a})::text) as s from {f}",
        "run":lambda:f"select k, sum(v) over (order by {T}) as v, s from {f}",
        "runpart":lambda:f"select k, count(v) over (partition by k order by {v} desc, {t} nulls first)::numeric as v, s from {f}",
        "moving":lambda:f"select k, sum(v) over (partition by s order by {k} desc, {v} rows between unbounded preceding and 1 preceding) as v, s from {f}",
        "lagtwo":lambda:f"select lead(k, 2) over (partition by s order by {T}) as k, v, s from {f}",
        "filter":lambda:f"select k, v, s from {f} where "+r.choice(["v > 10","k is not null","s > '2026-01-05' or k = 2","coalesce(v,0) <> 1"]),
        "agg":lambda:f"select k, sum(v) as v, max(s) as s from {f} group by k",
        "agg2":lambda:f"select count(*)::int as k, avg(v) as v, s from {f} group by s",
        "having":lambda:f"select k, count(v)::numeric as v, min(s) as s from {f} group by 1 having count(*) > 1",
        "global":lambda:f"select max(k) as k, sum(v) as v, min(s) as s from {f}",
        "win":lambda:f"select k, sum(v) over (partition by k) as v, s from {f}",
        "lag":lambda:f"select k, v - lag(v) over (partition by k order by {T}) as v, s from {f}",
        "lead":lambda:f"select lead(k) over (order by {T}) as k, v, s from {f}",
        "rank":lambda:f"select k, rank() over (partition by s order by v nulls last)::numeric as v, s from {f}",
        "distinct":lambda:f"select distinct k, v, s from {f}",
        "diston":lambda:f"select distinct on (k) k, v, s from {f} order by {T}",
        "limit":lambda:f"select k, v, s from {f} order by {T} limit {r.randint(1,6)}"+r.choice([""," offset 1"]),
        "union":lambda:f"select k, v, s from {f} union select k, v, s from {g}","unionall":lambda:f"select k, v, s from {f} union all select k, null, s from {g}",
        "except":lambda:f"select k, v, s from {f} except select k, v, s from {g}","intersect":lambda:f"select k, v, s from {f} intersect select k, v, s from {g}",
        "join":lambda:f"select {a}.k, {b}.v, {a}.s from {f} join {g} on {a}.k = {b}.k","left":lambda:f"select {a}.k, {b}.v, {b}.s from {f} left join {g} on {a}.k = {b}.k and {b}.v > 5",
        "right":lambda:f"select {b}.k, {a}.v, {b}.s from {f} right join {g} on {a}.k = {b}.k","full":lambda:f"select k, coalesce({a}.v, {b}.v) as v, {b}.s from {f} full join {g} using (k)",
        "exists":lambda:f"select k, v, s from {f} where exists (select 1 from {g} where {b}.k = {a}.k)","notexists":lambda:f"select k, v, s from {f} where not exists (select 1 from {g} where {b}.k = {a}.k and {b}.v > 3)",
        "in":lambda:f"select k, v, s from {f} where {a}.k in (select {b}.k from {g})","notin":lambda:f"select k, v, s from {f} where {a}.k not in (select {b}.k from {g} where {b}.k is not null)",
        "scalar":lambda:f"select k, (select max(o.amount) from base.orders o where o.customer_id = {a}.k) as v, s from {f}","scalarc":lambda:f"select k, v - (select avg({b}.v) from {g}) as v, s from {f}",
        "cte":lambda:f"with {a}c as ({i}) select k, v, s from {a}c where k > 1","ctetwice":lambda:f"with {a}c as ({i}) select x.k, y.v, x.s from {a}c x join {a}c y on x.k = y.k + 1",
        "lateral":lambda:f"select {a}.k, l.v, {a}.s from {f} cross join lateral (select {b}.v from {g} where {b}.k = {a}.k order by {b}.v nulls last, {b}.s limit 1) l",
        "rollup":lambda:f"select k, sum(v) as v, s from {f} group by rollup (k, s)","aggwin":lambda:f"select k, sum(sum(v)) over (order by k) as v, max(s) as s from {f} group by k",
        "self":lambda:f"select x.k, y.v, x.s from ({i}) x left join ({i}) y on x.k = y.k - 1","any":lambda:f"select k, v, s from {f} where {a}.k = any (select {b}.k from {g})",
        "quant":lambda:f"select k, v, s from {f} where {a}.v >= all (select {b}.v from {g} where {b}.v is not null and {b}.k = {a}.k)",
        "case":lambda:f"select case when v > 10 then k end as k, coalesce(v, 0) as v, upper(s) as s from {f}"}[o]()
def check(seed):
    g=G(random.Random(seed)); sql=g.rel(g.r.randint(1,3)); ops=",".join(getattr(g,"ops",[]))
    with psycopg.connect("postgresql://postgres:pw@127.0.0.1:59872/fuzz",autocommit=True,options="-c statement_timeout=4s -c max_parallel_workers_per_gather=0 -c jit=off -c enable_nestloop=off") as c:
        try: truth=set(c.execute(sql).fetchall())
        except psycopg.Error as e: return seed,"badsql",ops,str(e)[:100],sql
        if seed % 2:
            c.execute(f'create or replace temp view v{seed} as {sql}'); sql2=c.execute(f"select pg_get_viewdef('v{seed}'::regclass)").fetchone()[0]
        else: sql2=sql
        try:
            q=parse_one(sql2,read="postgres"); prepared(q); q=qualify(q,schema=COLS,dialect="postgres",validate_qualify_columns=False,quote_identifiers=True); settled(q,lambda t:list(COLS["base"].get(t.name,())) if t.db else []); unread(q); reached=numbered(q)[2]
            pl=lambda t: parse_one("ctid::text",read="postgres")
            uses=makers(q,pl); tab={u.number:u.table.name for u in uses}; found={r:set() for r in truth}
            for u in uses:
                for *row,at in c.execute(u.query.sql("postgres")).fetchall():
                    if at: found.setdefault(tuple(row),set()).add((u.number,at))
            if set(found)!=truth: return seed,"OTHER ROWS",ops,str(list(set(found)^truth)[:2]),sql
            def over(rows=None,but=None):
                part=q.copy()
                for n,t in enumerate(list(part.find_all(exp.Table))):
                    if t.db=="base":
                        keep=(f"ctid::text in ({', '.join(repr(a) for m,a in rows if m==n) or 'NULL'})" if but is None and n in reached else "true" if but is None else f"ctid::text <> '{but[1]}'" if but[0]==t.name else "true")
                        o=parse_one(f"select * from base.{t.name} where {keep}",read="postgres").subquery(exp.to_identifier(t.alias_or_name,quoted=True)); o.set("joins",t.args.get("joins")); t.replace(o)
                return set(c.execute(part.sql("postgres")).fetchall())
            r=random.Random(seed); some=sorted(found,key=str); r.shuffle(some); some=some[:3]
            for row in some:
                if row not in over(found[row]): return seed,"UNPROVEN",ops,str(row),sql
            allrows=[(t,a) for t in COLS["base"] for a, in c.execute(f"select ctid::text from base.{t}").fetchall()]
            for one in r.sample(allrows,6):
                left=over(but=one)
                for row in some:
                    if not {"left","right","full","except","notexists","notin","quant"} & set(ops.split(",")) and row not in left and one not in {(tab[n],a) for n,a in found[row]}: return seed,"MISSING",ops,f"{row} needs {one}",sql
                got={tuple(x) for u in makers(q,pl,only=lambda t: parse_one(f"ctid::text = '{one[1]}'" if t.name==one[0] else "false",read="postgres")) for *x,p in c.execute(u.query.sql("postgres")).fetchall() if p}
                if got!={row for row,rows in found.items() if one in {(tab[n],a) for n,a in rows}}: return seed,"TOUCHES",ops,str(one),sql
            for row in some:
                kn=dict(zip(q.named_selects,row)); got={(u.number,p) for u in makers(q,pl,kn) for *x,p in c.execute(u.query.sql("postgres")).fetchall() if p and tuple(x)==row}
                if got!=found[row]: return seed,"KNOWN",ops,str(row),sql
        except psycopg.errors.QueryCanceled: return seed,"timeout",ops,"",sql
        except Unsupported as e: return seed,"unsupported",ops,str(e),sql
        except Exception as e: return seed,"CRASH",ops,f"{type(e).__name__} {str(e)[:260]}",sql
    return seed,"ok" if truth else "ok-empty",ops,"",sql
if __name__=="__main__":
    a,b=int(sys.argv[1]),int(sys.argv[2]); t=time.time(); res=[]
    with ProcessPoolExecutor(3) as p:
        for x in p.map(check,range(a,b),chunksize=4): res.append(x)
    print(Counter(x[1] for x in res), round(time.time()-t),"s")
    for x in [x for x in res if x[1] not in(*SKIP,"ok","ok-empty","timeout")][:int(sys.argv[3]) if len(sys.argv)>3 else 6]: print("\n",*x[:4],"\n   ",x[4])
