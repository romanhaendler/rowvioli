"""The pause after a failed run and requests by other systems, with real runs (spec tests 11, 12)."""
import time
from datetime import timedelta

import psycopg
import pytest

from conftest import until
from test_crashes import slow, waiting_on  # noqa: F401 (slow is a fixture)
from test_run import apply, definition, erp, ok, run  # noqa: F401 (erp is a fixture)



def facts(rv, table):
    return rv.target("select status, attempts, due_at - attempted_at from _rowvioli.status where source_table = %s",
                     [table])[0]


def runs(rv):
    return rv.target("select count(*) from _rowvioli.runs")[0][0]


def back(rv, minutes):
    rv.target("update _rowvioli.tables set attempted_at = attempted_at - %s", [timedelta(minutes=minutes)])


def test_a_table_that_never_loaded_goes_first_and_then_the_most_overdue(erp):  # H4: new tables starved
    tables = '"public.customers" = { key = ["customer_no"] }\n"public.notes" = {}\n'
    one = 'max_age = "1h"\nparallel = 1'  # one run at a time, so the run numbers give the order of the claims
    apply(erp, definition(erp, tables).replace('max_age = "1h"', one))
    ok(erp)
    for table, hours in (("public.customers", 10), ("public.notes", 2)):
        erp.target("update _rowvioli.tables set loaded_at = now() - %s * interval '1 hour', attempted_at = "
                   "now() - %s * interval '1 hour', read_at = now() - %s * interval '1 hour' where source_table = %s",
                   [hours, hours, hours, table])
    erp.source("create table fresh (id int primary key); create table later (id int primary key)")
    apply(erp, definition(erp, tables + '"public.fresh" = {}\n"public.later" = {}\n').replace('max_age = "1h"', one))
    ok(erp)
    claims = [t for (t,) in erp.target('select t.source_table from _rowvioli.runs r join _rowvioli.tables t '
                                       'on t.id = r."table" order by run')][2:]
    assert sorted(claims[:2]) == ["public.fresh", "public.later"] and claims[2:] == ["public.customers", "public.notes"]


def test_a_table_that_failed_without_ever_loading_waits_its_turn_behind_the_overdue_ones(erp):
    # else tables that always fail, due again after each pause, would take every slot before a table that loads
    tables = '"public.customers" = { key = ["customer_no"] }\n"public.gone" = { key = ["id"] }\n'
    apply(erp, definition(erp, tables).replace('max_age = "1h"', 'max_age = "1h"\nparallel = 1'))
    run(erp)
    assert facts(erp, "public.gone")[:2] == ("failed", 1)
    erp.target("update _rowvioli.tables set loaded_at = now() - interval '10 hours', attempted_at = now() - interval "
               "'10 hours', read_at = now() - interval '10 hours' where source_table = 'public.customers'")
    back(erp, 2)  # past its pause of a minute
    run(erp)
    claims = [t for (t,) in erp.target('select t.source_table from _rowvioli.runs r join _rowvioli.tables t '
                                       'on t.id = r."table" order by run')][2:]
    assert claims == ["public.customers", "public.gone"]


def test_a_failed_run_pauses_one_minute_doubling_never_beyond_max_age_then_loads(erp):
    apply(erp, definition(erp, '"public.gone" = { key = ["id"] }\n"public.lost" = { key = ["id"], max_age = "3m" }\n'))
    m = timedelta(minutes=1)
    assert run(erp)[0] == 1
    assert facts(erp, "public.gone") == ("failed", 1, m) and facts(erp, "public.lost") == ("failed", 1, m)
    assert run(erp)[1]["tables"] == {} and runs(erp) == 2  # not due during the pause
    back(erp, 2)
    assert run(erp)[0] == 1
    assert facts(erp, "public.gone") == ("failed", 2, 2 * m) and facts(erp, "public.lost") == ("failed", 2, 2 * m)
    back(erp, 3)
    assert run(erp)[0] == 1
    assert facts(erp, "public.gone") == ("failed", 3, 4 * m)
    assert facts(erp, "public.lost") == ("failed", 3, 3 * m)  # capped at its max_age
    assert run(erp)[1]["tables"] == {} and runs(erp) == 6
    erp.source("create table gone (id int primary key)")
    erp.source("insert into gone values (1)")
    back(erp, 4)
    assert run(erp)[1]["tables"]["raw_erp.gone"]["status"] == "ok"
    assert facts(erp, "public.gone")[:2] == ("ok", 0)


def request(rv):
    rv.target("update _rowvioli.tables set requested_at = now()")


def test_one_or_several_requests_before_a_run_cause_one_run(erp):
    ok(erp)
    for n in (1, 3):
        before = runs(erp)
        for _ in range(n):
            request(erp)
        ok(erp)
        assert runs(erp) == before + 1
    assert run(erp)[1]["tables"] == {}


def test_a_request_during_a_run_causes_one_more_run_by_the_next_run(erp):  # a run tries each table once
    ok(erp)
    request(erp)
    with psycopg.connect(erp.target_url) as holder:
        holder.execute("lock table raw_erp.customers in access exclusive mode")  # holds the run at the diff
        worker = erp.start("run")
        until(lambda: waiting_on(erp, "raw_erp.customers"))
        request(erp)
        holder.rollback()
    assert worker.wait(timeout=30) == 0
    assert runs(erp) == 1 + 1
    assert list(run(erp)[1]["tables"]) == ["raw_erp.customers"]
    assert run(erp)[1]["tables"] == {}


def test_a_request_followed_by_a_failure_leaves_the_table_in_its_pause(erp):
    ok(erp)
    request(erp)
    erp.source("drop table customers")
    assert run(erp)[0] == 1
    assert facts(erp, "public.customers") == ("failed", 1, timedelta(minutes=1))
    assert run(erp)[1]["tables"] == {}


def last_publish(rv):
    """When the read of the last publish began and the usual run time, and that run's start and length."""
    return rv.target("""select t.read_at, t.usual_run, r.started_at, r.finished_at - r.started_at
                          from _rowvioli.tables t join _rowvioli.runs r on r."table" = t.id
                         where r.status = 'ok' order by r.run desc limit 1""")[0]


def test_a_publish_keeps_when_its_read_began_and_the_usual_run_time_with_each_older_run_counting_half(slow):
    # 300 ms: usual_run ends at the publishing statement, the run's row some milliseconds later under load
    read_at, usual, started, took = last_publish(slow)  # the fixture's first run
    assert read_at == started and abs(usual - took) < timedelta(milliseconds=300)
    slow.source("update delay set seconds = 0.4")  # five rows: two seconds
    ok(slow)
    read_at, usual, started, second = last_publish(slow)
    assert read_at == started and second > timedelta(seconds=2)
    assert abs(usual - (took + second) / 2) < timedelta(milliseconds=300)
    slow.source("drop view slow")  # a failed run changes neither
    request(slow)
    assert run(slow)[0] == 1
    assert slow.target("select read_at, usual_run from _rowvioli.tables") == [(read_at, usual)]


def test_the_usual_run_time_counts_the_publish_with_its_wait_for_a_consumers_lock(erp):
    ok(erp)
    erp.target("update _rowvioli.tables set usual_run = null")  # this run's time alone
    erp.source("update customers set city = 'Köln' where customer_no = 1")  # a change for the change log
    request(erp)
    with psycopg.connect(erp.target_url) as holder:
        holder.execute("lock table raw_erp.customers__log in access exclusive mode")  # a consumer holds the publish
        worker = erp.start("run")
        until(lambda: waiting_on(erp, "raw_erp.customers__log", "RowExclusiveLock"))
        time.sleep(2)
        holder.rollback()
    assert worker.wait(timeout=30) == 0
    _, usual, _, took = last_publish(erp)
    assert took > timedelta(seconds=2) and abs(usual - took) < timedelta(milliseconds=300)
