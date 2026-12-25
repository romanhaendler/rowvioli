"""A run deletes old rows of _rowvioli.runs of its table (decision 63)."""
import time

import psycopg

from test_history import WORKER
from test_run import erp, ok, run  # noqa: F401 (erp is a fixture)


def add(rv, *runs):
    """Runs of the one table before those there, oldest first, as (days ago, status)."""
    rv.target("update _rowvioli.runs set run = run + 1000; alter table _rowvioli.runs alter run restart with 2000")
    for n, (days, status) in enumerate(runs, 1):
        rv.target("""insert into _rowvioli.runs (run, "table", worker, status, started_at, finished_at)
                     select %s, id, 'w', %s, now() - %s * interval '1 day', now() - %s * interval '1 day'
                       from _rowvioli.tables""", [n, status, days, days])


def left(rv):
    return [r for (r,) in rv.target("select run from _rowvioli.runs where run < 1000 order by run")]


def test_a_run_deletes_the_runs_older_than_90_days_but_what_the_freshness_view_reads(erp):
    ok(erp)
    add(erp, (200, "ok"), (150, "failed"), (120, "ok"), (100, "failed"), (89, "failed"), (20, "ok"))
    kept = erp.target("select since, kept, worst_age > '100 days' from _rowvioli.freshness")[0][2]
    ok(erp, "erp")
    assert left(erp) == [3, 5, 6]  # 3: the publish the 30 days start under
    assert erp.target("select worst_age > '100 days' from _rowvioli.freshness") == [(kept,)]


def test_a_long_backlog_goes_bit_by_bit_also_of_a_table_that_only_fails(erp):
    ok(erp)
    add(erp, (400, "ok"))
    erp.target("""insert into _rowvioli.runs (run, "table", worker, status, started_at, finished_at)
                  select 1 + g, id, 'w', 'failed', now() - interval '300 days', now() - interval '300 days'
                    from _rowvioli.tables, generate_series(1, 150) g""")
    erp.source("drop table customers")
    run(erp, "erp")
    assert len(left(erp)) == 52
    run(erp, "erp")
    assert left(erp) == [1]


def test_a_run_does_not_wait_for_somebody_who_deletes_old_runs_too(erp):
    ok(erp)
    add(erp, (200, "ok"), (150, "ok"), (140, "ok"))
    with psycopg.connect(erp.target_url) as person:
        person.execute("delete from _rowvioli.runs where run = 1")
        started = time.monotonic()
        ok(erp, "erp")
        assert time.monotonic() - started < 4  # the worker kills a run that has not ended 5 s after its answer
        person.rollback()
    assert left(erp) == [1, 3]


def test_a_worker_without_the_right_to_delete_runs_loads_as_before(erp):
    ok(erp)
    add(erp, (200, "ok"), (150, "ok"))
    name, db = "keeper", erp.target("select current_database()")[0][0]
    erp.target(f"drop role if exists {name}")
    erp.target(f"create role {name} login password 'w'")
    try:
        for grant in WORKER.format(name, db).split(";\n"):
            erp.target(grant)
        erp.target(f"alter schema raw_erp owner to {name}; alter table raw_erp.customers owner to {name}; "
                   f"alter table raw_erp.customers__log owner to {name}; "
                   f"alter view raw_erp.customers__history owner to {name}")
        erp.target("update _rowvioli.tables set requested_at = now()")
        mine = erp.target_url
        r = erp.run("run", env={"ROWVIOLI_TARGET_URL": mine.replace("postgres:harness-pw-7@", f"{name}:w@")})
        assert r.returncode == 0, r.stderr
        assert left(erp) == [1, 2]
        erp.target(f"grant delete on _rowvioli.runs to {name}; update _rowvioli.tables set requested_at = now()")
        r = erp.run("run", env={"ROWVIOLI_TARGET_URL": mine.replace("postgres:harness-pw-7@", f"{name}:w@")})
        assert r.returncode == 0 and left(erp) == [2], r.stderr
    finally:
        erp.target(f"reassign owned by {name} to postgres; drop owned by {name}; drop role {name}")
