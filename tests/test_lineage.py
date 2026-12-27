"""Where a row of the target comes from (decision 66): the makers of a row, the proof, and the publishes that moved it."""
import json
import random
import re
import signal
import time
from decimal import Decimal

import psycopg
import pytest
from conftest import until
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify

from rowvioli.lineage import Unknown, Unsupported, makers, touches, why
from rowvioli.lineage.makers import numbered
from rowvioli.lineage.question import prepared, settled, unread


@pytest.fixture
def shop(rv):
    """Orders, customers and rates mirrored into raw_shop, and a table of revenue built from them as dbt would."""
    rv.source("""create table orders(id int primary key, customer_id int, amount numeric(10,2), currency text, status text);
        create table customers(id int primary key, name text, country text);
        create table rates(currency text primary key, rate numeric(8,4));
        insert into customers values (1, 'Anna', 'DE'), (2, 'Ben', 'DE'), (3, 'Cleo', 'FR');
        insert into rates values ('USD', 0.5), ('GBP', 2);
        insert into orders values (10, 1, 100, 'EUR', 'paid'), (11, 2, 40, 'USD', 'paid'), (12, 3, 70, 'EUR', 'paid'),
                                  (13, 1, 5, 'EUR', 'cancelled')""")
    rv.run("init"), rv.run("key", "new")
    rv.definition({"shop.toml": f'[shop]\ntype = "postgres"\nmax_age = "1h"\n[shop.connection]\nurl = "{rv.source_url}"\n'
                                '[shop.tables]\n"public.orders" = { key = ["id"] }\n"public.customers" = { key = ["id"] }\n"public.rates" = { key = ["currency"] }\n'})
    assert rv.run("apply", "sources").returncode == 0
    rv.load = lambda: rv.run("run", "shop")
    assert rv.load().returncode == 0, rv.load().stderr
    rv.target("""create schema marts;
        create view marts.paid as select o.id, o.customer_id, o.amount * coalesce(r.rate, 1) as eur
          from raw_shop.orders o left join raw_shop.rates r using (currency) where o.status <> 'cancelled'""")
    rv.manifest = {"nodes": {
        "model.shop.revenue": node("model", "revenue", """with p as (select * from "marts"."paid")
            select c.country, sum(p.eur) as total, count(*) as orders from p join raw_shop.customers c on c.id = p.customer_id
            group by 1"""),
        "test.shop.no_large": node("test", "no_large", 'select country from "marts"."revenue" where total > 1000')}}
    rv.build = lambda: rv.target("drop table if exists marts.revenue; create table marts.revenue as "
                                 + rv.manifest["nodes"]["model.shop.revenue"]["compiled_code"])
    rv.build()

    def ask(*args, **options):
        with psycopg.connect(rv.target_url) as conn:
            return why(conn, *args, **{"manifest": rv.manifest, **options})
    rv.why = ask
    return rv


def node(kind, name, sql):
    return {"resource_type": kind, "name": name, "alias": name, "schema": "marts", "compiled_code": sql}


def made(answer, row=0):
    return {m["table"]: [tuple(r.values()) for r in m["rows"]] for m in answer["rows"][row]["made_of"]}


def moment(rv):
    return rv.target("select now()")[0][0].isoformat()


def test_a_row_of_a_model_is_traced_through_a_view_to_the_mirrors_and_proven(shop):
    answer = shop.why("revenue", {"country": "DE"})
    assert answer["rows"][0]["row"] == {"country": "DE", "total": Decimal("120.000000"), "orders": 2}
    assert answer["rows"][0]["proven"] is True
    assert made(answer) == {"raw_shop.orders": [(10,), (11,)], "raw_shop.customers": [(1,), (2,)],
                            "raw_shop.rates": [("USD",)]}
    assert "stored" not in answer and answer["notes"] == []
    shop.target("drop table marts.revenue")  # not built, or ephemeral: its SQL is enough
    assert shop.why("revenue", {"country": "DE"})["rows"] == answer["rows"]
    json.dumps(answer, default=str)


def test_a_view_needs_no_manifest_and_a_mirror_is_made_of_itself(shop):
    answer = shop.why("marts.paid", {"id": "11"}, manifest=None)
    assert made(answer) == {"raw_shop.orders": [(11,)], "raw_shop.rates": [("USD",)]}
    assert made(shop.why("raw_shop.orders", {"id": 13})) == {"raw_shop.orders": [(13,)]}


def test_the_publish_that_moved_a_number_is_named_with_the_rows_that_did_it(shop):
    start = moment(shop)
    shop.source("update customers set name = 'Bea' where id = 2")  # moves nothing
    shop.load()
    shop.source("update orders set amount = 330 where id = 10; update orders set amount = 71 where id = 12")
    shop.load()
    shop.source("update rates set rate = 1 where currency = 'USD'")
    shop.load()
    answer = shop.why("revenue", {"country": "DE"}, since=start)
    assert answer["stored"][0]["total"] == Decimal("120.000000")  # the table was built before
    newest, older = answer["changes"]
    assert (older["before"][0]["total"], older["after"][0]["total"]) == (120, 350)
    [by] = older["by"]
    assert by["table"] == "raw_shop.orders" and by["count"] == 1  # order 12 is of another country
    assert by["rows"] == [{"op": "U", "key": {"id": 10}, "before": {"amount": 100}, "after": {"amount": 330}}]
    assert (newest["before"][0]["total"], newest["after"][0]["total"]) == (350, 370)
    assert newest["by"][0]["rows"][0]["before"] == {"rate": Decimal("0.5000")} and newest["by"][0]["run"] > by["run"]


def test_of_several_changed_rows_each_is_tried_alone(shop):
    start = moment(shop)
    shop.source("update orders set amount = 110 where id = 10; delete from orders where id = 11; "
                "insert into orders values (20, 2, 7, 'EUR', 'paid')")
    shop.load()
    [change] = shop.why("revenue", {"country": "DE"}, since=start)["changes"]
    alone = {r["key"]["id"]: (r["op"], r["alone"][0]["total"]) for r in change["by"][0]["rows"]}
    assert alone == {10: ("U", 130), 11: ("D", 100), 20: ("I", 127)}
    assert change["after"][0]["total"] == 117


def test_a_row_that_appeared_and_one_that_went(shop):
    start = moment(shop)
    shop.source("insert into customers values (4, 'Dora', 'IT'); insert into orders values (21, 4, 9, 'EUR', 'paid')")
    shop.load()
    shop.source("delete from orders where id = 21")
    shop.load()
    gone = shop.why("revenue", {"country": "IT"}, since=start)
    assert gone["rows"] == [] and [bool(c["before"]) for c in gone["changes"]][0] is True
    assert gone["changes"][-1]["before"] == [] and gone["changes"][-1]["after"][0]["total"] == 9


def test_a_change_log_that_forgets_is_not_asked_about_before(shop):
    start = moment(shop)
    shop.source("update orders set amount = 330 where id = 10")
    shop.load()
    shop.target("update _rowvioli.tables set log_keep = interval '1 microsecond' where target_table = 'orders'")
    answer = shop.why("revenue", {"country": "DE"}, since=start)
    assert answer["changes"] == [] and "the change log of raw_shop.orders forgets" in answer["notes"][0]


def test_more_rows_than_one_reads_are_refused_with_an_example(shop):
    shop.target("create view marts.many as select o.id from raw_shop.orders o, generate_series(1, 3) union all "
                "select -n from generate_series(1, 20) n")
    with pytest.raises(Unknown, match=r'more than 10 rows of marts.many match: pick with column=value, .*"id"'):
        shop.why("marts.many")


def test_the_command_answers_a_person_and_a_program(shop):
    start = moment(shop)
    shop.source("update orders set amount = 330 where id = 10")
    shop.load()
    (shop.dir / "target").mkdir()
    (shop.dir / "target/manifest.json").write_text(json.dumps(shop.manifest))
    r = shop.run("why", "revenue", "country=DE", "--since", start)
    assert (r.returncode, r.stderr) == (0, "")
    assert "country=DE total=350.000000 orders=2\n  made of 2 of raw_shop.customers, 2 of raw_shop.orders" in r.stdout
    assert "    raw_shop.orders: id=10; id=11\n" in r.stdout and ": proven" in r.stdout
    assert "was built before a change or by other SQL: country=DE total=120.000000 orders=2\nchanged once\n" in r.stdout
    assert "UTC  total 120.000000 -> 350.000000 (+230.000000)\n    raw_shop.orders, run " in r.stdout
    assert "      id=10: amount 100.00 -> 330.00 (+230.00)\n" in r.stdout
    shop.source("insert into customers values (5, 'Eve', 'AT')")
    shop.load()
    shop.source("update orders set amount = amount + 1 where id in (10, 12); insert into orders values (31, 5, 1, 'EUR', 'paid')")
    shop.load()
    r = shop.run("why", "revenue", "--since", start)  # of several rows each is named
    assert "country=DE: total 350.000000 -> 351.000000 (+1.000000)\n" in r.stdout
    assert re.search(r"country=FR: total 70\.0+ -> 71\.0+ \(\+1\.0+\)\n", r.stdout), r.stdout
    assert "new: country=AT total=1.00" in r.stdout
    shop.source("delete from orders where id = 31; update orders set amount = 330 where id = 10")
    shop.load()
    r = shop.run("why", "revenue", "country=DE", "--json", "--since", "1h")
    assert json.loads(r.stdout)["rows"][0]["row"]["total"] == "350.000000"  # not a float, which would round
    answer = json.loads(r.stdout)
    assert len(answer["changes"]) >= 3  # the first load is none: what was before it, nobody knows
    assert answer["notes"][0].startswith("changes are known from ") and answer["notes"][0].endswith(" has its first row then")
    r = shop.run("touches", "raw_shop.orders", "id=10")
    assert (r.returncode, r.stdout) == (0, "1 row of raw_shop.orders, part of\n  model marts.revenue: 1 row\n"
                                        "    country=DE total=350.000000 orders=2\n  view marts.paid: 1 row\n"
                                        "    id=10 customer_id=1 eur=330.00\n"), r.stderr
    assert shop.run("touches", "raw_shop.orders", "id=99").stdout == "0 rows of raw_shop.orders, part of no row of a view or model\n"
    shop.target("create view marts.none as select id, null::text as note from raw_shop.orders")
    assert "id=12 note=null\n" in shop.run("why", "marts.none", "id=12", "--null", "note").stdout
    for args, says in [(["nothing"], "nothing is no table or view"), (["revenue", "land=DE"], "has no column land"),
                       (["revenue", "DE"], "say which row as column=value"), (["revenue", "--manifest", "x"], "x: No such file"),
                       (["raw_shop.orders", "id=x"], "the question about raw_shop.orders does not run: invalid input syntax for type integer: \"x\"\n")]:
        r = shop.run("why", *args)
        assert r.returncode == 1 and says in r.stderr and "Traceback" not in r.stderr, r.stderr


def test_a_reader_with_other_settings_and_few_rights_gets_the_same_answer(shop):
    start = moment(shop)
    shop.source("update orders set amount = 330 where id = 10")
    shop.load()
    shop.target(r"""create view marts.odd as select p.*, c.name, date '2026-03-04' as day, now() - now() as "Dauer", 'a\b' as slash
        from marts.paid p join raw_shop.customers c on c.id = customer_id where name ~ '^\w+$' and name <> 'it''s'""")
    want = shop.why("marts.odd", {"id": 10}, since=start)
    assert want["rows"][0]["proven"] and len(want["changes"]) == 1
    role = "reader_" + shop.target("select current_database()")[0][0]
    try:
        shop.target(f"""create role {role}; grant usage on schema marts, raw_shop to {role};
            grant select on all tables in schema marts, raw_shop to {role};
            alter role {role} set datestyle = 'German'; alter role {role} set timezone = 'Asia/Kathmandu';
            alter role {role} set quote_all_identifiers = on;
            alter role {role} set standard_conforming_strings = off; alter role {role} set escape_string_warning = off;
            alter role {role} set search_path = 'raw_shop'; alter role {role} set extra_float_digits = -5;
            alter role {role} set default_transaction_isolation = 'serializable'; alter role {role} set work_mem = '64kB';
            alter role {role} set enable_hashjoin = off; alter role {role} set bytea_output = 'escape'""")
        with psycopg.connect(shop.target_url, options=f"-c role={role}") as conn:
            for setting, value in shop.target("select split_part(s, '=', 1), split_part(s, '=', 2) from pg_db_role_setting, "
                                              f"unnest(setconfig) s where setrole = '{role}'::regrole"):
                conn.execute("select set_config(%s, %s, false)", (setting, value))
            conn.commit()
            got = why(conn, "marts.odd", {"id": 10}, start)
            assert got["notes"].pop().startswith("this role may not read _rowvioli.tables")
            assert got == want
            conn.rollback()
            assert conn.execute("show enable_nestloop").fetchone() == ("on",)  # nothing of ours stays
    finally:
        shop.target(f"drop owned by {role}; drop role {role}")


def test_a_failing_test_of_dbt_names_the_rows_of_the_source(shop):
    start = moment(shop)
    assert shop.why("no_large")["rows"] == []
    shop.source("update orders set amount = 9999 where id = 12")
    shop.load()
    answer = shop.why("no_large", since=start)
    assert answer["rows"][0]["row"] == {"country": "FR"} and made(answer)["raw_shop.orders"] == [(12,)]
    assert answer["changes"][0]["by"][0]["rows"][0]["after"] == {"amount": Decimal("9999.00")}


def test_a_dbt_project_that_knows_nothing_of_rowvioli(shop, tmp_path):
    [(database,)] = shop.target("select current_database()")
    sql = 'select sum(amount) as s from "{}"."raw_shop"."orders"'
    for name, of in (("ours", database), ("theirs", "staging")):
        (tmp_path / f"{name}.json").write_text(json.dumps({"nodes": {"m": node("model", "total", sql.format(of))}}))
    (tmp_path / "empty").mkdir()
    shop.dir = tmp_path / "empty"  # no definition, no project, no manifest here
    r = shop.run("why", "total", "--manifest", str(tmp_path / "ours.json"))
    assert (r.returncode, r.stderr) == (0, "") and "made of 4 of raw_shop.orders: proven" in r.stdout
    r = shop.run("why", "total", "--manifest", str(tmp_path / "theirs.json"))
    assert (r.returncode, r.stdout) == (1, "") and r.stderr == (
        f"the SQL reads staging.raw_shop.orders, but this is the database {database}: take the manifest.json that dbt "
        "wrote for this one\n")


def test_nothing_is_written_and_the_connection_is_left_as_it_was(shop):
    with psycopg.connect(shop.target_url, autocommit=True) as conn:
        why(conn, "marts.paid", {"id": 10})
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        with pytest.raises(Unknown):
            why(conn, "marts.nothing")
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_a_row_of_a_source_names_what_it_touches(shop):
    nodes = shop.manifest["nodes"]
    nodes["e"] = {**node("model", "between", "select 1 as x"), "config": {"materialized": "ephemeral"}}
    nodes["p"] = {**node("model", "guess", None), "language": "python"}
    nodes["o"] = node("model", "other", "select name from raw_shop.customers")
    shop.target("create view marts.top as select country, total from marts.paid p join raw_shop.customers c "
                "on c.id = p.customer_id cross join lateral (select p.eur as total) x where total > 60")

    def ask(*args):
        with psycopg.connect(shop.target_url) as conn:
            answer = touches(conn, *args, manifest=shop.manifest)
            return answer, {t["relation"]: t["rows"] for t in answer["touches"]}
    answer, found = ask("raw_shop.orders", {"id": 12})
    assert found == {"marts.revenue": [{"country": "FR", "total": 70, "orders": 1}], "marts.paid": [
        {"id": 12, "customer_id": 3, "eur": 70}], "marts.top": [{"country": "FR", "total": 70}]}
    assert {t["relation"]: t["kind"] for t in answer["touches"]} == {
        "marts.revenue": "model", "marts.paid": "view", "marts.top": "view"}
    assert answer["count"] == 1 and "marts.guess is not looked at: the dbt model guess is written in Python" in answer["notes"][0]
    assert ask("raw_shop.orders", {"id": 13})[1] == {}  # cancelled, so in nothing
    assert set(ask("raw_shop.customers", {"country": "DE"})[1]) == {"marts.revenue", "marts.top", "marts.other"}
    shop.source("update orders set amount = 9999 where id = 12")
    shop.load()
    assert ask("raw_shop.orders", {"id": 12})[1]["no_large"] == [{"country": "FR"}]  # the test it makes fail
    for args, said in [(("marts.paid", {"id": 1}), "made by SQL"), (("raw_shop.orders", {}), "column=value"),
                       (("raw_shop.orders", {"no": 1}), "no column no"), (("raw_shop.no", {"id": 1}), "no table")]:
        with pytest.raises(Unknown, match=said):
            ask(*args)


def test_what_cannot_be_answered_says_why(shop):
    def said(*args, **options):
        with pytest.raises(Unknown) as e:
            shop.why(*args, **options)
        return str(e.value)
    assert said("marts.nothing").startswith("marts.nothing is no table or view that this role sees")
    assert said("revenue", {"land": "DE"}) == "revenue has no column land; it has country, total, orders"
    nodes = shop.manifest["nodes"]
    nodes["i"] = node("model", "grown", "select * from raw_shop.orders where id > (select max(id) from marts.grown)")
    shop.target("create table marts.grown as select * from raw_shop.orders")
    assert "`dbt compile --full-refresh`" in said("grown")
    nodes["i"]["compiled_code"] = None
    assert "`dbt compile` that of all" in said("grown")


def test_what_the_review_found(shop):
    """Each of these gave a wrong answer that looked right, or an error, before the first release."""
    shop.target("""create materialized view marts.mv as select country, count(*) n from raw_shop.customers group by 1;
        create view marts.over_mv as select country, n from marts.mv;
        create view marts.dependent as select c.id, c.name, sum(o.amount) s from raw_shop.customers c
          join raw_shop.orders o on o.customer_id = c.id group by c.id having c.country <> 'XX' order by c.country;
        create view marts.z as select id, amount as z, status as r, id as l from raw_shop.orders;
        create view marts.sides as select id as v from raw_shop.orders union all select amount from raw_shop.orders;
        create table marts.parent(id int, v int); create table marts.child() inherits (marts.parent);
        insert into marts.parent values (1, 10); insert into marts.child values (1, 5);
        create view marts.only as select sum(v) s from only marts.parent; create view marts.whole as select o.id, to_json(o) j from raw_shop.orders o;
        create table marts.arrays(id int[] primary key, v int); insert into marts.arrays values ('{1,2}', 3)""")
    shop.source("insert into customers values (4, 'Dirk', 'DE')")
    shop.load()
    answer = shop.why("marts.over_mv", {"country": "DE"})  # what the view shows is not what its SQL gives now
    assert answer["rows"][0]["row"]["n"] == 3 and answer["stored"] == [{"country": "DE", "n": 2}]
    answer = shop.why("marts.dependent", {"id": 1})  # Postgres allows c.name, as c.id is the key
    assert answer["rows"][0]["row"] == {"id": 1, "name": "Anna", "s": 105} and answer["rows"][0]["proven"]
    assert shop.why("marts.z", {"id": 12})["rows"][0]["row"] == {"id": 12, "z": 70, "r": "paid", "l": 12}
    assert shop.why("marts.z", {"id": 12})["rows"][0]["proven"]
    answer = shop.why("marts.sides", {"v": "70.00"})
    assert answer["rows"][0]["proven"] and made(answer) == {"raw_shop.orders": [(12,)]}
    with pytest.raises(Unknown, match="ONLY"):
        shop.why("marts.only")
    assert shop.why("marts.whole", {"id": 12})["rows"][0]["proven"] and "stored" not in shop.why("marts.whole", {"id": 12})
    assert made(shop.why("marts.arrays")) == {"marts.arrays": [([1, 2],)]}
    nodes = shop.manifest["nodes"]
    nodes["u"] = node("model", "unnamed", "select country, count(*), max(name)::text, 1 from raw_shop.customers group by 1")
    shop.target("create table marts.unnamed as " + nodes["u"]["compiled_code"].replace(", 1 from", " from"))
    assert shop.why("unnamed", {"country": "FR"})["rows"][0]["row"] == {"country": "FR", "count": 1, "max": "Cleo", "?column?": 1}
    nodes["g"] = node("model", "gone", "select gone from raw_shop.customers")  # of an older state
    with psycopg.connect(shop.target_url) as conn:
        answer = touches(conn, "raw_shop.customers", {"id": 4}, shop.manifest)
        assert {"marts.over_mv", "marts.mv", "marts.unnamed"} <= {t["relation"] for t in answer["touches"]}
        assert any(n.startswith("marts.gone is not looked at: column") for n in answer["notes"])
        conn.execute("select 1")
        with pytest.raises(Unknown, match="is in a transaction"):
            why(conn, "marts.paid", {"id": 10})
    with psycopg.connect(shop.target_url, row_factory=psycopg.rows.dict_row) as conn:
        assert why(conn, "marts.paid", {"id": 10})["rows"][0]["proven"]


def test_a_project_as_deep_and_as_long_named_as_they_are(shop):
    """What real dbt projects do: the same names of WITH in every model, long names, many layers, and a key that only a
    join takes down to the big tables. The rewriting took minutes, and names cut after 63 bytes met each other."""
    long = "a_schema_named_for_a_developer.stg_payment_method_card_details_enhanced"
    shop.target(f"""create schema a_schema_named_for_a_developer;
        create view {long}_tmp as select * from raw_shop.orders;
        create view {long} as with source as (select * from {long}_tmp), final as (select * from source) select * from final;
        create view marts.l0 as select * from {long}""")
    for i in range(1, 31):
        shop.target(f"""create view marts.l{i} as with source as (select * from marts.l{i - 1}), renamed as (
            select id, customer_id, amount, currency, status from source), final as (select * from renamed) select * from final""")
    start = time.monotonic()
    answer = shop.why("marts.l30", {"id": 10})
    assert answer["rows"][0]["proven"] and made(answer) == {"raw_shop.orders": [(10,)]}
    with psycopg.connect(shop.target_url) as conn:
        touched = touches(conn, "raw_shop.orders", {"id": 10}, shop.manifest)
    assert {"marts.l1", "marts.l30", long} <= {t["relation"] for t in touched["touches"]} and touched["notes"] == []
    assert time.monotonic() - start < 30  # it was minutes; seconds on a quiet machine

    shop.target("""create table marts.c(id int primary key); insert into marts.c select generate_series(1, 600);
        create table marts.o(id int primary key, customer int); insert into marts.o select g, 1 + g % 600 from generate_series(1, 30000) g;
        create table marts.i(id int primary key, order_id int, price int); insert into marts.i select g, 1 + g % 30000, g % 50 from generate_series(1, 45000) g;
        create view marts.per_order as with final as (select o.id, o.customer, t.total, row_number() over (partition by o.customer order by o.id) as n
          from marts.o left join (select order_id, sum(price) as total from marts.i group by order_id) t on t.order_id = o.id) select * from final;
        create view marts.per_customer as with sums as (select customer, sum(total) as spend, max(n) as n from marts.per_order group by customer),
          final as (select c.id, s.spend, s.n from marts.c left join sums s on c.id = s.customer) select * from final""")
    start = time.monotonic()
    answer = shop.why("marts.per_customer", {"id": 7})
    assert answer["rows"][0]["proven"]
    assert {m["table"]: m["count"] for m in answer["rows"][0]["made_of"]} == {"marts.c": 1, "marts.i": 75, "marts.o": 50}
    assert time.monotonic() - start < 15


def test_what_is_known_crosses_only_the_joins_that_let_it():
    from sqlglot import parse_one
    from rowvioli.lineage.makers import learned

    def known(sql):
        return {t: {c: v.name for c, v in cs.items()} for t, cs in learned(parse_one("select 1 from " + sql, read="postgres")).items()}
    a, b, c = {"a": {"x": "5"}}, {"b": {"y": "5"}}, {"c": {"z": "5"}}
    assert known("a join b on a.x = b.y where a.x = 5") == {**a, **b} == known("a, b where a.x = b.y and b.y = 5")
    assert known("a left join b on a.x = b.y where a.x = 5") == {**a, **b} == known("a left join b on a.x = b.y where b.y = 5")
    assert known("a left join b on a.x = b.y join c on c.z = b.y where a.x = 5") == {**a, **b, **c}
    assert known("a right join b on a.x = b.y where b.y = 5") == {**a, **b}
    assert known("a full join b on a.x = b.y where a.x = 5") == {**a, **b}
    # c keeps its rows without a b, whatever their z
    assert known("a cross join c left join b on a.x = b.y and c.z = b.y where a.x = 5") == {**a, **b}
    assert known("a left join b on a.x = b.y where a.x is null") == {"a": {"x": "NULL"}}
    assert known("a join b on a.x = b.y or a.x = 1 where a.x = 5") == a
    assert known("((a join b on a.x = b.y) left join c on b.y = c.z) where a.x = 5") == {**a, **b, **c}  # as in a view


def test_a_model_whose_sql_only_adds_to_it_says_how_to_get_the_whole(shop):
    shop.manifest["nodes"]["i"] = {**node("model", "lately", "select id, amount from raw_shop.orders where id >= 12"),
                                   "config": {"materialized": "incremental"}}
    shop.target("create table marts.lately as select id, amount from raw_shop.orders; create view marts.on_it as select * from marts.lately")
    for relation in ("lately", "marts.on_it"):
        answer = shop.why(relation, {"id": 10})
        assert answer["stored"] == [{"id": 10, "amount": 100}] and "dbt compile --full-refresh" in answer["notes"][-1]


def test_a_statement_timeout_is_waited_for_once(shop):
    shop.target("create view marts.slow as select id, (select count(*) from generate_series(1, 300000000)) n from raw_shop.orders")
    with psycopg.connect(shop.target_url, autocommit=True) as conn:
        conn.execute("set statement_timeout = '1s'")
        start = time.monotonic()
        with pytest.raises(Unknown, match="does not run: canceling statement due to statement timeout"):
            why(conn, "marts.slow", {"id": 10})
        assert time.monotonic() - start < 10


def test_a_share_of_a_total_costs_no_square(shop):
    """Every row of the table is a maker of every share: joined as they come, 20,000 rows were 20 million pairs."""
    shop.target("""create table marts.big(id int primary key, c int, a int); insert into marts.big select g, g % 20, g % 97 from generate_series(1, 20000) g;
        create view marts.share as select c, sum(a) / (select sum(a) from marts.big)::numeric s from marts.big group by c;
        create view marts.share2 as select c, sum(a::numeric / t) s from (select c, a, sum(a) over () t from marts.big) x group by c;
        create view marts.share3 as select c, sum(a) / max(t)::numeric s from marts.big cross join (select sum(a) t from marts.big) x group by c""")
    start = time.monotonic()
    for view in ("share", "share2", "share3"):
        [row] = shop.why(f"marts.{view}", {"c": 3})["rows"]
        assert row["proven"] and row["made_of"][0]["count"] == 20000
    assert time.monotonic() - start < 15


def test_two_columns_of_one_name_are_told_apart(shop):
    """The last of them was taken for both, and a row that had no part was proven to have one."""
    shop.manifest["nodes"]["d"] = node("test", "pairs", "select a.id, b.id from raw_shop.orders a join raw_shop.orders b on a.customer_id = b.customer_id")
    answer = shop.why("pairs")
    assert "stored" not in answer and answer["notes"] == [] and all(r["proven"] for r in answer["rows"])
    assert [(list(r["row"].values()), made(answer, i)["raw_shop.orders"]) for i, r in enumerate(answer["rows"])] == [
        ([a, b], sorted({(a,), (b,)})) for a, b in [(10, 10), (10, 13), (11, 11), (12, 12), (13, 10), (13, 13)]]
    shop.manifest["nodes"]["d"]["compiled_code"] = "select * from raw_shop.orders a join raw_shop.customers c on c.id = a.customer_id"
    answer = shop.why("pairs", {"id": 12})
    assert "stored" not in answer and answer["rows"][0]["row"]["id_2"] == 3 and made(answer) == {
        "raw_shop.orders": [(12,)], "raw_shop.customers": [(3,)]}


def test_keys_that_json_writes_otherwise_than_their_type(shop):
    shop.target("""create type marts.pair as (a int, b text); create domain marts.tags as text[];
        create table marts.pairs(id marts.pair primary key, v int); insert into marts.pairs values ('(1,"x y")', 1), ('(2,)', 2);
        create table marts.tagged(id marts.tags primary key, v int); insert into marts.tagged values ('{a,"b c"}', 1), ('{}', 2);
        create table marts.docs(id jsonb primary key, v int); insert into marts.docs values ('"a"', 1), ('{"a": 1}', 2);
        create view marts.sums as select (select sum(v) from marts.pairs) a, (select sum(v) from marts.tagged) b, (select sum(v) from marts.docs) c""")
    answer = shop.why("marts.sums")
    assert answer["rows"][0]["proven"] and {t: len(rows) for t, rows in made(answer).items()} == {
        "marts.pairs": 2, "marts.tagged": 2, "marts.docs": 2}


def test_a_whole_row_that_an_outer_join_does_not_find_is_null(shop):
    shop.target("""create view marts.docs as select c.id, to_jsonb(o) o, (select json_agg(r) from raw_shop.rates r where r.rate > c.id) r
          from raw_shop.customers c left join raw_shop.orders o on o.customer_id = c.id and o.amount > 60;
        create view marts.per as select c.id, c.name, to_jsonb(c) c, count(o) n from raw_shop.customers c
          left join raw_shop.orders o on o.customer_id = c.id group by c.id""")
    answer = shop.why("marts.docs", {"id": 2})
    assert answer["rows"][0]["row"] == {"id": 2, "o": None, "r": None} and answer["rows"][0]["proven"] and "stored" not in answer
    answer = shop.why("marts.docs", {"id": 1})
    assert answer["rows"][0]["row"]["o"]["id"] == 10 and answer["rows"][0]["proven"] and "stored" not in answer
    answer = shop.why("marts.per", {"id": 1})
    assert answer["rows"][0]["row"]["n"] == 2 and answer["rows"][0]["proven"] and "stored" not in answer


def test_a_tree_is_followed_from_its_leaf_to_its_root(shop):
    shop.target("""create table marts.staff(id int primary key, boss int, name text);
        insert into marts.staff values (1, null, 'Ada'), (2, 1, 'Bo'), (3, 2, 'Cy'), (4, 1, 'Di'), (5, null, 'Ed');
        create view marts.chart as with recursive t(id, path, depth) as (select id, name, 1 from marts.staff where boss is null
          union all select s.id, t.path || ' > ' || s.name, t.depth + 1 from marts.staff s join t on s.boss = t.id) select * from t""")
    answer = shop.why("marts.chart", {"id": 3})
    assert answer["rows"][0]["row"]["path"] == "Ada > Bo > Cy" and answer["rows"][0]["proven"]
    assert made(answer) == {"marts.staff": [(1,), (2,), (3,)]}
    with psycopg.connect(shop.target_url) as conn:
        [seen] = touches(conn, "marts.staff", {"id": 2})["touches"]
    assert [r["id"] for r in seen["rows"]] == [2, 3]


def test_a_timeout_blames_no_row_that_did_nothing(shop):
    shop.source("insert into orders values (20, 3, 100, 'EUR', 'paid'), (21, 3, 10, 'EUR', 'paid')")
    shop.load()
    start = moment(shop)
    shop.source("update orders set amount = 101 where id = 20; update orders set status = 'PAID' where id = 21")
    shop.load()
    # slow only over what never was: the second changed and the first not
    shop.target("""create view marts.odd_state as select sum(amount) + case when bool_or(id = 20 and amount = 100) and bool_or(status = 'PAID')
        then length(pg_sleep(4)::text) else 0 end s from raw_shop.orders where id >= 20""")
    [change] = shop.why("marts.odd_state", since=start)["changes"]
    with psycopg.connect(shop.target_url, autocommit=True) as conn:
        conn.execute("set statement_timeout = '2s'")
        answer = why(conn, "marts.odd_state", since=start)
    assert [r["key"]["id"] for r in change["by"][0]["rows"]] == [20]
    assert not any("alone" in r for r in answer["changes"][0]["by"][0]["rows"]) and "which of the 2 changed rows did it" in answer["notes"][-1]


def test_each_row_that_is_touched_counts_once(shop):
    with psycopg.connect(shop.target_url) as conn:
        [revenue] = [t for t in touches(conn, "raw_shop.customers", {"country": "DE"}, shop.manifest)["touches"]
                     if t["relation"] == "marts.revenue"]
    assert revenue["count"] == len(revenue["rows"]) == 1


def test_a_past_in_which_the_sql_fails_loses_no_answer(shop):
    shop.target("""create view marts.one as select c.id, (select amount from raw_shop.orders o where o.customer_id = c.id and o.status = 'current') a
          from raw_shop.customers c;
        create view marts.ratio as select 1000 / (select sum(amount) from raw_shop.orders where id = 10) r""")
    shop.source("update orders set customer_id = 3, status = case id when 10 then 'current' else 'old' end where id in (10, 11)")
    shop.load()
    start = moment(shop)
    # each alone gives two current rows or none, which never was
    shop.source("update orders set status = case id when 11 then 'current' else 'old' end where id in (10, 11)")
    shop.load()
    [change] = shop.why("marts.one", {"id": 3}, since=start)["changes"]
    assert change["by"][0]["count"] == 2 and any("alone" not in r for r in change["by"][0]["rows"])
    shop.source("update orders set amount = 0 where id = 10")
    shop.load()
    shop.source("update orders set amount = 50 where id = 10")
    shop.load()
    answer = shop.why("marts.ratio", since=start)
    assert answer["rows"][0]["row"]["r"] == 20 and answer["rows"][0]["proven"]
    assert "the SQL does not run: division by zero" in answer["notes"][-1]


def test_a_threshold_that_two_rows_crossed_together_names_makers_only(shop):
    shop.source("insert into orders values (20, 3, 10, 'EUR', 'paid'), (21, 3, 10, 'EUR', 'paid'), (22, 1, 10, 'EUR', 'paid')")
    shop.load()
    shop.target("create view marts.large as select customer_id c, sum(amount) > 50 as large from raw_shop.orders where id >= 20 group by 1")
    start = moment(shop)
    shop.source("update orders set amount = 30 where id >= 20")
    shop.load()
    [change] = shop.why("marts.large", {"c": 3}, since=start)["changes"]
    assert sorted(r["key"]["id"] for r in change["by"][0]["rows"]) == [20, 21]


def test_ctrl_c_ends_a_question_and_never_looks_like_an_answer(shop):
    """The canceled statement was taken for a past in which the SQL fails, and the command ended with 0."""
    start = moment(shop)
    shop.source("update orders set amount = 101 where id = 10")
    shop.load()
    # quick for the row as it is, slow for the one before
    shop.target("""create view marts.slow_past as select id, amount, case when amount = 100 then (select count(*) from
        generate_series(1, 200000000 + id)) end n from raw_shop.orders""")
    p = shop.start("why", "marts.slow_past", "id=10", "--since", start)
    until(lambda: shop.target("select count(*) from pg_stat_activity where datname = current_database() and state = 'active' "
                              "and pid <> pg_backend_pid() and query like '%__history%' and now() - query_start > interval '0.3 s'")[0][0] == 1)
    p.send_signal(signal.SIGINT)
    out, err = p.communicate(timeout=30)
    assert (p.returncode, out, err) == (130, "", "canceled\n")


def test_the_past_begins_where_the_change_log_is_whole(shop):
    """After a change of key, of a column's family, and after log_keep was taken away."""
    def since(start):
        return shop.why("marts.paid", {"id": 10}, since=start)
    start = moment(shop)
    shop.source("update orders set amount = 101 where id = 10")
    shop.load()
    assert len(since(start)["changes"]) == 1 and since(start)["notes"] == []
    shop.target("update _rowvioli.tables set pruned_at = now() where target_table = 'orders'")
    answer = since(start)
    assert answer["changes"] == [] and "forgets what ended before" in answer["notes"][0]
    shop.target("update _rowvioli.tables set pruned_at = null")
    text = (shop.dir / "sources/shop.toml").read_text()
    shop.definition({"shop.toml": text.replace('"public.orders" = { key = ["id"] }', '"public.orders" = { key = ["id", "customer_id"] }')})
    assert shop.run("apply", "sources").returncode == 0
    r = shop.load()
    assert r.returncode == 0, r.stdout
    shop.source("update orders set amount = 102 where id = 10")
    shop.load()
    answer = since(start)
    assert [c["after"][0]["eur"] for c in answer["changes"]] == [102] and "raw_shop.orders got its key then" in answer["notes"][0]


def test_a_cause_that_is_no_maker_is_not_blamed_on_the_makers(shop):
    shop.source("insert into orders select n, 3, 1, 'EUR', 'paid' from generate_series(100, 150) n")
    shop.load()
    shop.target("create view marts.calm as select c.id, (select count(*) from raw_shop.orders o where o.customer_id = c.id) n "
                "from raw_shop.customers c where not exists (select 1 from raw_shop.orders o where o.customer_id = c.id and o.amount > 500)")
    start = moment(shop)
    shop.source("update orders set status = 'new' where id between 100 and 130; insert into orders values (999, 3, 800, 'EUR', 'paid')")
    shop.load()
    answer = shop.why("marts.calm", {"id": 3}, since=start)
    assert answer["changes"][0]["by"][0]["count"] == 32 and "which of the 32 changed rows did it" in answer["notes"][-1]


def test_lag_looks_at_two_rows_and_not_at_the_whole_partition(shop):
    shop.target("create view marts.steps as select id, amount - lag(amount) over (order by id) as step from raw_shop.orders")
    assert made(shop.why("marts.steps", {"id": 12})) == {"raw_shop.orders": [(11,), (12,)]}


def test_a_running_total_is_made_of_the_rows_up_to_it(shop):
    shop.target("""create view marts.running as select id, sum(amount) over (partition by customer_id order by id desc) as down,
        sum(amount) over (order by amount rows between 1 preceding and current row) as pair, lead(id, 2) over (order by id) as later from raw_shop.orders;
        create view marts.down as select id, down from marts.running; create view marts.pair as select id, pair from marts.running;
        create view marts.later as select id, later from marts.running""")
    assert made(shop.why("marts.down", {"id": 13})) == {"raw_shop.orders": [(13,)]}
    assert made(shop.why("marts.down", {"id": 10})) == {"raw_shop.orders": [(10,), (13,)]}
    assert made(shop.why("marts.pair", {"id": 12})) == {"raw_shop.orders": [(11,), (12,), (13,)]}  # 5, 40, 70
    assert made(shop.why("marts.later", {"id": 11})) == {"raw_shop.orders": [(11,), (12,), (13,)]}
    with psycopg.connect(shop.target_url) as conn:
        seen = {t["relation"]: {r["id"] for r in t["rows"]} for t in touches(conn, "raw_shop.orders", {"id": 13})["touches"]}
    assert seen["marts.down"] == {10, 13} and seen["marts.pair"] == {10, 11, 12, 13}


def test_a_shape_without_a_rule_still_tells_its_changes(shop):
    shop.target("""create view marts.odd as with recursive t as (select customer_id, amount as s from raw_shop.orders
        union all select customer_id, s from t) cycle s set again using path select customer_id, s from t where not again""")  # endless without
    start = moment(shop)
    shop.source("update orders set amount = 1 where id = 12")
    shop.load()
    answer = shop.why("marts.odd", {"customer_id": 3}, since=start)
    assert answer["rows"][0]["made_of"] is None and "SEARCH and CYCLE" in answer["notes"][0]
    assert answer["changes"][0]["by"][0]["rows"][0]["key"] == {"id": 12}


# the rules, by brute force: over the makers alone every row comes again, and no row that is no maker is needed for it

SHAPES = {
"agg join": "with o as (select * from base.orders where amount>0) select c.name, sum(o.amount) as total, count(*) n from o join base.customers c on c.id=o.customer_id group by 1",
"left join": "select c.id, c.name, o.id as order_id from base.customers c left join base.orders o on o.customer_id=c.id and o.amount>50",
"dedupe": "select id, customer_id, amount from (select *, row_number() over (partition by customer_id order by day desc, id desc) rn from base.orders) x where rn=1",
"distinct": "select distinct customer_id, amount>50 as big from base.orders",
"distinct on": "select distinct on (customer_id) customer_id, id, amount from base.orders order by customer_id, day desc, id",
"union all": "select id, 'c' as k from base.customers union all select customer_id, 'o' from base.orders where amount>80",
"union": "select id from base.customers union select customer_id from base.orders",
"except": "select id from base.customers except select customer_id from base.orders",
"intersect": "select id from base.customers intersect select customer_id from base.orders",
"exists": "select c.name from base.customers c where exists (select 1 from base.orders o where o.customer_id=c.id and o.amount>70)",
"not exists": "select c.name from base.customers c where not exists (select 1 from base.orders o where o.customer_id=c.id and o.amount>70)",
"in": "select c.name from base.customers c where c.id in (select customer_id from base.orders where amount>70)",
"not in": "select c.name from base.customers c where c.id not in (select customer_id from base.orders where amount>70 and customer_id is not null)",
"scalar": "select c.name, (select max(amount) from base.orders o where o.customer_id=c.id) as top from base.customers c",
"scalar global": "select id, amount/(select sum(amount) from base.orders) as share from base.orders",
"window lag": "select id, amount - lag(amount) over (partition by customer_id order by id) as d from base.orders",
"window sum": "select customer_id, day, sum(amount) over (partition by customer_id order by id) as running from base.orders",
"agg+window": "select customer_id, sum(amount) as s, rank() over (order by coalesce(sum(amount), 0) desc) as r from base.orders group by customer_id",
"having": "select customer_id, count(*) n from base.orders group by customer_id having count(*)>3",
"global agg": "select count(*) n, sum(amount) s from base.orders where amount > 1000",
"filter": "select customer_id, sum(amount) filter (where day>'2026-01-05') as s from base.orders group by 1",
"limit": "select id, amount from base.orders order by amount desc nulls last, id limit 3",
"cte twice": "with t as (select customer_id, sum(amount) s from base.orders group by 1) select a.customer_id, a.s, b.s as o from t a join t b on b.customer_id=a.customer_id+1",
"case": "select c.name, coalesce(sum(case when o.amount>50 then 1 else 0 end),0) as big from base.customers c left join base.orders o on o.customer_id=c.id group by c.name",
"group expr": "select date_trunc('month', day)::date as m, count(distinct customer_id) as buyers from base.orders group by date_trunc('month', day)::date",
"nested": "with a as (select customer_id, day, sum(amount) s from base.orders group by customer_id, day), b as (select customer_id, avg(s) m from a group by 1) select c.name, b.m from base.customers c join b on b.customer_id=c.id where b.m > 30",
"lateral": "select c.id, x.id as last_order from base.customers c cross join lateral (select o.id from base.orders o where o.customer_id=c.id order by o.day desc, o.id limit 1) x",
"values join": "select o.id, v.label from base.orders o join (values (true,'big'),(false,'small')) v(b,label) on v.b=(o.amount>50)",
"generate_series": "select d::date as day, count(o.id) n from generate_series('2026-01-01'::date,'2026-01-10'::date,'1 day') d left join base.orders o on o.day=d::date group by 1",
"string_agg": "select customer_id, string_agg(id::text, ',' order by id) as ids from base.orders group by customer_id",
"self join": "select a.id, b.id as other from base.orders a join base.orders b on a.customer_id=b.customer_id and a.id<b.id",
"keyless dup": "select what, count(*) n from base.events group by what",
"full join": "select coalesce(c.id,o.customer_id) id, count(o.id) n from base.customers c full join base.orders o on o.customer_id=c.id group by 1",
"distinct window": "select distinct customer_id, first_value(amount) over (partition by customer_id order by id) f from base.orders",
"group alias": "select customer_id as cust, day as d, count(*) from base.orders group by cust, d",
"agg of window": "select customer_id, max(rn) m from (select customer_id, row_number() over (partition by customer_id order by id) rn from base.orders) z group by customer_id",
"any": "select name from base.customers where id = any (select customer_id from base.orders where amount > 70)",
"or exists": "select name from base.customers c where id=1 or exists (select 1 from base.orders o where o.customer_id=c.id and amount>90)",
"running all": "select day, sum(sum(amount)) over (order by day) as cum from base.orders group by day",
"select star": "select * from base.orders",
"named window": "select id, sum(amount) over w as s from base.orders window w as (partition by customer_id)",
"window over group": "select customer_id, day, sum(sum(amount)) over w as s from base.orders group by 1, 2 window w as (partition by customer_id order by day)",
"in pair": "select id from base.orders where (customer_id, day) in (select customer_id, max(day) from base.orders group by 1)",
"union in cte": "with a as (select id from base.customers union all select customer_id from base.orders) select id, count(*) n from a group by id",
"join of groups": "select a.customer_id, a.n, b.n as m from (select customer_id, count(*) n from base.orders where amount > 50 group by 1) a full join (select customer_id, count(*) n from base.orders where amount <= 50 group by 1) b using (customer_id)",
"parentheses": "select c.name, o.id, e.what from ((base.customers c left join base.orders o on o.customer_id = c.id) join base.events e on e.what = 'a')",
"rollup": "select customer_id, day, sum(amount) s, grouping(customer_id) g from base.orders group by rollup(customer_id, day)",
"cube over window": "select customer_id, day, sum(amount) s, rank() over (partition by grouping(customer_id) order by sum(amount)) r from base.orders group by cube(customer_id, day)",
"grouping sets": "select c.name, o.day, count(*) n from base.customers c join base.orders o on o.customer_id = c.id group by grouping sets ((c.name), (o.day), ())",
"two windows": "select id, sum(amount) over (partition by customer_id) a, count(*) over (partition by day) b from base.orders",
"two sums": "select a.s, b.n from (select sum(amount) s from base.orders) a cross join (select count(*) n from base.customers) b",
"average and absent": "select count(*) n from base.customers c where c.id > (select avg(id) - 2 from base.customers) and not exists (select 1 from base.orders o where o.customer_id = c.id)",
"comma and exists": "select c.name, e.what from base.customers c, base.events e where exists (select 1 from base.orders o where o.customer_id = c.id)",
"union limit": "select id from base.customers union all select customer_id from base.orders where customer_id < 3 order by id limit 4",
"names for columns": "select x.a from (select id, name from base.customers) x(a, b) where x.b <> 'N1'",
"except with nulls": "select count(*) n from (select customer_id, amount from base.orders except select customer_id, amount from base.orders where day > '2026-02-01') x",
"intersect with nulls": "select customer_id, amount from base.orders intersect select customer_id, amount from base.orders where id < 15",
"union limit with nulls": "select customer_id, amount from base.orders union select customer_id, null from base.orders order by 1 nulls first, 2 nulls first limit 5",
"union of types": "with a as (select id, 1 as v, null as w from base.customers union all select id, amount, day from base.orders) select v, max(w) m, count(*) n from a group by v",
"lag of groups": "select customer_id, day, sum(amount) - lag(sum(amount)) over (partition by customer_id order by day) as d from base.orders group by 1, 2",
"lead by two": "select id, lead(amount, 2, -1) over (order by day desc nulls last, id) as d, lag(id) over w as w from base.orders window w as (partition by customer_id order by id)",
"lead by one": "select id, lead(amount, 1, -1) over (partition by customer_id order by day desc nulls last, amount) as d, lag(id) over w as w, lag(day) over (w order by id) as v from base.orders window w as (partition by customer_id)",
"offset": "select id, amount from base.orders order by amount nulls last, id limit 2 offset 3",
"offset of union": "select id from base.customers union select customer_id from base.orders order by id nulls last limit 2 offset 1",
"is not null": "select customer_id, sum(amount) s from (select customer_id, amount from base.orders where customer_id is not null) o group by 1",
"share by scalar": "select customer_id c, sum(amount) / (select sum(amount) from base.orders) s from base.orders group by 1",
"share by window": "select customer_id c, sum(amount / t) s from (select customer_id, amount, sum(amount) over () t from base.orders) x group by 1",
"share by join": "select customer_id c, sum(amount) / max(t) s from base.orders cross join (select sum(amount) t from base.orders) x group by 1",
"share by left join": "select o.customer_id c, max(s) s from base.orders o left join (select customer_id, sum(amount) s from base.orders where amount > 20 group by 1) x on x.customer_id = o.customer_id group by 1",
"left join of nulls": "select o.customer_id c, count(x.id) n from base.orders o left join (select null::int id from base.customers) x on o.amount > 30 group by 1",
"layer read twice": "with a as (select id, customer_id c, amount v from base.orders), b as (select c, sum(v) v from a group by c), a1 as (select a.c, a.v + b.v v from a left join b on a.c = b.c) select a1.c, sum(a1.v + b.v) v from a1 join b on a1.c = b.c group by 1",
"with inside with": "with t as (select customer_id c, amount a from base.orders) select * from (with t as (select c, count(*) n from t group by c) select * from t) x",
"with inside with, window": "with t as (select customer_id c, amount a from base.orders), u as (with t as (select c, a, sum(a) over (partition by c) n from t), v as (select * from t) select * from v) select u.c, u.n, t.a from u join t on t.c = u.c",
"offset of groups": "select customer_id c, sum(amount) s from base.orders where customer_id is not null group by 1 order by 1 limit 2 offset 1",
"offset of windows": "select id, sum(amount) over (partition by customer_id) s from base.orders order by id limit 3 offset 2",
"offset of distinct on": "select distinct on (customer_id) customer_id c, id from base.orders order by 1, 2 offset 1",
"left of in": "select id from base.customers where (select max(customer_id) from base.orders) in (select id from base.customers)",
"one name inside and out": "select o.c, max(x.t) t from (select x.customer_id c from base.orders x left join base.customers y on y.id = x.customer_id) o cross join (select sum(amount) t from base.orders) x group by 1",
"subquery as a column": "select id, (select max(id) from base.orders) m from base.customers",
"subquery as the only column": "select distinct (select max(amount) from base.orders where id < 9) from base.customers",
"subquery as a column in an aggregate": "select customer_id, (select max(id) from base.customers) m, count(*) from base.orders group by 1",
"distinct limit of groups": "select distinct customer_id % 2 k, count(*) > 5 n from base.orders group by customer_id order by 1 nulls last, 2 limit 2",
"array of": "select c.id, array_to_string(array(select o.id from base.orders o where o.customer_id = c.id order by 1), ',') a from base.customers c",
"jsonb_agg": "select jsonb_agg(amount order by id)::text from base.orders where customer_id = 3",
"json limit": "select id, to_json(day) js from base.orders order by id limit 3",
"many unions": "select id from base.customers union all select customer_id from base.orders union all (select id from base.orders where id < 4 union select 1) union all select 7",
"recursive": "with recursive t as (select id, customer_id c, 1 as n from base.orders where id < 4 union all select o.id, o.customer_id, t.n + 1 from base.orders o join t on o.id = t.id + 5) select * from t",
"recursive distinct": "with recursive t(k, v) as (select customer_id, amount from base.orders union select c.id + 1, t.v from t, base.customers c where c.id = t.k) select k, sum(v) s from t group by k",
"recursive numbers": "with recursive n(d) as (values (1) union all select d + 1 from n where d < 6) select n.d, count(o.id) c from n left join base.orders o on o.customer_id = n.d group by 1",
"recursive read twice": "with recursive a as (select id, name from base.customers), t as (select id, name from a where id = 1 union all select a.id, t.name || a.name from a join t on a.id = t.id + 1) select x.id, y.name from t x join t y on y.id = x.id + 1",
"names for columns of a table": "select o.a, x.k from base.orders o(a, b) join base.customers x(k) on x.k = o.b",
"group by a subquery": "select (select c.id from base.customers c where c.id = o.customer_id) k, count(*) n from base.orders o group by 1",
"distinct on an alias": "select distinct on (k) customer_id % 2 as k, id from base.orders order by k nulls last, id",
"a whole row": "select md5(to_jsonb(o)::text) h, x::text t from base.orders o join (select id, name from base.customers) x on x.id = o.customer_id",
"sum over what is not in": "select sum(s) from (select customer_id c, sum(sum(amount)) over (order by customer_id) s from base.orders group by 1) x where c not in (select id from base.customers where id < 3)",
"running total down": "select id, sum(amount) over (partition by customer_id order by day desc, amount nulls first) s from base.orders",
"moving average": "select id, avg(amount) over (order by day, id rows between 2 preceding and current row) a, max(id) over (order by amount desc nulls last, id rows between unbounded preceding and 1 preceding) m from base.orders",
"to the end": "select id, sum(amount) over (order by id rows between current row and unbounded following) s, ntile(3) over (order by id) n from base.orders",
"rank over names": "select id, rank() over w r, lag(amount, 2) over w l, lead(id, 3) over w f from base.orders window w as (partition by customer_id order by day, id)",
"running total of a join": "select o.id, c.name, sum(o.amount) over (order by c.name, o.id) s from base.orders o left join base.customers c on c.id = o.customer_id",
"distinct limit": "select distinct customer_id from base.orders order by customer_id limit 2",
}


@pytest.fixture
def base(rv):
    dice = random.Random(1)
    orders = [(i, dice.choice([1, 2, 3, 4, 5, None]), dice.choice([None, 0, *[dice.randint(1, 99) for _ in range(6)]]),
               f"2026-0{dice.randint(1, 2)}-0{dice.randint(1, 9)}") for i in range(1, 25)]
    with psycopg.connect(rv.target_url, autocommit=True) as conn, conn.cursor() as c:
        c.execute("create schema base; create table base.orders(id int, customer_id int, amount numeric, day date);"
                  "create table base.customers(id int, name text); create table base.events(what text, at date)")
        c.executemany("insert into base.orders values (%s, %s, %s, %s)", orders)
        c.execute("insert into base.customers select i, 'N' || i % 6 from generate_series(1, 7) i;"
                  "insert into base.events select case when i % 2 = 0 then 'a' else 'b' end, '2026-01-01' from generate_series(1, 9) i")
        yield c


COLUMNS = {"base": {"orders": {"id": "int", "customer_id": "int", "amount": "numeric", "day": "date"},
                    "customers": {"id": "int", "name": "text"}, "events": {"what": "text", "at": "date"}}}


def qualified(sql):
    q = parse_one(sql, read="postgres")
    prepared(q)
    q = qualify(q, schema=COLUMNS, dialect="postgres", validate_qualify_columns=False, quote_identifiers=True)
    settled(q, lambda t: list(COLUMNS["base"].get(t.name, ())))
    unread(q)
    return q


@pytest.mark.parametrize("part", range(4))  # so that they run beside each other
def test_every_rule_proves_itself_and_leaves_no_maker_out(base, part):
    everything = {(t, at) for t in COLUMNS["base"] for at, in base.execute(f"select ctid::text from base.{t}").fetchall()}
    wrong = []
    for shape, sql in list(SHAPES.items())[part::4]:
        q = qualified(sql)
        reached = numbered(q)[2]  # the others are asked for what is absent, and read whole
        uses = makers(q, lambda t: parse_one("ctid::text", read="postgres"))
        found = {row: set() for row in base.execute(sql).fetchall()}
        for u in uses:
            for *row, at in base.execute(u.query.sql("postgres")).fetchall():
                found.setdefault(tuple(row), set()).add((u.number, at)) if at else None

        def over(rows, but=None):
            """The query's rows over those of `rows`, (use, place), or over every row but one, (table, place)."""
            part = q.copy()
            for n, t in enumerate(list(part.find_all(exp.Table))):
                if t.db == "base" and (but or n in reached):
                    at = ", ".join(f"'{at}'" for use, at in rows if use == n) or "NULL"
                    keep = f"ctid::text in ({at})" if but is None else f"ctid::text <> '{but[1]}'" if but[0] == t.name else "true"
                    only = parse_one(f"select * from base.{t.name} where {keep}", read="postgres").subquery(
                        exp.to_identifier(t.alias_or_name, quoted=True))
                    only.set("joins", t.args.get("joins"))
                    t.replace(only)
            return set(base.execute(part.sql("postgres")).fetchall())
        if set(found) != set(base.execute(sql).fetchall()):
            wrong.append((shape, "other rows"))
        if lost := [row for row, rows in found.items() if row not in over(rows)]:
            wrong.append((shape, "no proof", lost[0]))
        tables = {u.number: u.table.name for u in uses}
        for row, rows in list(found.items())[:4]:
            of = {(tables[n], at) for n, at in rows}
            if shape == "sum over what is not in":  # which any customer less would change, by its absence
                continue
            if needed := [one for one in sorted(everything - of) if row not in over(rows, but=one)]:
                wrong.append((shape, "a maker is missing", row, needed[0]))
        # what is known of a row takes nothing from it
        for row, rows in list(found.items())[:3] if shape != "json limit" else ():
            known = dict(zip(q.named_selects, row))
            narrow = {(u.number, at) for u in makers(q, lambda t: parse_one("ctid::text", read="postgres"), known)
                      for *same, at in base.execute(u.query.sql("postgres")).fetchall() if at and tuple(same) == row}
            if narrow != rows:
                wrong.append((shape, "known values change the makers", row, narrow ^ rows))
        # the other way round, one row of a table names the rows it makes
        for table, at in sorted({(tables[n], at) for rows in found.values() for n, at in rows})[::7]:
            ways = makers(q, lambda t: parse_one("ctid::text", read="postgres"), only=lambda t: parse_one(
                f"ctid::text = '{at}'" if t.name == table else "false", read="postgres"))
            to = {tuple(row) for u in ways for *row, place in base.execute(u.query.sql("postgres")).fetchall() if place}
            if to != {row for row, rows in found.items() if (table, at) in {(tables[n], a) for n, a in rows}}:
                wrong.append((shape, "the other way round", table, at))
    assert not wrong, "\n".join(map(str, wrong))


@pytest.mark.parametrize("sql, said", [
    ("with recursive t as (select id a from base.orders union all select a + 1 from t where a < 3) cycle a set c using p select a from t", "CYCLE"),
    ("select a.id, b.id from base.orders a, base.orders b", "two columns of one name")])
def test_a_shape_without_a_rule_is_named(sql, said):
    with pytest.raises(Unsupported, match=said):
        makers(qualify(parse_one(sql, read="postgres"), schema=COLUMNS, dialect="postgres"), lambda t: parse_one("to_jsonb(ctid::text)", read="postgres"))
