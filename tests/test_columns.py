"""The columns of every mirror, kept like rows: `_rowvioli.columns`, its log and its history (spec tests, stage 1)."""
import concurrent.futures
import importlib.metadata
import json
import time

import psycopg
import pytest

from conftest import until
from test_checks import failed
from test_history import again
from test_run import apply, definition, erp, ok  # noqa: F401 (erp is a fixture)

COLUMNS = ('select "column", type, "key", mirror, "by" from _rowvioli.columns__history '
           "where target_table = %s and _valid_to is null order by 1")
LAST = ('select _op, "column", mirror, "by", note from _rowvioli.columns__log where _run = '
        '(select max(run) from _rowvioli.runs) order by "column"')
FIELDS = 'target_schema, target_table, "column", type, source_type, "key", mirror, was, "by", note, id'


def replays(rv):
    """The invariant: the columns log, replayed, gives the columns table."""
    replay = rv.target(f"""select {FIELDS} from (select distinct on (target_schema, target_table, "column") *
                             from _rowvioli.columns__log
                            order by target_schema, target_table, "column", _loaded_at desc) l where _op <> 'D'
                           order by 1, 2, 3""")
    assert replay == rv.target(f"select {FIELDS} from _rowvioli.columns order by 1, 2, 3")


def test_the_first_run_enters_every_column_of_a_table_with_or_without_a_key_as_found(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"] }\n"public.notes" = {}\n'))
    ok(erp)
    assert erp.target(COLUMNS, ["customers"]) == [("city", "text", None, True, "found"),
                                                  ("customer_no", "integer", 1, True, "found"),
                                                  ("name", "text", None, True, "found")]
    assert erp.target(COLUMNS, ["notes"]) == [("n", "integer", None, True, "found"),
                                              ("txt", "text", None, True, "found")]
    assert erp.target("select distinct id = (select id from _rowvioli.tables where target_table = 'notes') "
                      "from _rowvioli.columns where target_table = 'notes'") == [(True,)]
    replays(erp)


def test_a_new_source_column_gets_an_I_with_the_moment_of_the_rows_loaded_with_it(erp):
    ok(erp)
    erp.source("alter table customers add column phone text")
    erp.source("update customers set phone = '0228' where customer_no = 1")
    again(erp)
    assert erp.target(LAST) == [("I", "phone", True, "source", None)]
    assert erp.target("select source_type, type from _rowvioli.columns where \"column\" = 'phone'") == [("text", "text")]
    assert erp.target("select distinct _loaded_at from _rowvioli.columns__log where _run = (select max(run) "
                      "from _rowvioli.runs)") == erp.target("select distinct _loaded_at from raw_erp.customers__log "
                                                            "where _run = (select max(run) from _rowvioli.runs)")
    again(erp)  # nothing changed: nothing recorded
    assert erp.target(LAST) == []
    replays(erp)


def test_the_columns_history_gives_the_columns_a_table_had_at_a_moment(erp):
    ok(erp)
    first = erp.target("select loaded_at from _rowvioli.tables")[0][0]
    erp.source("alter table customers add column phone text")
    second = again(erp)
    at = ('select "column" from _rowvioli.columns__history where target_table = \'customers\' and mirror '
          "and _valid_from <= %s and (_valid_to > %s or _valid_to is null) order by 1")
    assert erp.target(at, [first, first]) == [("city",), ("customer_no",), ("name",)]
    assert erp.target(at, [second, second]) == [("city",), ("customer_no",), ("name",), ("phone",)]


def test_a_column_dropped_from_the_mirror_by_hand_and_added_again_by_the_run_is_recorded_as_hand(erp):
    ok(erp)
    erp.target("alter table raw_erp.customers drop column city")
    again(erp)
    assert erp.target(LAST) == [("U", "city", True, "hand", None)]
    replays(erp)


def test_a_column_dropped_from_the_change_log_by_hand_is_not_known_to_be_from_the_source_and_stops(erp):  # story 8
    ok(erp)
    erp.target("alter table raw_erp.customers__log drop column city cascade")  # the history view goes with it
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp).startswith("column city of the mirror is not in the change log, so it is not known to be from "
                                  "the source; the source brings a column city")
    erp.target('alter table raw_erp.customers drop column "city"')  # the way out
    again(erp)
    assert erp.target(LAST) == [("U", "city", True, "hand", None)]
    replays(erp)


def test_a_type_widened_by_hand_in_the_mirror_is_followed_in_the_change_log_and_recorded_as_hand(erp):
    erp.source("create table prices (id int primary key, amount numeric(10,2))")
    erp.source("insert into prices values (1, 1.50)")
    apply(erp, definition(erp, '"public.prices" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("alter table raw_erp.prices alter column amount type numeric(12,2)")
    again(erp)
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'amount' "
                      "and attrelid in ('raw_erp.prices'::regclass, 'raw_erp.prices__log'::regclass)") == [
        ("numeric(12,2)",), ("numeric(12,2)",)]
    assert erp.target("select type, source_type, \"by\" from _rowvioli.columns where \"column\" = 'amount'") == [
        ("numeric(12,2)", "numeric(10,2)", "hand")]
    replays(erp)


def test_a_type_narrowed_by_hand_outside_the_numbers_is_widened_again_for_a_value_it_does_not_hold(erp):
    erp.source("create table events (id int primary key, at timestamptz)")
    erp.source("insert into events values (1, '2026-01-01 10:00:00+00')")
    apply(erp, definition(erp, '"public.events" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("alter table raw_erp.events alter column at type timestamptz(0)")
    erp.source("update events set at = '2026-01-01 10:00:00.5+00'")
    again(erp)  # the type that holds both is the one without the modifier, where a numeric was asked for before
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'at' "
                      "and attrelid = 'raw_erp.events'::regclass") == [("timestamp with time zone",)]
    assert erp.target("select at = '2026-01-01 10:00:00.5+00' from raw_erp.events") == [(True,)]


def test_a_type_widened_by_hand_stops_naming_a_consumers_view_on_the_history_view(erp):  # stories 40, 43
    erp.source("create table prices (id int primary key, amount numeric(10,2))")
    erp.source("insert into prices values (1, 1.50)")
    apply(erp, definition(erp, '"public.prices" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("create view public.amounts as select amount from raw_erp.prices__history")
    erp.target("alter table raw_erp.prices alter column amount type numeric(12,2)")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith("the columns of raw_erp.prices change, but view public.amounts depends on view "
                             "raw_erp.prices__history: change or drop that"), reason
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'amount' "
                      "and attrelid = 'raw_erp.prices__log'::regclass") == [("numeric(10,2)",)]
    erp.target("drop view public.amounts")  # the way out
    again(erp)
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'amount' "
                      "and attrelid = 'raw_erp.prices__log'::regclass") == [("numeric(12,2)",)]
    replays(erp)


def test_a_type_widened_by_hand_stops_at_a_consumers_view_on_the_change_log_with_its_cause(erp):  # story 40
    erp.source("create table prices (id int primary key, amount numeric(10,2))")
    erp.source("insert into prices values (1, 1.50)")
    apply(erp, definition(erp, '"public.prices" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("create view public.amounts as select amount from raw_erp.prices__log")
    erp.target("alter table raw_erp.prices alter column amount type numeric(12,2)")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith('"raw_erp"."prices__log" would be widened to follow the mirror, which a person widened, '
                             'column amount to numeric(12,2), but view public.amounts depends on column amount of '
                             'table '
                             'raw_erp.prices__log'), reason


def test_a_column_a_person_added_to_the_change_log_is_recorded_as_hand_and_not_in_the_mirror(erp):
    ok(erp)
    erp.target("alter table raw_erp.customers__log add column memo text")
    again(erp)
    assert erp.target(LAST) == [("I", "memo", False, "hand", None)]
    replays(erp)


def test_a_mirror_renamed_by_hand_appears_under_its_new_name_and_the_old_name_is_closed(erp):
    ok(erp)
    for old, new in [("customers", "clients"), ("customers__log", "clients__log")]:
        erp.target(f"alter table raw_erp.{old} rename to {new}")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], target_table = "clients" }\n'))
    again(erp)
    assert erp.target(COLUMNS, ["clients"]) == [("city", "text", None, True, "found"),
                                                ("customer_no", "integer", 1, True, "found"),
                                                ("name", "text", None, True, "found")]
    assert erp.target("select distinct _op, \"by\" from _rowvioli.columns__log where target_table = 'customers' "
                      "and _run = (select max(run) from _rowvioli.runs)") == [("D", "hand")]
    assert erp.target("select count(*) from _rowvioli.columns where target_table = 'customers'") == [(0,)]
    replays(erp)


def test_a_name_left_behind_by_one_table_and_taken_by_another_is_recorded_once_under_the_other(erp):
    erp.source("create table clients (customer_no int primary key, name text, city text)")
    erp.source("insert into clients select * from customers")
    ok(erp)  # customers into raw_erp.customers; then customers moves on and clients takes the table it left
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], target_table = "moved" }\n'
                               '"public.clients" = { key = ["customer_no"], target_table = "customers" }\n'))
    for _ in range(2):  # the second run of clients changes nothing, so it records nothing
        erp.target("update _rowvioli.tables set requested_at = now()")
        ok(erp, "erp", "public.clients")
    assert erp.target(LAST) == []
    assert erp.target("select distinct c.id = t.id from _rowvioli.columns c join _rowvioli.tables t "
                      "on t.source_table = 'public.clients' where c.target_table = 'customers'") == [(True,)]
    replays(erp)


@pytest.mark.parametrize("before, was", [("'0.0.1', '9'", "program 0.0.1 to {}, driver 9 to {}"),
                                         ("null, null", "program none to {}, driver none to {}")])
def test_another_program_or_driver_version_or_none_marks_what_the_source_changed_as_reader_with_both(erp, before, was):
    ok(erp)
    erp.target(f"update _rowvioli.runs set (program_version, driver_version) = ({before})")
    erp.source("alter table customers add column phone text")
    again(erp)
    version = erp.run("--version").stdout.split()[-1]
    driver = f"adbc-driver-postgresql {importlib.metadata.version('adbc-driver-postgresql')}"
    assert erp.target(LAST) == [("I", "phone", True, "reader", was.format(version, driver))]


def listen(rv):
    c = psycopg.connect(rv.target_url, autocommit=True)
    c.execute("listen rowvioli_schema")
    return c


def heard(c):
    return [json.loads(n.payload) for n in c.notifies(timeout=1, stop_after=1)]


def test_a_run_stopped_by_a_consumers_view_never_waits_for_it_while_holding_the_mirror(erp):  # story 43
    ok(erp)
    erp.target("create view public.cities as select city from raw_erp.customers")
    # a consumer's event trigger holds the run before its drop of the column, with the mirror locked
    erp.target("create function public.slow() returns event_trigger language plpgsql as $$ begin "
               "perform pg_sleep(2); end $$; create event trigger slow on ddl_command_start when tag in ('ALTER TABLE') "
               "execute function public.slow()")
    erp.source("alter table customers drop column city")
    erp.target("update _rowvioli.tables set requested_at = now()")
    worker = erp.start("run")
    until(lambda: erp.target("select 1 from pg_stat_activity where wait_event = 'PgSleep' and query like '%DROP COLUMN%'"))
    time.sleep(1.3)  # the consumer comes late enough that its own check for a deadlock would find one, at 1 s

    def read():  # holds the view and waits for the mirror
        with psycopg.connect(erp.target_url, autocommit=True) as c:
            return c.execute("select count(*) from public.cities").fetchone()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        consumer = pool.submit(read)
        worker.communicate(timeout=20)
        assert consumer.result(timeout=20) == (3,)
    reason = erp.target("select reason from _rowvioli.runs order by run desc limit 1")[0][0]
    # the catalogue names what was in use, without a lock on it
    assert reason == (
        "column city is gone from the source and would leave the mirror raw_erp.customers, but view public.cities "
        "depends on column city of table raw_erp.customers, in use, so the run did not wait for it: change or drop "
        "that, and the next run goes on"), reason


def test_a_run_that_adds_a_column_never_waits_for_its_change_log_while_holding_the_mirror(erp):  # story 43
    ok(erp)
    erp.target("create function public.slow() returns event_trigger language plpgsql as $$ begin "
               "perform pg_sleep(2); end $$; create event trigger slow on ddl_command_start when tag in ('ALTER TABLE') "
               "execute function public.slow()")
    erp.source("alter table customers add column phone text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    worker = erp.start("run")
    until(lambda: erp.target("select 1 from pg_stat_activity where wait_event = 'PgSleep' and query like "
                             "'%customers__log%ADD COLUMN%'"))
    time.sleep(1.3)  # as above: late enough that the consumer's own check for a deadlock would find one

    def read():  # a consumer joining the history view with its mirror, history first
        with psycopg.connect(erp.target_url, autocommit=True) as c:
            return c.execute("select count(*) from raw_erp.customers__history h join raw_erp.customers m "
                             "using (customer_no)").fetchone()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        consumer = pool.submit(read)
        assert worker.wait(timeout=20) == 0
        assert consumer.result(timeout=20) == (3,)


def test_a_run_that_changes_columns_notifies_on_commit_and_one_that_fails_does_not(erp):
    ok(erp)
    listener = listen(erp)
    erp.source("alter table customers add column phone text")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    assert heard(listener) == [{"schema": "raw_erp", "table": "customers", "run": run}]
    erp.source("alter table customers add column fax text")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    # a consumer's check that Postgres runs at COMMIT, after the run has recorded fax and notified
    erp.target("create function no_koeln() returns trigger language plpgsql as "
               "$$ begin if new.city = 'Köln' then raise exception 'no Köln'; end if; return null; end $$")
    erp.target("create constraint trigger no_koeln after insert or update on raw_erp.customers deferrable initially deferred "
               "for each row execute function no_koeln()")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert erp.run("run").returncode == 1
    assert "function public.no_koeln() raised an error" in erp.target("select reason from _rowvioli.tables")[0][0]
    assert heard(listener) == []
    assert erp.target("select count(*) from _rowvioli.columns where \"column\" = 'fax'") == [(0,)]
    listener.close()


def test_the_first_fill_notifies_nobody(erp):
    listener = listen(erp)
    ok(erp)
    assert heard(listener) == []
    listener.close()


def test_one_right_on_the_history_view_is_all_an_auditor_needs(erp):
    ok(erp)
    first = erp.target("select loaded_at from _rowvioli.tables")[0][0]
    erp.source("alter table customers drop column city")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    auditor = f"auditor_{erp.target_url.rsplit('/', 1)[1]}"  # roles belong to the cluster: its own name
    erp.target(f"create role {auditor} login password 'a'")
    try:
        erp.target(f"grant usage on schema _rowvioli to {auditor}")
        erp.target(f"grant select on _rowvioli.columns__history to {auditor}")
        url = erp.target_url.replace("postgres:harness-pw-7@", f"{auditor}:a@")
        with psycopg.connect(url) as c:
            assert c.execute("select count(*) from _rowvioli.columns__history").fetchone()[0] == 4
            # what changed, and why, and the listener's recipe of docs/target.md
            changed = c.execute("""
                SELECT _valid_from, _run, _op, "column", type, mirror, was, "by", note, _valid_to, _valid_to_run,
                       _valid_to_by, _valid_to_note
                  FROM _rowvioli.columns__history
                 WHERE target_schema = 'raw_erp' AND target_table = 'customers'
                   AND (_valid_from > %s OR _valid_to > %s)
                 ORDER BY _valid_from, "column" """, [first, first]).fetchall()
            assert [r[1:9] + r[10:] for r in changed] == [
                (run - 1, "I", "city", "text", True, None, "found", None, run, "source", None),
                (run, "U", "city", "text", False, None, "source", None, None, None, None)]
            assert sorted(c.execute("""
                SELECT target_table, "column", _run, _op, type, mirror, was, "by", note, _valid_to_run, _valid_to_by,
                       _valid_to_note
                  FROM _rowvioli.columns__history WHERE _run = %s OR _valid_to_run = %s""", [run, run]).fetchall(),
                          key=repr) == sorted([("customers", r[3], *r[1:3], *r[4:9], *r[10:]) for r in changed], key=repr)
    finally:
        erp.target(f"drop owned by {auditor}")
        erp.target(f"drop role {auditor}")


# the listener's recipe of docs/target.md: what a run began and what it ended
ENDED = """SELECT target_table, "column", _run, _op, "by", _valid_to_run, _valid_to_by, _valid_to_note
             FROM _rowvioli.columns__history WHERE _run = %s OR _valid_to_run = %s ORDER BY 1, 2, _valid_from"""


def test_the_history_view_says_the_run_that_ended_a_version_also_for_a_column_closed_by_hand(erp):  # story 37
    ok(erp)
    [(first,)] = erp.target("select max(run) from _rowvioli.runs")
    erp.source("alter table customers drop column city")  # and a person drops it, from mirror and change log
    erp.target("drop view raw_erp.customers__history; alter table raw_erp.customers drop column city;"
               "alter table raw_erp.customers__log drop column city")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    assert erp.target(ENDED, [run, run]) == [("customers", "city", first, "I", "found", run, "hand", None)]
    for old, new in [("customers", "clients"), ("customers__log", "clients__log")]:
        erp.target(f"alter table raw_erp.{old} rename to {new}")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], target_table = "clients" }\n'))
    again(erp)
    [(renamed,)] = erp.target("select max(run) from _rowvioli.runs")
    assert erp.target(ENDED, [renamed, renamed]) == [
        ("clients", "customer_no", renamed, "I", "found", None, None, None),
        ("clients", "name", renamed, "I", "found", None, None, None),
        ("customers", "customer_no", first, "I", "found", renamed, "hand", None),
        ("customers", "name", first, "I", "found", renamed, "hand", None)]
