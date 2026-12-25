"""Killed runs and readers (spec tests 9, 10, 22). Runs are held at a step from the SQL side, then killed with -9."""
import json
import os
import re
import signal
import subprocess
import threading
import time
from datetime import timedelta

import psycopg
import pytest

from conftest import one_run, until
from test_run import apply, definition, let_go, ok, rows


SOURCE = """
create table customers (customer_no int primary key, name text);
insert into customers select i, 'c' || i from generate_series(1, 5) i;
create table delay (seconds float, after int);
insert into delay values (0, 0);
create function slowly(i int) returns int volatile language sql as 'select pg_sleep((select seconds from delay where i > after)); select i';
create view slow as select slowly(customer_no) as customer_no, name from customers
"""
SLOW = '"public.slow" = { key = ["customer_no"] }\n'


@pytest.fixture
def slow(rv):
    """A loaded mirror raw_erp.slow of a source view that sleeps per row once `delay` is set, and changes in the
    source, so that a run that publishes would change the mirror."""
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    for statement in SOURCE.strip().split(";\n"):
        rv.source(statement)
    apply(rv, definition(rv, SLOW))
    ok(rv)
    rv.source("update customers set name = 'changed' where customer_no = 1")
    rv.source("delete from customers where customer_no = 2")
    rv.source("insert into customers values (6, 'new')")
    rv.target("update _rowvioli.tables set requested_at = now()")
    return rv


def status(rv):
    return rv.target("select status, reason from _rowvioli.status")[0]


def held_table_locks(rv):
    return rv.target("""select count(*) from pg_locks where locktype = 'advisory' and objsubid = 2 and classid <> 0
                          and database = (select oid from pg_database where datname = current_database())""")[0][0]


def waiting_on(rv, table, mode="AccessShareLock"):
    """The pid of a backend (the run's) that waits for a `mode` lock on `table`, or None."""
    pids = rv.target("""select pid from pg_locks where not granted and mode = %s and relation = to_regclass(%s)
                          and database = (select oid from pg_database where datname = current_database())""",
                     [mode, table])
    return pids[0][0] if pids else None


# what the worker records for a run process that SIGKILL ended after its claim (kill -9, or the system out of memory)
KILLED = ("the run process was ended by SIGKILL; the system ends a process so when memory runs out: give the worker "
          "more memory, or fewer slots")


def kill_and_check(rv, worker):
    """Kills the run while it is held; then: lock released, failed with the signal its worker saw, in its pause."""
    assert status(rv) == ("loading", None) and held_table_locks(rv) == 1
    assert len(rv.kill_runs(worker)) == 1
    until(lambda: status(rv) == ("failed", KILLED))  # the worker writes it as soon as it sees the end
    until(lambda: held_table_locks(rv) == 0)  # its server process notices within client_connection_check_interval
    assert rv.target("select due_at - attempted_at, attempts from _rowvioli.status") == [(timedelta(minutes=1), 1)]
    out, _ = worker.communicate(timeout=10)  # `run` ends: nothing is due or loading any more
    assert worker.returncode == 1
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": KILLED}}
    assert rv.target("select status, reason, finished_at is not null from _rowvioli.runs order by run desc limit 1") \
        == [("failed", KILLED, True)]


def test_a_run_process_killed_hard_is_closed_by_its_worker_and_the_next_run_loads(slow):
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        until(lambda: waiting_on(slow, "raw_erp.slow"))
        kill_and_check(slow, worker)
        holder.rollback()
    slow.target("update _rowvioli.tables set requested_at = now()")
    ok(slow)
    assert slow.target("""select status, reason, finished_at is not null from _rowvioli.runs
                           order by run desc offset 1 limit 1""") == [("failed", KILLED, True)]
    assert slow.target("select count(*) from _rowvioli.runs where status = 'running'") == [(0,)]


def mirror(rv):
    return rows(rv.target, "select * from raw_erp.slow"), rows(rv.target, "select * from raw_erp.slow__log")


def hold_filling(rv):
    """Starts `run` and returns it once it is held while filling a staging table that already has rows."""
    # ~25 MB before the sleep, so that the driver hands over its first batches (they are ~16 MB each)
    rv.source("insert into customers select i, repeat('x', 10000) from generate_series(1000, 3500) i")
    rv.source("update delay set seconds = 1, after = 3400")
    worker = rv.start("run")
    until(lambda: rv.target("""select count(*) from pg_class where relpersistence = 't' and relkind = 'r'
                                 and pg_relation_size(oid) > 0""")[0][0], timeout=30)
    return worker


def test_a_run_killed_while_filling_leaves_the_mirror_and_releases_its_lock(slow):
    before = mirror(slow)
    kill_and_check(slow, hold_filling(slow))
    assert mirror(slow) == before


def test_while_filling_the_status_shows_the_rows_written_so_far_and_those_of_the_last_run(slow):
    assert slow.target("select rows_written, rows_last_run from _rowvioli.status") == [(None, None)]
    hold_filling(slow)
    written, last = slow.target("select rows_written, rows_last_run from _rowvioli.status")[0]
    assert written > 0 and last == 5


@pytest.mark.parametrize("mode, waits_for", [
    ("access exclusive", "AccessShareLock"),  # blocks reads: held at the diff
    ("exclusive", "RowExclusiveLock"),  # blocks only writes: held at publishing, change log rows already inserted
])
def test_a_run_killed_at_the_diff_or_while_publishing_leaves_the_mirror_and_releases_its_lock(slow, mode, waits_for):
    before = mirror(slow)
    with psycopg.connect(slow.target_url) as holder:
        holder.execute(f"lock table raw_erp.slow in {mode} mode")
        worker = slow.start("run")
        until(lambda: waiting_on(slow, "raw_erp.slow", waits_for))
        kill_and_check(slow, worker)  # while the mirror is still locked
        holder.rollback()
    assert mirror(slow) == before


def test_a_worker_killed_hard_takes_its_runs_with_it(slow):
    """Decision 33: after kill -9 of `work`, its run process ends too, so the run counts as `worker lost`."""
    before = mirror(slow)
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("work")
        until(lambda: waiting_on(slow, "raw_erp.slow"))
        run = one_run(worker)
        worker.kill()
        worker.wait()
        until(lambda: not alive(run))
        until(lambda: status(slow) != ("loading", None))
        holder.rollback()
    assert status(slow) == ("failed", "worker lost")
    assert held_table_locks(slow) == 0
    assert mirror(slow) == before
    slow.target("update _rowvioli.tables set requested_at = now()")
    ok(slow)  # the next run's claim closes the row of the dead run, which no worker saw end
    assert slow.target("""select status, reason, finished_at is not null from _rowvioli.runs
                           order by run desc offset 1 limit 1""") == [("failed", "worker lost", True)]


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_a_run_whose_server_process_is_killed_fails_and_run_says_so(slow):
    """docs/target.md "Failures": the target drops the connection, the run ends without publishing."""
    before = mirror(slow)
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        slow.target("select pg_terminate_backend(%s)", [until(lambda: waiting_on(slow, "raw_erp.slow"))])
        out, err = worker.communicate(timeout=20)
        holder.rollback()
    assert worker.returncode == 1
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": "connection to the target lost"}}
    assert "Traceback" not in err
    assert held_table_locks(slow) == 0
    # the run cannot write its reason without a connection, its worker writes it (ticket 15)
    assert status(slow) == ("failed", "connection to the target lost")
    assert slow.target("select status, reason from _rowvioli.runs order by run desc limit 1") == [
        ("failed", "connection to the target lost")]
    assert mirror(slow) == before


def test_run_whose_own_connection_the_target_drops_says_so_in_one_line(slow):
    """Ticket 11: no query that was sent; ticket 12 of schema changes: the last line is ours, not Postgres's bare
    `FATAL:  terminating connection due to administrator command` (H4, a target restarted during a run)."""
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        run = until(lambda: waiting_on(slow, "raw_erp.slow"))
        slow.target("""select pg_terminate_backend(pid) from pg_stat_activity
                        where datname = current_database() and pid not in (pg_backend_pid(), %s, %s)""",
                    [run, holder.info.backend_pid])
        out, err = worker.communicate(timeout=20)
        holder.rollback()
    # its answer still says what it knows: the table in flight failed with the cause
    lost = {"status": "failed", "reason": "connection to the target lost"}
    assert worker.returncode == 1 and json.loads(out)["tables"] == {"raw_erp.slow": lost}, out
    assert "SELECT" not in err and "FATAL" not in err and "✘ connection to the target lost" in err.splitlines()[-1], err


def test_a_reader_never_sees_an_empty_or_half_loaded_mirror(slow):
    """With and without a key: every count a reader sees is the old or the new state, never anything between."""
    apply(slow, definition(slow, '"public.customers" = { key = ["customer_no"] }\n"public.notes" = {}\n'))
    slow.source("create table notes (n int, x text)")
    states = {  # each deletes, updates and inserts relative to the other, deleting less than max_delete_share
        "A": ("select i, 'a' || i from generate_series(1, 1000) i", 1000),
        "B": ("select i, 'b' || i from generate_series(301, 1600) i", 1300),
    }

    def load(state):
        query, _ = states[state]
        for table in ("customers", "notes"):
            slow.source(f"truncate {table}")
            slow.source(f"insert into {table} {query}")
        ok(slow, "erp")

    load("A")
    seen, stop = set(), threading.Event()

    def read():
        with psycopg.connect(slow.target_url, autocommit=True) as c:
            while not stop.is_set():
                seen.add(c.execute("select (select count(*) from raw_erp.customers),"
                                   " (select count(*) from raw_erp.notes)").fetchone())

    reader = threading.Thread(target=read)
    reader.start()
    try:
        for state in "BABABA":
            load(state)
    finally:
        stop.set()
        reader.join()
    counts = {n for _, n in states.values()}
    assert {c for c, _ in seen} == counts and {n for _, n in seen} == counts


def reading(rv):
    """How many reads of the slow view compute in the source, asleep in it: the question for its columns names it too,
    and a cancel that comes between that and the read finds nothing to cancel (docs/open-points.md)."""
    return rv.source("""select count(*) from pg_stat_activity where datname = current_database()
                          and pid <> pg_backend_pid() and wait_event = 'PgSleep' and query ilike '%slow%'""")[0][0]


@pytest.fixture
def sleeping(slow):
    """The slow view sleeps a minute before its first row, and the table's max_seconds is 2."""
    apply(slow, definition(slow, SLOW.replace("] }", '], max_seconds = 2 }')))
    slow.source("update delay set seconds = 60, after = 0")
    return slow


def test_a_run_ended_after_max_seconds_ends_its_read_in_the_source(sleeping):  # spec test 3, story 8
    worker = sleeping.start("run")
    until(lambda: reading(sleeping))
    out, _ = worker.communicate(timeout=20)
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": "ended after max_seconds = 2"}}
    until(lambda: not reading(sleeping), timeout=3)
    let_go(sleeping)
    assert status(sleeping) == ("failed", "ended after max_seconds = 2")
    assert sleeping.target("select status, reason from _rowvioli.runs order by run desc limit 1") == [
        ("failed", "ended after max_seconds = 2")]


def test_a_run_whose_worker_is_killed_ends_its_read_in_the_source(sleeping):  # spec test 3, story 9
    worker = sleeping.start("work")
    until(lambda: reading(sleeping))
    worker.kill()
    worker.wait()
    until(lambda: not reading(sleeping), timeout=3)
    until(lambda: status(sleeping)[0] != "loading")  # the run writes its reason first, then lets go of the table
    assert status(sleeping) == ("failed", "worker lost")


def test_a_run_whose_target_connection_is_lost_ends_its_read_in_the_source(sleeping):  # spec test 3, story 9
    worker = sleeping.start("run")
    until(lambda: reading(sleeping))
    sleeping.target("""select pg_terminate_backend(pid) from pg_locks where locktype = 'advisory' and objsubid = 2
                         and classid <> 0 and database = (select oid from pg_database where datname = current_database())""")
    out, _ = worker.communicate(timeout=20)
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": "connection to the target lost"}}
    until(lambda: not reading(sleeping), timeout=3)
    assert status(sleeping) == ("failed", "connection to the target lost")


LATER = """update _rowvioli.runs set status = 'failed', finished_at = now(), reason = 'worker lost' where status = 'running';
           insert into _rowvioli.runs ("table", worker, finished_at, status) select id, 'w', now(), 'ok' from _rowvioli.tables;
           update _rowvioli.tables set loaded_at = now(), attempts = 0"""  # what a later claim and its publish write


def test_a_lost_run_that_a_later_claim_closed_is_ended_and_leaves_the_table_to_that_claim(slow):
    """Its connection to the target is lost while it reads the source, and a later claim has closed its row as
    `worker lost` and published before the worker looks: the worker still ends it, and its reason stays off the table."""
    slow.source("update delay set seconds = 60, after = 0")
    worker = slow.start("run")
    until(lambda: reading(slow))
    slow.target(LATER)
    slow.target("""select pg_terminate_backend(pid) from pg_locks where locktype = 'advisory' and objsubid = 2
                     and classid <> 0 and database = (select oid from pg_database where datname = current_database())""")
    out, _ = worker.communicate(timeout=20)
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": "connection to the target lost"}}
    until(lambda: not reading(slow), timeout=3)
    assert status(slow) == ("ok", None)


def test_a_run_that_does_not_end_when_asked_is_killed_after_the_grace(slow):  # story 10
    """Inside the target's ingest, with batches staged and the source stalled, the request is not seen (ticket 01)."""
    apply(slow, definition(slow, SLOW.replace("] }", '], max_seconds = 10 }')))
    start = time.monotonic()
    worker = hold_filling(slow)
    out, _ = worker.communicate(timeout=30)
    assert time.monotonic() - start >= 15  # max_seconds and the 5 s of grace
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "failed", "reason": "ended after max_seconds = 10"}}
    let_go(slow)
    assert status(slow) == ("failed", "ended after max_seconds = 10")


PUBLISHED = """update _rowvioli.runs set status = 'ok', finished_at = now(), inserted = 1, updated = 2, deleted = 3;
               update _rowvioli.tables set loaded_at = now(), attempts = 0"""  # what the publish writes


def test_a_run_whose_row_says_ok_while_the_worker_lost_it_is_ok(slow):  # spec test 4, stories 12 and 13
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        until(lambda: waiting_on(slow, "raw_erp.slow"))
        slow.target(PUBLISHED)  # its publish committed, but the worker never heard it
        slow.kill_runs(worker)
        out, err = worker.communicate(timeout=20)
        holder.rollback()
    assert worker.returncode == 0, err
    assert json.loads(out)["tables"] == {"raw_erp.slow": {"status": "ok", "inserted": 1, "updated": 2, "deleted": 3}}
    assert re.search(r"✔ raw_erp\.slow +ok ", err) and "failed" not in err, err


def test_a_run_killed_while_its_publish_commits_is_ok(slow):  # stories 12 and 13
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        until(lambda: waiting_on(slow, "raw_erp.slow"))
        holder.execute(PUBLISHED)  # its publishing transaction, at COMMIT when the run is killed
        slow.kill_runs(worker)
        until(lambda: worker.poll() is not None or slow.target(
            """select count(*) from pg_stat_activity where datname = current_database() and wait_event_type = 'Lock'
                 and query ilike '%from _rowvioli.runs%'""")[0][0])
        holder.commit()
        out, err = worker.communicate(timeout=20)
    assert worker.returncode == 0, err
    assert json.loads(out)["tables"]["raw_erp.slow"]["status"] == "ok"
    assert "failed" not in err, err


def test_a_run_that_publishes_as_it_is_ended_keeps_its_ok(slow):  # story 14
    """The publish commits only after the worker has ended the run: `ended after max_seconds` waits for it, and gives way."""
    apply(slow, definition(slow, SLOW.replace("] }", '], max_seconds = 2 }')))
    with psycopg.connect(slow.target_url) as holder:  # holds the run at the diff, then publishes for it
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        run = until(lambda: waiting_on(slow, "raw_erp.slow"))
        holder.execute(PUBLISHED)
        # asked after 2 s, killed after the grace, its server process gone (its own failure, which waits for the
        # publish too, is an artefact of the test); then the worker's reason waits for the publish
        until(lambda: not slow.target("select count(*) from pg_stat_activity where pid = %s", [run])[0][0], timeout=20)
        until(lambda: slow.target("""select count(*) from pg_stat_activity where datname = current_database()
                                       and wait_event_type = 'Lock' and query ilike '%status <> ''ok''%'""")[0][0])
        holder.commit()
        out, err = worker.communicate(timeout=20)
    assert worker.returncode == 0, err
    assert json.loads(out)["tables"]["raw_erp.slow"]["status"] == "ok"
    assert slow.target("select status, reason from _rowvioli.runs order by run desc limit 1") == [("ok", None)]
    assert status(slow) == ("ok", None)
    assert "failed" not in err, err


def test_a_run_killed_after_its_claim_gives_a_line_naming_the_signal(slow):
    with psycopg.connect(slow.target_url) as holder:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        until(lambda: waiting_on(slow, "raw_erp.slow"))
        slow.kill_runs(worker)
        _, err = worker.communicate(timeout=20)
        holder.rollback()
    assert re.search(r"▶ raw_erp\.slow +started", err)
    # the last line
    assert re.search(rf"✘ raw_erp\.slow +failed +\d+\.\ds  {re.escape(KILLED)}(\033\[0m)?\n$", err), err


def test_a_run_killed_hard_before_the_worker_reads_its_end_is_closed_by_the_worker_with_the_signal(slow):
    """Its lock went with its connection, so the target counts it lost before the worker reads its end: the worker
    is held in a question on _rowvioli.meta while the run dies, and records what it saw after."""
    with psycopg.connect(slow.target_url) as holder, psycopg.connect(slow.target_url) as meta:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("run")
        run = until(lambda: waiting_on(slow, "raw_erp.slow"))
        meta.execute("lock table _rowvioli.meta in access exclusive mode")
        until(lambda: waiting_on(slow, "_rowvioli.meta"))
        slow.kill_runs(worker)
        until(lambda: not slow.target("select count(*) from pg_stat_activity where pid = %s", [run])[0][0])
        meta.commit()
        _, err = worker.communicate(timeout=20)
        holder.rollback()
    assert re.search(rf"✘ raw_erp\.slow +failed +\d+\.\ds  {re.escape(KILLED)}(\033\[0m)?\n$", err), err
    assert status(slow) == ("failed", KILLED)
    assert slow.target("select status, reason from _rowvioli.runs order by run desc limit 1") == [("failed", KILLED)]


def test_a_stopping_work_that_lost_its_target_connects_again_to_say_a_run_that_ended(slow):
    """The worker's connection is lost, then its run dies while it connects anew: it connects once more, says the run."""
    with psycopg.connect(slow.target_url) as holder, psycopg.connect(slow.target_url) as meta:
        holder.execute("lock table raw_erp.slow in access exclusive mode")
        worker = slow.start("work")
        run = until(lambda: waiting_on(slow, "raw_erp.slow"))
        worker.send_signal(signal.SIGTERM)
        meta.execute("lock table _rowvioli.meta in access exclusive mode")
        asking = until(lambda: waiting_on(slow, "_rowvioli.meta"))
        slow.target("select pg_terminate_backend(%s)", [asking])
        connecting = until(lambda: waiting_on(slow, "_rowvioli.meta") not in (None, asking)
                           and waiting_on(slow, "_rowvioli.meta"))
        slow.kill_runs(worker)
        until(lambda: not slow.target("select count(*) from pg_stat_activity where pid = %s", [run])[0][0])
        slow.target("select pg_terminate_backend(%s)", [connecting])
        meta.commit()
        _, err = worker.communicate(timeout=20)
        holder.rollback()
    assert worker.returncode == 0, err
    assert re.search(rf"✘ raw_erp\.slow +failed +\d+\.\ds  {re.escape(KILLED)}", err), err


def test_a_connectors_exception_whose_text_cannot_be_read_fails_the_run_with_a_reason_not_as_worker_lost(rv):
    from test_secrets import lab  # appended beside the tests of others, so the import is the test's own
    assert rv.run("init").returncode == 0 and rv.run("key", "new").returncode == 0
    lab(rv, 'fail = "unreadable"')
    r = rv.run("run", "lab")
    reason = "the driver gave a message rowvioli cannot read while reading the source (Unreadable)"
    assert r.returncode == 1 and json.loads(r.stdout)["tables"]["raw_lab.numbers"]["reason"] == reason, r.stderr
    assert rv.target("select status, reason from _rowvioli.runs") == [("failed", reason)]
    assert rv.target("select reason from _rowvioli.status") == [(reason,)]
