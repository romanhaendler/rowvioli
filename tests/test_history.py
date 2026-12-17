"""A change log that exists is complete, and it says when; its history view (spec tests 10 to 20)."""
import time

import psycopg
import pytest

from test_checks import failed
from test_run import apply, definition, erp, ok, rows, run  # noqa: F401 (erp is a fixture)

HISTORY = "select customer_no, city, _valid_from, _valid_to from raw_erp.customers__history"
MIRROR = "select customer_no, name, city from raw_erp.customers"
ORDER = " order by customer_no, _valid_from"
LOADED_AT = "select loaded_at from _rowvioli.tables"


def again(rv):
    rv.target("update _rowvioli.tables set requested_at = now()")
    ok(rv)
    return rv.target(LOADED_AT)[0][0]


def test_the_history_view_gives_every_version_with_the_time_it_was_valid(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.source("delete from customers where customer_no = 2")
    second = again(erp)
    assert first < second
    assert erp.target(HISTORY + ORDER) == [
        (1, "Bonn", first, second), (1, "Köln", second, None), (2, "Essen", first, second), (3, None, first, None)]
    assert erp.target("select distinct _loaded_at from raw_erp.customers__log where _run = "
                      "(select max(run) from _rowvioli.runs)") == [(second,)]


def at(rv, moment):
    """The table as it was at a moment: the one condition of docs/target.md "History"."""
    return rows(lambda q: rv.target(q, [moment, moment]), "select customer_no, name, city from "
                "raw_erp.customers__history where _valid_from <= %s and (_valid_to > %s or _valid_to is null)")


def test_the_condition_for_a_moment_gives_the_mirror_as_it_was_then(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    then = rows(erp.target, MIRROR)
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.source("delete from customers where customer_no = 2")
    erp.source("insert into customers values (4, 'Dora', 'Bonn')")
    second = again(erp)
    assert at(erp, first + (second - first) / 2) == then
    assert at(erp, second) == rows(erp.target, MIRROR) != then


def test_a_row_deleted_and_back_shows_two_periods_with_a_gap(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    erp.source("delete from customers where customer_no = 2")
    second = again(erp)
    erp.source("insert into customers values (2, 'Ben', 'Essen')")
    third = again(erp)
    assert erp.target(HISTORY + " where customer_no = 2" + ORDER) == [(2, "Essen", first, second),
                                                                       (2, "Essen", third, None)]


def test_a_new_source_column_appears_in_the_view_empty_in_the_older_versions(erp):
    ok(erp)
    erp.source("alter table customers add column phone text")
    erp.source("update customers set phone = '0228' where customer_no = 1")
    again(erp)
    assert erp.target("select customer_no, phone, _valid_to is null from raw_erp.customers__history"
                      " where customer_no = 1 order by _valid_from") == [(1, None, False), (1, "0228", True)]


def test_a_dropped_history_view_is_there_again_after_the_next_run(erp):
    ok(erp)
    erp.target("drop view raw_erp.customers__history")
    again(erp)
    assert at(erp, erp.target(LOADED_AT)[0][0]) == rows(erp.target, MIRROR)


def test_a_table_without_a_key_or_with_log_false_has_no_change_log_and_no_history_view(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log = false }\n"public.notes" = {}\n'))
    ok(erp)
    assert erp.target("select to_regclass(n) from unnest(array['raw_erp.customers__log', 'raw_erp.customers__history',"
                      " 'raw_erp.notes__log', 'raw_erp.notes__history']) n") == [(None,)] * 4


def test_the_view_is_read_by_a_role_with_rights_on_the_tables_schema_and_none_on_rowvioli(erp):
    ok(erp)
    with psycopg.connect(erp.target_url, autocommit=True) as c:
        role = "reader_" + c.execute("select current_database()").fetchone()[0]
        c.execute(f"create role {role}")
        c.execute(f"grant usage on schema raw_erp to {role}")
        c.execute(f"grant select on all tables in schema raw_erp to {role}")
        c.execute(f"set role {role}")
        assert c.execute("select count(*) from raw_erp.customers__history").fetchone() == (3,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select * from _rowvioli.runs")


GRANTS = """select a.privilege_type, case a.grantee when 0 then 'public' else a.grantee::regrole::text end,
                  a.is_grantable, null::name from pg_class r, aclexplode(r.relacl) a
             where r.oid = 'raw_erp.customers__history'::regclass and a.grantee <> r.relowner
            union all
            select a.privilege_type, case a.grantee when 0 then 'public' else a.grantee::regrole::text end,
                   a.is_grantable, c.attname from pg_attribute c, aclexplode(c.attacl) a
             where c.attrelid = 'raw_erp.customers__history'::regclass order by 4 nulls first, 2"""


def test_a_history_view_built_anew_keeps_the_grants_given_on_it_by_name(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], renamed = { town = "city" } }\n'))
    ok(erp)
    role = "reader_" + erp.target("select current_database()")[0][0]
    erp.target(f"create role {role}")
    try:
        erp.target(f"grant usage on schema raw_erp to {role}")
        erp.target(f"grant select on raw_erp.customers__history to {role} with grant option")
        erp.target("grant select (city) on raw_erp.customers__history to public")
        for change in ["alter table customers rename column city to town", "alter table customers drop column name",
                       '"public.customers" = { key = ["customer_no", "town"] }\n']:
            if change.startswith("alter"):
                erp.source(change)
            else:
                erp.source("update customers set town = 'Ulm' where town is null")  # a key column holds no null
                apply(erp, definition(erp, change))
            again(erp)
            # the column granted follows its rename
            assert erp.target(GRANTS) == [("SELECT", role, True, None), ("SELECT", "public", False, "town")], change
            with psycopg.connect(erp.target_url, autocommit=True) as c:
                c.execute(f"set role {role}")
                assert c.execute("select count(*) from raw_erp.customers__history").fetchone() == \
                    erp.target("select count(*) from raw_erp.customers__history")[0], change
    finally:
        erp.target(f"drop owned by {role}")
        erp.target(f"drop role {role}")


WORKER = """GRANT USAGE ON SCHEMA _rowvioli TO {0};
GRANT SELECT ON _rowvioli.sources, _rowvioli.tables, _rowvioli.meta, _rowvioli.status TO {0};
GRANT UPDATE ON _rowvioli.tables TO {0};
GRANT SELECT, INSERT, UPDATE ON _rowvioli.runs TO {0};
GRANT USAGE ON ALL SEQUENCES IN SCHEMA _rowvioli TO {0};
GRANT SELECT, INSERT, UPDATE, DELETE ON _rowvioli.columns TO {0};
GRANT SELECT, INSERT ON _rowvioli.columns__log TO {0};
GRANT SELECT ON _rowvioli.freshness TO {0};
GRANT CREATE ON DATABASE {1} TO {0}"""  # docs/operation.md "The target"


@pytest.mark.parametrize("runs_as", ["a superuser", "a member of the grantor", "a worker's role alone",
                                     "a member of a grantor without its schema"])
def test_a_grant_passed_on_with_the_grant_option_comes_back_from_its_grantor_where_the_runs_role_may_act_as_it(
        erp, runs_as):
    db = erp.target("select current_database()")[0][0]
    worker, lender, borrower = (f"{name}_{db}" for name in ("worker", "lender", "borrower"))
    env = {}
    try:
        erp.target(f"create role {lender}; create role {borrower}")
        if runs_as != "a superuser":  # roles belong to the cluster: each its own name
            erp.target(f"create role {worker} login password 'w'")
            for statement in WORKER.format(worker, db).split(";\n"):
                erp.target(statement)
            env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        if runs_as.startswith("a member of"):
            erp.target(f"grant {lender} to {worker}")
        assert erp.run("run", env=env).returncode == 0
        erp.target(f"grant usage on schema raw_erp to {lender}, {borrower}")
        erp.target(f"grant select on raw_erp.customers__history to {lender} with grant option")
        with psycopg.connect(erp.target_url, autocommit=True) as c:
            c.execute(f"set role {lender}")
            c.execute(f"grant select on raw_erp.customers__history to {borrower}")
            c.execute(f"grant select (city) on raw_erp.customers__history to {borrower}")
        if runs_as == "a member of a grantor without its schema":  # it could not give the grant any more
            erp.target(f"revoke usage on schema raw_erp from {lender}")
        erp.source("alter table customers drop column name")  # the history view is built anew
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert erp.run("run", env=env).returncode == 0
        grantors = """select a.grantee::regrole::text, a.grantor::regrole::text, c.attname from pg_class r
                        cross join lateral (select null::name attname, relacl acl union all select attname, attacl
                                              from pg_attribute where attrelid = r.oid and attacl is not null) c,
                        aclexplode(c.acl) a where r.oid = 'raw_erp.customers__history'::regclass
                        and a.grantee = %s::regrole"""
        # where the run's role may not act as the grantor, it gives the grant itself, as decision 54 says
        by = lender if runs_as in ("a superuser", "a member of the grantor") else worker
        assert sorted(erp.target(grantors, [borrower]), key=repr) == [(borrower, by, "city"), (borrower, by, None)]
        erp.target(f"revoke select on raw_erp.customers__history from {lender} cascade")  # takes the table's grant
        assert [g for g in erp.target(grantors, [borrower]) if not g[2]] == ([] if by == lender else
                                                                             [(borrower, by, None)])
    finally:
        erp.target("drop view if exists raw_erp.customers__history")  # with the grants on it, whoever gave them
        for role in (borrower, lender, worker):
            if erp.target("select 1 from pg_roles where rolname = %s", [role]):
                erp.target(f"drop owned by {role} cascade; drop role {role}")


OWNED = ('the history view "raw_erp"."customers__history" is owned by {other}, which the run cannot keep as its owner '
         "when it creates the view again for a change of columns: the worker's role must be a member of {other}, and "
         '{other} needs CREATE on schema raw_erp and UPDATE on the change log "raw_erp"."customers__log"; or give it '
         'back, ALTER VIEW "raw_erp"."customers__history" OWNER TO "{worker}"')


@pytest.mark.parametrize("taken, says", [
    # ticket 15, X4: the history view, which the run creates again for a change of columns
    ("alter view raw_erp.customers__history owner to {other}", OWNED),
    # C3: a table that inherits from the mirror, which a change of the mirror's columns reaches
    ("create table raw_erp.vip () inherits (raw_erp.customers); alter table raw_erp.vip owner to {other}",
     "must be owner of table vip: the worker's role must own it, or be a member of the role that owns it, to change "
     "its columns with the mirror's (ALTER TABLE <it> OWNER TO \"{worker}\")"),
    # B2: a role the worker's role is a member of that only reads: a lock of the view takes its owner's rights on the
    # change log, and the view would be given back to it
    ("grant {other} to {worker}; alter view raw_erp.customers__history owner to {other}", OWNED)])
def test_an_object_of_another_role_that_a_change_of_columns_reaches_is_named_with_the_way_out(erp, taken, says):
    db = erp.target("select current_database()")[0][0]
    worker, other = f"worker_{db}", f"other_{db}"
    try:
        erp.target(f"create role {other}; create role {worker} login password 'w'")
        for statement in WORKER.format(worker, db).split(";\n"):
            erp.target(statement)
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        assert erp.run("run", env=env).returncode == 0
        erp.target(f"grant usage, create on schema raw_erp to {other}; grant select on all tables in schema raw_erp "
                   f"to {other}")
        erp.target(taken.format(other=other, worker=worker))
        erp.source("alter table customers drop column city")
        erp.target("update _rowvioli.tables set requested_at = now()")
        r = erp.run("run", env=env)
        assert r.returncode == 1
        assert erp.target("select reason from _rowvioli.runs order by run desc limit 1")[0][0] == says.format(other=other, worker=worker)
    finally:
        erp.target("drop table if exists raw_erp.vip; drop view if exists raw_erp.customers__history")
        for role in (other, worker):
            erp.target(f"drop owned by {role} cascade; drop role {role}")


OTHERS = ("{names} belong to {owners}, whose member the worker's role {worker} is not, and a run needs the rights of "
          "their owner: the mirror, its change log and its history view must belong to the worker's role, or to one "
          "it is a member of: {way}")


@pytest.mark.parametrize("change", ["update customers set city = 'Ulm'", "alter table customers drop column city",
                                    "alter table customers add column phone text"])
def test_a_mirror_made_by_another_role_names_its_owner_in_the_first_stop(erp, change):
    # the cast in place failed with permission denied for table customers, then customers__log, then the ownership
    db = erp.target("select current_database()")[0][0]
    worker = f"worker_{db}"
    try:
        erp.target(f"create role {worker} login password 'w'")
        for statement in WORKER.format(worker, db).split(";\n"):
            erp.target(statement)
        ok(erp)  # made by the superuser
        erp.target(f"grant usage, create on schema raw_erp to {worker}")
        erp.source(change)
        erp.target("update _rowvioli.tables set requested_at = now()")
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        assert erp.run("run", env=env).returncode == 1
        statements = "; ".join(f'ALTER {kind} "raw_erp"."{name}" OWNER TO "{worker}"' for kind, name in [
            ("TABLE", "customers"), ("TABLE", "customers__log"), ("VIEW", "customers__history")])
        assert erp.target("select reason from _rowvioli.runs order by run desc limit 1") == [(OTHERS.format(
            names="raw_erp.customers, raw_erp.customers__log and raw_erp.customers__history", owners="postgres",
            worker=worker, way=statements),)]
        erp.target(statements)
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert erp.run("run", env=env).returncode == 0
    finally:
        erp.target(f"drop owned by {worker} cascade; drop role {worker}")


def test_a_lock_the_run_is_refused_fails_at_once_with_its_own_reason_not_after_10s_of_tries(erp):
    db = erp.target("select current_database()")[0][0]
    worker, other = f"worker_{db}", f"other_{db}"
    try:
        erp.target(f"create role {other}; create role {worker} login password 'w'")
        for statement in WORKER.format(worker, db).split(";\n"):
            erp.target(statement)
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        assert erp.run("run", env=env).returncode == 0
        # the change log is another role's, which the worker may read but not lock
        erp.target(f"alter table raw_erp.customers__log owner to {other}; grant select on raw_erp.customers__log to {worker}")
        erp.source("alter table customers drop column city")
        erp.target("update _rowvioli.tables set requested_at = now()")
        started = time.monotonic()
        assert erp.run("run", env=env).returncode == 1
        assert time.monotonic() - started < 8
        one = OTHERS.replace("belong to", "belongs to", 1).replace("of their owner", "of its owner")  # a shakedown's
        assert erp.target("select reason from _rowvioli.runs order by run desc limit 1") == [(one.format(
            names="raw_erp.customers__log", owners=other, worker=worker, way='ALTER TABLE "raw_erp"."customers__log" '
            f'OWNER TO "{worker}"'),)]
    finally:
        erp.target("drop view if exists raw_erp.customers__history")
        for role in (other, worker):
            erp.target(f"drop owned by {role} cascade; drop role {role}")


@pytest.mark.parametrize("change", ["alter table customers drop column name",  # the view is created anew
                                    "alter table customers add column phone text"])  # the view is replaced
def test_a_persons_comments_options_triggers_and_rules_on_the_history_view_are_carried_over(erp, change):
    ok(erp)  # ticket 15, B2: as its grants are
    view = "raw_erp.customers__history"
    erp.target(f"""comment on view {view} is 'the customers as they were';
                   comment on column {view}.city is 'where they live';
                   alter view {view} set (security_barrier = true);
                   create function public.refuse() returns trigger language plpgsql as $$ begin return null; end $$;
                   create trigger refuse instead of insert on {view} for each row execute function public.refuse();
                   create rule keep as on delete to {view} do instead nothing;
                   comment on trigger refuse on {view} is 'no inserts';
                   comment on rule keep on {view} is 'no deletes';
                   alter view {view} alter column city set default 'nowhere'""")
    on_the_view = f"""select obj_description('{view}'::regclass, 'pg_class'),
                             col_description('{view}'::regclass, (select attnum from pg_attribute
                                             where attrelid = '{view}'::regclass and attname = 'city')),
                             (select reloptions::text from pg_class where oid = '{view}'::regclass),
                             (select string_agg(tgname || ': ' || obj_description(oid, 'pg_trigger'), ',')
                                from pg_trigger where tgrelid = '{view}'::regclass),
                             (select string_agg(rulename || ': ' || obj_description(oid, 'pg_rewrite'), ',')
                                from pg_rewrite where ev_class = '{view}'::regclass and rulename <> '_RETURN'),
                             (select pg_get_expr(adbin, adrelid) from pg_attrdef where adrelid = '{view}'::regclass)"""
    before = erp.target(on_the_view)
    erp.source(change)
    again(erp)
    assert erp.target(on_the_view) == before == [
        ("the customers as they were", "where they live", "{security_barrier=true}", "refuse: no inserts",
         "keep: no deletes", "'nowhere'::text")]


def test_the_owner_a_person_gave_the_history_view_is_given_back_after_the_run_creates_it_again(erp):
    ok(erp)  # ticket 15, B2: the run's role, a superuser here, may act as the owner; created again it was the run's
    other = "other_" + erp.target("select current_database()")[0][0]
    try:
        erp.target(f"create role {other}; grant usage, create on schema raw_erp to {other}; "
                   f"grant select, update on raw_erp.customers__log to {other}; "
                   f"alter view raw_erp.customers__history owner to {other}")
        erp.source("alter table customers drop column name")
        again(erp)
        assert erp.target("select relowner::regrole::text from pg_class where oid = "
                          "'raw_erp.customers__history'::regclass") == [(other,)]
    finally:
        erp.target(f"drop owned by {other} cascade; drop role {other}")


def test_a_history_view_given_to_a_role_that_only_reads_stops_a_change_of_columns_with_the_way_out(erp):
    ok(erp)  # ticket 15, B2: a lock of the view takes its owner's rights on the change log; it said permission denied
    other = "other_" + erp.target("select current_database()")[0][0]
    try:
        erp.target(f"create role {other}; grant usage on schema raw_erp to {other}; "
                   f"grant select on raw_erp.customers__log to {other}; "
                   f"alter view raw_erp.customers__history owner to {other}")
        erp.source("alter table customers drop column name")
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert failed(erp) == OWNED.format(other=other, worker="postgres")
        erp.target('ALTER VIEW "raw_erp"."customers__history" OWNER TO postgres')  # the way out
        again(erp)
    finally:
        erp.target(f"drop owned by {other} cascade; drop role {other}")


def test_a_rule_on_the_history_view_that_names_a_column_the_run_renames_stops_it_with_the_way_out(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], renamed = { town = "city" } }\n'))
    ok(erp)  # ticket 15, B2: created again, the rule would name a column the view has no more, or another one
    erp.target("create rule keep as on update to raw_erp.customers__history where old.city is null "
               "do instead nothing")
    erp.source("alter table customers rename column city to town")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "the history view raw_erp.customers__history is created again for a change of columns, but rule keep on it "
        "names column city of raw_erp.customers__history, which this run renames or drops, so it cannot be carried "
        "over: change or drop that, and the next run goes on")
    erp.target("drop rule keep on raw_erp.customers__history")  # the way out
    again(erp)
    assert erp.target("select town from raw_erp.customers order by customer_no") == [("Bonn",), ("Essen",), (None,)]


@pytest.mark.parametrize("given", ["usage", "no right"])  # ticket 15, I3: told CREATE alone, one without USAGE looped
def test_a_worker_without_its_rights_on_a_schema_it_did_not_create_is_told_them_and_loads_once_given(erp, given):
    db = erp.target("select current_database()")[0][0]
    worker = f"worker_{db}"
    try:
        erp.target(f"create role {worker} login password 'w'; create schema raw_erp")
        if given == "usage":
            erp.target(f"grant usage on schema raw_erp to {worker}")
        for statement in WORKER.format(worker, db).split(";\n"):
            erp.target(statement)
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        assert erp.run("run", env=env).returncode == 1
        reason = erp.target("select reason from _rowvioli.runs")[0][0]
        assert reason == ("permission denied for schema raw_erp: the worker's role needs USAGE and CREATE on it (GRANT "
                          f'USAGE, CREATE ON SCHEMA "raw_erp" TO "{worker}")')
        erp.target(reason.rpartition("(")[2].rstrip(")"))  # the way out, as pasted
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert erp.run("run", env=env).returncode == 0
    finally:
        erp.target(f"drop owned by {worker} cascade; drop role {worker}")


@pytest.mark.parametrize("lacking, said", [
    ("GRANT USAGE ON SCHEMA _rowvioli TO {0}", "permission denied for schema _rowvioli: the worker's role lacks a "
     'right in _rowvioli, as docs/operation.md "The target" lists them: GRANT USAGE ON SCHEMA _rowvioli TO "{0}"'),
    ("GRANT SELECT, INSERT, UPDATE ON _rowvioli.runs TO {0}", "permission denied for table runs: the worker's role "
     'lacks a right in _rowvioli, as docs/operation.md "The target" lists them: GRANT SELECT, INSERT, UPDATE ON '
     '_rowvioli.runs TO "{0}"')])
def test_a_worker_without_a_right_in_rowvioli_is_given_the_grant_to_paste_with_its_role(erp, lacking, said):
    db = erp.target("select current_database()")[0][0]
    worker = f"worker_{db}"
    try:
        erp.target(f"create role {worker} login password 'w'")
        for statement in WORKER.format(worker, db).split(";\n"):
            if statement != lacking.format(worker):
                erp.target(statement)
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        r = erp.run("run", env=env)
        assert r.returncode == 1 and said.format(worker) in r.stderr, r.stderr
        erp.target(said.format(worker).rpartition(": ")[2])  # the way out, as pasted
        assert erp.run("run", env=env).returncode == 0
    finally:
        erp.target(f"drop owned by {worker} cascade; drop role {worker}")


def test_a_grant_passed_on_by_a_grantee_that_lost_its_grant_option_comes_back_from_the_runs_role(erp):
    """A column grant a grantee passed on under its table grant's option outlives that option (Postgres revokes the
    table's grants it passed on, not the column's); given again as that grantee it would be no grant, with a warning."""
    db = erp.target("select current_database()")[0][0]
    lender, borrower = f"lender_{db}", f"borrower_{db}"
    try:
        erp.target(f"create role {lender}; create role {borrower}")
        ok(erp)
        erp.target(f"grant usage on schema raw_erp to {lender}, {borrower}")
        erp.target(f"grant select on raw_erp.customers__history to {lender} with grant option")
        with psycopg.connect(erp.target_url, autocommit=True) as c:
            c.execute(f"set role {lender}")
            c.execute(f"grant select (city) on raw_erp.customers__history to {borrower}")
        erp.target(f"revoke grant option for select on raw_erp.customers__history from {lender} cascade")
        erp.source("alter table customers drop column name")  # the history view is built anew
        again(erp)
        assert erp.target("""select a.grantor::regrole::text, c.attname from pg_attribute c, aclexplode(c.attacl) a
                              where c.attrelid = 'raw_erp.customers__history'::regclass
                                and a.grantee = %s::regrole""", [borrower]) == [("postgres", "city")]
    finally:
        erp.target("drop view if exists raw_erp.customers__history")
        for role in (borrower, lender):
            erp.target(f"drop owned by {role} cascade; drop role {role}")


LOG_FALSE = '"public.customers" = { key = ["customer_no"], log = false }\n'


def test_a_log_switched_on_later_begins_with_the_whole_mirror(erp):
    apply(erp, definition(erp, LOG_FALSE))
    ok(erp)
    apply(erp, definition(erp))
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    code, answer = run(erp)
    assert answer["tables"]["raw_erp.customers"] == {"status": "ok", "inserted": 0, "updated": 1, "deleted": 0}
    assert at(erp, erp.target(LOADED_AT)[0][0]) == rows(erp.target, MIRROR)
    assert erp.target("select _op, count(*) from raw_erp.customers__log group by 1") == [("I", 3)]


def test_a_log_switched_on_later_takes_no_not_null_a_person_set_in_the_mirror(erp):
    apply(erp, definition(erp, LOG_FALSE))
    ok(erp)
    erp.target("alter table raw_erp.customers alter name set not null")
    apply(erp, definition(erp))
    again(erp)
    erp.source("alter table customers drop column name")  # the change log keeps it, and a U without it for each row
    again(erp)
    assert erp.target("select _op, count(*) from raw_erp.customers__log where name is null group by 1") == [("U", 3)]


def test_a_log_switched_off_fails_the_next_run_until_log_and_view_are_dropped(erp):
    ok(erp)
    apply(erp, definition(erp, LOG_FALSE))
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert "raw_erp.customers__log" in reason and "drop" in reason
    erp.target("drop table raw_erp.customers__log cascade")
    again(erp)


def test_a_mirror_dropped_without_its_log_fails_the_next_run_until_the_log_is_dropped(erp):
    ok(erp)
    erp.target("drop table raw_erp.customers")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert "raw_erp.customers__log" in reason and "drop" in reason
    assert erp.target("select to_regclass('raw_erp.customers')") == [(None,)]
    erp.target("drop table raw_erp.customers__log cascade")
    loaded_at = again(erp)
    assert erp.target("select distinct _valid_from from raw_erp.customers__history") == [(loaded_at,)]


@pytest.mark.parametrize("name", ["_loaded_at", "_valid_from", "_valid_to"])
def test_a_source_column_with_a_name_of_the_log_or_the_view_fails_the_run(erp, name):
    erp.source(f"alter table customers add column {name} text")
    reason = failed(erp)
    assert f"column {name} is a name of the change log or the history view" in reason
    assert "log = false frees it" in reason


def test_C2_a_key_taken_away_fails_naming_the_log_until_log_and_view_are_dropped(erp):
    ok(erp)
    apply(erp, definition(erp, '"public.customers" = {}\n'))
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert "no key" in reason and "raw_erp.customers__log" in reason and "DROP TABLE" in reason
    erp.target("drop table raw_erp.customers__log cascade")  # the mirror stays (ticket 17, E2)
    again(erp)


@pytest.mark.parametrize("name", ["_op", "_run", "_loaded_at"])
@pytest.mark.parametrize("how", ["renamed", "another family"])
def test_a_name_of_the_change_log_the_source_brings_is_never_answered_by_renaming_the_change_logs_column(erp, name, how):
    ok(erp)
    if how == "renamed":  # as a program that did not refuse it applied it
        erp.target(f"""update _rowvioli.tables set options = '{{"renamed": {{"{name}": "city"}}}}'""")
        erp.source(f"alter table customers rename column city to {name}")
    else:
        erp.source(f"alter table customers add column {name} {'integer' if name == '_op' else 'text'}")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert f"column {name} is a name of the change log or the history view" in reason, reason
    assert "RENAME" not in reason


KEEP = '"public.customers" = { key = ["customer_no"], log_keep = "365d" }\n'
LOG = "select _op, customer_no, city from raw_erp.customers__log"


def written(rv, *rows):
    """Rows of the change log written by the test: (days ago, _op, customer_no, name, city)."""
    for days, op, no, name, city in rows:
        rv.target("insert into raw_erp.customers__log (_run, _op, _loaded_at, customer_no, name, city) "
                  "values (0, %s, now() - make_interval(days => %s), %s, %s, %s)", [op, days, no, name, city])


def history_within(rv, days=(364, 200, 100, 50, 0)):
    """The table at moments within a log_keep of 365 days, as the history view gives it."""
    return [at(rv, moment) for (moment,) in (rv.target("select now() - make_interval(days => %s)", [d]) for d in days)]


def test_log_keep_removes_what_ended_before_it_and_the_history_within_it_stays_the_same(erp):  # spec test 9
    ok(erp)  # the first run's I rows are 800 days old; 1 moved and came back, 4 left long ago, 5 left 100 days ago
    erp.target("update raw_erp.customers__log set _loaded_at = now() - interval '800 days'")
    written(erp, (500, "U", 1, "Anna", "Köln"), (100, "U", 1, "Anna", "Bonn"), (800, "I", 4, "Dora", "Ulm"),
            (400, "D", 4, "Dora", "Ulm"), (800, "I", 5, "Eve", "Hof"), (100, "D", 5, "Eve", "Hof"))
    whole = rows(erp.target, LOG)
    within = history_within(erp)
    again(erp)  # without log_keep nothing goes
    assert rows(erp.target, LOG) == whole
    assert erp.target("select pruned_at from _rowvioli.tables") == [(None,)]
    apply(erp, definition(erp, KEEP))
    again(erp)
    # a version that is current or ended within log_keep stays however old its beginning; an old D goes
    assert rows(erp.target, LOG) == sorted([("I", 2, "Essen"), ("I", 3, None), ("U", 1, "Köln"), ("U", 1, "Bonn"),
                                            ("I", 5, "Hof"), ("D", 5, "Hof")], key=repr)
    assert history_within(erp) == within
    from test_columns_go_and_come import log_replays  # which imports this module
    log_replays(erp)
    [(pruned_at, loaded_at)] = erp.target("select pruned_at, loaded_at from _rowvioli.tables")
    assert pruned_at == loaded_at  # in the publishing transaction
    written(erp, (800, "I", 6, "Fred", "Kiel"), (700, "D", 6, "Fred", "Kiel"))
    again(erp)  # no second pruning within a day
    assert erp.target(LOG + " where customer_no = 6") == [("I", 6, "Kiel"), ("D", 6, "Kiel")]
    erp.target("update _rowvioli.tables set pruned_at = now() - interval '1 day 1 second'")
    again(erp)
    assert erp.target(LOG + " where customer_no = 6") == []


def test_a_pruning_that_outlasts_max_seconds_is_named_in_the_reason(erp):  # decision 57
    ok(erp)
    erp.target("update raw_erp.customers__log set _loaded_at = now() - interval '800 days'")
    written(erp, (500, "U", 1, "Anna", "Köln"))
    erp.target("""create function slowly() returns trigger language plpgsql as $$ begin perform pg_sleep(30);
                  return null; end $$""")
    erp.target("create trigger slowly before delete on raw_erp.customers__log execute function slowly()")
    apply(erp, definition(erp, KEEP.replace(" }", ", max_seconds = 2 }")))
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp)[0] == 1
    assert erp.target("select reason from _rowvioli.runs order by run desc limit 1")[0][0] == (
        "ended after max_seconds = 2 while pruning the change log raw_erp.customers__log under log_keep; raise "
        "max_seconds once, until a run has pruned it")
    assert erp.target("select pruned_at from _rowvioli.tables") == [(None,)]


def test_a_pruning_the_workers_role_has_no_right_for_fails_the_run_naming_the_log_and_the_right(erp):  # story 36
    ok(erp)  # mirror and change log are the superuser's
    db = erp.target("select current_database()")[0][0]
    worker = f"worker_{db}"
    try:
        erp.target(f"create role {worker} login password 'w'; grant usage on schema raw_erp to {worker}; grant select, "
                   f"insert, update, delete on raw_erp.customers to {worker}; grant select, insert on "
                   f"raw_erp.customers__log to {worker}")
        for statement in WORKER.format(worker, db).split(";\n"):
            erp.target(statement)
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@", f"{worker}:w@")}
        erp.target("update raw_erp.customers__log set _loaded_at = now() - interval '800 days'")
        written(erp, (500, "U", 1, "Anna", "Köln"))
        apply(erp, definition(erp, KEEP))
        erp.source("update customers set city = 'Kiel' where customer_no = 2")
        erp.target("update _rowvioli.tables set requested_at = now()")
        loaded_at, log = erp.target(LOADED_AT), rows(erp.target, LOG)
        assert erp.run("run", env=env).returncode == 1
        assert erp.target("select reason from _rowvioli.runs order by run desc limit 1")[0][0] == (
            "the change log raw_erp.customers__log is to be pruned under log_keep, which needs the right to DELETE from "
            "it, and the worker's role lacks it: GRANT DELETE ON \"raw_erp\".\"customers__log\" TO <the worker's "
            "role>, or take log_keep away; nothing was published")
        # nothing published: neither the mirror, nor the change log, nor loaded_at
        assert erp.target(LOADED_AT) == loaded_at and rows(erp.target, LOG) == log
        assert erp.target("select city from raw_erp.customers where customer_no = 2") == [("Essen",)]
        erp.target(f"grant delete on raw_erp.customers__log to {worker}")
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert erp.run("run", env=env).returncode == 0
        assert erp.target(LOG + " where customer_no = 1") == [("U", 1, "Köln")]
    finally:
        erp.target(f"drop owned by {worker} cascade; drop role {worker}")


def test_the_name_op_is_said_not_to_be_free_to_take(erp):
    erp.source("alter table customers add column _op text")
    assert failed(erp) == ("column _op is a name of the change log or the history view, so a table with a key cannot "
                           "have it; _op cannot be freed: read the source through a view of it that names that column "
                           "otherwise")
