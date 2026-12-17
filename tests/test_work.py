"""`rowvioli work`, the order of loading, both limits, `max_seconds`, SIGTERM and an unreachable target
(spec tests 9, 10, 11, 13, 14, 19)."""
import contextlib
import io
import json
import os
import pty
import queue
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

import psycopg
import pytest
from rowvioli import definition, work
from rowvioli.target import SCHEMA_VERSION
from conftest import HOST, IMAGE, ROWVIOLI, _query, _wait, one_run, until
from test_run import apply, let_go, ok, run

COLOUR = {"NO_COLOR": "", "TERM": "xterm", "JOURNAL_STREAM": ""}  # the defaults, whatever the shell has set


# a source view that takes `seconds` per row, to hold a run while it fills the staging table
SLOW = """create function slow(g int, seconds float) returns int language plpgsql
          as $$ begin perform pg_sleep(seconds); return g; end $$"""


def slow(rv, name, rows, seconds):
    rv.source(f"create view {name} as select slow(g, {seconds}) as id from generate_series(1, {rows}) g")


def source(rv, name, settings, tables):
    return f"""
[{name}]
type = "postgres"
max_age = "1h"
{settings}
[{name}.connection]
url = "{rv.source_url}"
[{name}.tables]
{tables}"""


@pytest.fixture
def ready(rv):
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    rv.source(SLOW)
    return rv


def test_a_run_that_exceeds_max_seconds_is_ended_and_the_status_shows_why(ready):
    slow(ready, "hanging", 30, 1)
    apply(ready, source(ready, "erp", "max_seconds = 2", '"public.hanging" = { key = ["id"] }'))
    start = time.monotonic()
    code, answer = run(ready)
    assert time.monotonic() - start < 15
    assert code == 1
    failed = answer["tables"]["raw_erp.hanging"]
    assert failed["status"] == "failed" and "max_seconds" in failed["reason"]
    assert ready.target("select status, attempts, reason = %s from _rowvioli.status",
                        [failed["reason"]]) == [("failed", 1, True)]
    assert ready.target("select status, reason = %s, finished_at is not null from _rowvioli.runs",
                        [failed["reason"]]) == [("failed", True, True)]
    assert ready.target("select to_regclass('raw_erp.hanging')") == [(None,)]


def test_a_run_ended_after_max_seconds_keeps_its_reason_when_a_claim_closed_its_row_first(ready):
    slow(ready, "hanging", 30, 1)
    apply(ready, source(ready, "erp", "max_seconds = 2", '"public.hanging" = { key = ["id"] }'))
    p = ready.start("run")
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)])
    # what another worker's claim does to a run whose lock it finds free, between the kill and the reason
    ready.target("update _rowvioli.runs set status = 'failed', finished_at = now(), reason = 'worker lost'")
    assert p.wait(timeout=15) == 1
    assert ready.target("select reason from _rowvioli.runs") == [("ended after max_seconds = 2",)]


def test_one_slot_loads_the_tables_in_the_order_of_how_far_they_miss_their_maximum_age(ready):
    for name in ("a", "b", "c"):
        ready.source(f"create table {name} (id int primary key)")
        ready.source(f"insert into {name} values (1)")
    apply(ready, source(ready, "erp", "parallel = 3", '"public.a" = { key = ["id"] }\n'
                        '"public.b" = { key = ["id"], max_age = "10m" }\n"public.c" = { key = ["id"] }'))
    ok(ready)
    # a misses 1h by 1h (1x), b misses 10m by 20m (2x), c misses 1h by 30m (0.5x)
    for name, loaded in (("a", "2 hours"), ("b", "30 minutes"), ("c", "90 minutes")):
        ready.target("update _rowvioli.tables set loaded_at = now() - %s::interval, read_at = now() - %s::interval"
                     " where source_table = %s", [loaded, loaded, f"public.{name}"])
    first = ready.target("select max(run) from _rowvioli.runs")[0][0]
    ok(ready, "--slots", "1")
    assert ready.target("select t.source_table from _rowvioli.runs r join _rowvioli.tables t on t.id = r.table "
                        "where r.run > %s order by r.run", [first]) == [("public.b",), ("public.a",), ("public.c",)]


def loads_in_order(ready, settings):
    """b, a, c loaded and then overdue by 2x, 1x and 0.5x of their max_age, d added after and never tried; returns the
    order in which `ok --slots 1` loads the four."""
    for name in "abcd":
        ready.source(f"create table {name} (id int primary key)")
        ready.source(f"insert into {name} values (1)")
    tables = '"public.{}" = {{ key = ["id"]{} }}'
    first = "\n".join(tables.format(n, ', max_age = "10m"' if n == "b" else "") for n in "abc")
    apply(ready, source(ready, "erp", settings, first))
    ok(ready)
    for name, loaded in (("a", "2 hours"), ("b", "30 minutes"), ("c", "90 minutes")):
        ready.target("update _rowvioli.tables set loaded_at = now() - %s::interval, read_at = now() - %s::interval"
                     " where source_table = %s", [loaded, loaded, f"public.{name}"])
    apply(ready, source(ready, "erp", settings, first + "\n" + tables.format("d", "")))
    before = ready.target("select max(run) from _rowvioli.runs")[0][0]
    ok(ready, "--slots", "1")
    return [t for (t,) in ready.target("select t.source_table from _rowvioli.runs r join _rowvioli.tables t on "
                                       "t.id = r.table where r.run > %s order by r.run", [before])]


def test_with_fewer_places_than_due_tables_the_never_tried_and_then_the_most_overdue_are_claimed(ready):
    ready.target("update _rowvioli.meta set max_running = 1")  # the places cut the claimable set before the claim picks
    assert loads_in_order(ready, "parallel = 4") == ["public.d", "public.b", "public.a", "public.c"]


def test_with_parallel_1_a_never_tried_table_is_chosen_before_an_overdue_one_of_its_source(ready):
    assert loads_in_order(ready, "parallel = 1") == ["public.d", "public.b", "public.a", "public.c"]


HELD = """select s.name, count(*) from pg_locks l join _rowvioli.sources s on s.id = l.classid::int
           where l.locktype = 'advisory' and l.objsubid = 2 and l.granted and l.classid <> 0
             and l.database = (select oid from pg_database where datname = current_database()) group by s.name"""


def test_several_workers_never_exceed_parallel_per_source_nor_max_running_in_total(ready):
    tables = "\n".join(f'"public.slow{i}" = {{ key = ["id"] }}' for i in range(10))
    for i in range(10):
        slow(ready, f"slow{i}", 4, 0.1)
    apply(ready, source(ready, "erp", "parallel = 2", tables) + source(ready, "crm", "parallel = 3", tables))
    ready.target("update _rowvioli.meta set max_running = 4")
    for _ in range(6):
        ready.start("work", "--slots", "4")
    highest, deadline = {"erp": 0, "crm": 0, "total": 0}, time.monotonic() + 60
    # probe pg_locks every 20 ms until every table was loaded once (experiment 5)
    while ready.target("select count(*) from _rowvioli.status where status <> 'ok'") != [(0,)]:
        assert time.monotonic() < deadline
        held = dict(ready.target(HELD))
        for name, n in [*held.items(), ("total", sum(held.values()))]:
            highest[name] = max(highest[name], n)
        time.sleep(0.02)
    # erp's parallel and max_running were reached, so the probe could have seen them broken
    assert highest["erp"] == 2 and highest["crm"] <= 3 and highest["total"] == 4


def test_run_ends_with_1_when_a_run_process_dies_before_claiming(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ready.target("alter table _rowvioli.runs add constraint broken check (false) not valid")  # the claim fails
    r = ready.run("run", timeout=20)
    assert r.returncode == 1
    assert ready.target("select status from _rowvioli.status") == [("new",)]


def test_a_tables_max_seconds_overrides_the_sources(ready):
    slow(ready, "patient", 3, 1)
    slow(ready, "hasty", 3, 1)
    apply(ready, source(ready, "erp", "max_seconds = 2\nparallel = 2",
                        '"public.patient" = { key = ["id"], max_seconds = 30 }\n"public.hasty" = { key = ["id"] }'))
    code, answer = run(ready)
    assert answer["tables"]["raw_erp.patient"]["status"] == "ok"
    assert "max_seconds" in answer["tables"]["raw_erp.hasty"]["reason"]


def test_work_on_sigterm_lets_the_run_publish_starts_nothing_new_and_exits_0(ready):
    slow(ready, "first", 3, 1)
    slow(ready, "second", 3, 1)
    apply(ready, source(ready, "erp", "", '"public.first" = { key = ["id"] }\n"public.second" = { key = ["id"] }'))
    worker = ready.start("work", "--slots", "1")
    until(lambda: ready.target("select count(*) from _rowvioli.status where status = 'loading'") == [(1,)])
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    let_go(ready)
    assert sorted(ready.target("select status from _rowvioli.status")) == [("new",), ("ok",)]
    assert ready.target("select count(*) from _rowvioli.runs") == [(1,)]


@pytest.mark.parametrize("command", ["work", "run"])
def test_ctrl_c_ends_the_worker_with_one_line_130_and_no_run_process_left(ready, command):
    slow(ready, "hanging", 60, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    worker = subprocess.Popen([ROWVIOLI, command], cwd=ready.dir, env=ready._env(None), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, start_new_session=True)
    ready.started.append(worker)
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)])
    run = one_run(worker)
    time.sleep(1)  # the run is inside its source read, where the driver's own SIGINT handler would cancel it
    os.killpg(worker.pid, signal.SIGINT)  # as a terminal does: to the whole foreground process group
    assert worker.wait(timeout=10) == 130
    err = worker.stderr.read()
    assert re.search(r"stopped by Ctrl\+C, 1 run ended$", err.strip()) and "Traceback" not in err, err
    assert not alive(run)
    assert worker.stdout.read() == ""  # `run` writes no answer
    until(lambda: ready.target("select status from _rowvioli.status") == [("failed",)], timeout=20)  # as after SIGKILL
    assert ready.target("select reason from _rowvioli.status") == [("worker lost",)]
    assert ready.target("select status, reason from _rowvioli.runs") == [("running", None)]  # nothing recorded


def test_sigterm_ends_run_with_one_line_143_and_no_run_process_left(ready):
    slow(ready, "hanging", 60, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    worker = ready.start("run")
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)])
    run = one_run(worker)
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=10) == 143
    err = worker.stderr.read()
    assert re.search(r"stopped by SIGTERM, 1 run ended$", err.strip()) and "Traceback" not in err, err
    assert not alive(run)
    until(lambda: ready.target("select reason from _rowvioli.status") == [("worker lost",)], timeout=20)


def test_with_the_limits_full_the_targets_connections_stay_at_the_running_tables_plus_one_per_worker(ready):
    tables = "\n".join(f'"public.slow{i}" = {{ key = ["id"] }}' for i in range(4))
    for i in range(4):
        slow(ready, f"slow{i}", 3600, 1)  # loading for longer than the test looks, however busy the machine
    apply(ready, source(ready, "erp", "parallel = 4", tables))
    ready.target("update _rowvioli.meta set max_running = 2")
    workers = [ready.start("work", "--slots", "4") for _ in range(3)]
    # the clients' connections: an autovacuum worker on the test's database is one of the server's own
    connections = """select count(*) from pg_stat_activity where datname = current_database()
                      and backend_type = 'client backend' and pid <> pg_backend_pid()"""

    def runs():  # the run processes of all three workers
        return sum(len(subprocess.run(["pgrep", "-P", str(w.pid)], capture_output=True, text=True).stdout.split())
                   for w in workers)
    # one connection for all the counting: ready.target opens one per query, and on a busy machine the backend of
    # the query before is still closing when the next one counts, which reads as a sixth connection
    with psycopg.connect(ready.target_url, autocommit=True) as counting:
        def count():
            return counting.execute(connections).fetchone()[0]
        # the start-up is over when two tables load, their two run processes alone are left (one started before the
        # first claims committed finds nothing and ends) and every worker has connected
        until(lambda: counting.execute("select count(*) from _rowvioli.status where status = 'loading'").fetchone()
              == (2,) and runs() == 2 and count() == 2 + 3, timeout=60)
        seen, end, other = set(), time.monotonic() + 8, set()  # four polling intervals
        while time.monotonic() < end:
            seen.add(count())
            if seen != {2 + 3} and not other:  # which, for the message
                other = set(counting.execute("select backend_type, application_name, state, left(query, 80) from "
                                             "pg_stat_activity where datname = current_database()").fetchall())
            time.sleep(0.02)
    assert seen == {2 + 3}, other


def test_a_worker_survives_an_unreachable_target_and_loads_again_once_it_accepts_connections(ready):
    ready.source("create table customers (id int primary key)")
    ready.source("insert into customers values (1)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    worker = ready.start("work")
    until(lambda: ready.target("select status from _rowvioli.status") == [("ok",)])
    db = ready.target("select current_database()")[0][0]
    other = ready.target_url.rsplit("/", 1)[0] + "/postgres"
    _query(other, f"alter database {db} allow_connections false")
    _query(other, "select pg_terminate_backend(pid) from pg_stat_activity where datname = %s", [db])
    time.sleep(5)  # more than two of the worker's polling intervals
    assert worker.poll() is None
    _query(other, f"alter database {db} allow_connections true")
    ready.target("update _rowvioli.tables set requested_at = now()")
    until(lambda: ready.target("select count(*) from _rowvioli.runs where status = 'ok'") == [(2,)])


def test_run_that_loses_its_target_answers_the_table_in_flight_as_failed_with_that_cause(ready):
    slow(ready, "hanging", 60, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    run = ready.start("run")
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)], timeout=30)
    db = ready.target("select current_database()")[0][0]
    other = ready.target_url.rsplit("/", 1)[0] + "/postgres"
    _query(other, f"alter database {db} allow_connections false")  # as a target that restarts
    try:
        _query(other, "select pg_terminate_backend(pid) from pg_stat_activity where datname = %s", [db])
        out, err = run.communicate(timeout=30)
    finally:
        _query(other, f"alter database {db} allow_connections true")
    lost = {"status": "failed", "reason": "connection to the target lost"}
    assert run.returncode == 1 and json.loads(out)["tables"] == {"raw_erp.hanging": lost}, out + err
    assert re.search(r"✘ raw_erp\.hanging +failed +\d+\.\ds  connection to the target lost", err), err


def test_a_run_whose_target_restarts_ends_within_seconds_and_the_table_loads_again(ready):
    """Ticket 11: the run's process waits on its source, not on its dead connection; its worker ends it."""
    name = f"rowvioli-test-{uuid.uuid4().hex[:8]}-restarted"  # the suite's target must not restart
    with socket.socket() as s:  # a fixed port, so that the address survives the restart
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    try:
        subprocess.run(["docker", "run", "-d", "--name", name, "--label", "rowvioli-test", "-e", "POSTGRES_PASSWORD=x",
                        "-p", f"127.0.0.1:{port}:5432", IMAGE], check=True, capture_output=True)
        url = f"postgresql://postgres:x@{HOST}:{port}/postgres"
        _wait(url)
        env = {"ROWVIOLI_TARGET_URL": url}
        assert ready.run("init", env=env).returncode == 0
        ready.source("create table pace (seconds float); insert into pace values (1)")
        ready.source("create view hanging as select slow(g, (select seconds from pace)) as id from generate_series(1, 60) g")
        ready.definition({"erp.toml": source(ready, "erp", "", '"public.hanging" = { key = ["id"] }')})
        assert ready.run("apply", "sources", env=env).returncode == 0
        worker = ready.start("work", env=env)
        until(lambda: _query(url, "select status from _rowvioli.status") == [("loading",)])
        run = one_run(worker)
        subprocess.run(["docker", "restart", name], check=True, capture_output=True)
        until(lambda: not alive(run), timeout=10)  # the source would hold it for a minute
        _wait(url)
        # the log, runs and the status give the same reason
        lost = "connection to the target lost"
        until(lambda: _query(url, "select status, reason from _rowvioli.runs") == [("failed", lost)])
        assert _query(url, "select status, reason from _rowvioli.status") == [("failed", lost)]
        ready.source("update pace set seconds = 0")  # replacing the view would wait: the source still reads for it
        _query(url, "update _rowvioli.tables set requested_at = now()")  # instead of waiting out the pause
        until(lambda: _query(url, "select status from _rowvioli.status") == [("ok",)], timeout=30)
        assert sorted(_query(url, "select * from raw_erp.hanging")) == sorted(ready.source("select * from hanging"))
        err = said_after_sigterm(worker)
        assert re.search(r"✘ raw_erp\.hanging +failed +\d+\.\ds  connection to the target lost", err), err
        assert "the target is unreachable" in err and "SELECT" not in err, err  # a reason is one line
        assert err.count("⚠ the target is unreachable") == 1, err  # once per outage
        assert len(re.findall(r"✔ the target is reachable again after \d+s", err)) == 1, err
        assert err.index("⚠ the target is unreachable") < err.index("reachable again"), err
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def said_after_sigterm(worker):
    """What a worker said on stderr, after it was asked to stop."""
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    return worker.stderr.read()


class Gate:
    """A forwarding socket between the program and the shared target that can stop forwarding: connections are
    accepted and stay open, and nothing passes, as behind a paused host or a firewall that drops packets."""

    def __init__(self, url):
        self.open, self.listener = threading.Event(), socket.create_server(("127.0.0.1", 0))
        self.open.set()
        self.address = url.split("@", 1)[1].split("/", 1)[0].rsplit(":", 1)
        self.url = url.replace("@" + ":".join(self.address) + "/", f"@127.0.0.1:{self.listener.getsockname()[1]}/")
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        with contextlib.suppress(OSError):  # the listener closed at the test's end
            while True:
                client = self.listener.accept()[0]
                server = socket.create_connection((self.address[0], int(self.address[1])))
                for a, b in ((client, server), (server, client)):
                    threading.Thread(target=self.forward, args=(a, b), daemon=True).start()

    def forward(self, a, b):
        with contextlib.suppress(OSError):
            while data := a.recv(65536):
                self.open.wait()  # held here while stopped
                b.sendall(data)
        with contextlib.suppress(OSError):
            b.shutdown(socket.SHUT_WR)


@pytest.fixture
def gate(ready):
    g = Gate(ready.target_url)
    yield g
    g.open.set()
    g.listener.close()



@pytest.mark.parametrize("command", ["work", "run"])
def test_ctrl_c_ends_the_worker_within_seconds_while_the_target_does_not_answer(ready, gate, command):
    slow(ready, "hanging", 60, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    worker = subprocess.Popen([ROWVIOLI, command], cwd=ready.dir, env=ready._env({"ROWVIOLI_TARGET_URL": gate.url}),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    ready.started.append(worker)
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)])
    gate.open.clear()
    time.sleep(3)  # the worker asks the target every two seconds: it waits for an answer now
    os.killpg(worker.pid, signal.SIGINT)
    assert worker.wait(timeout=10) == 130
    assert re.search(r"stopped by Ctrl\+C, 1 run ended$", worker.stderr.read().strip())


def test_ctrl_c_ends_run_of_a_source_within_seconds_while_the_target_does_not_answer_its_request(ready, gate):
    gate.open.clear()
    worker = subprocess.Popen([ROWVIOLI, "run", "erp"], cwd=ready.dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=ready._env({"ROWVIOLI_TARGET_URL": gate.url}), text=True, start_new_session=True)
    ready.started.append(worker)
    time.sleep(2)
    os.killpg(worker.pid, signal.SIGINT)
    assert worker.wait(timeout=10) == 130
    err = worker.stderr.read()
    assert re.search(r"stopped by Ctrl\+C, 0 runs ended$", err.strip()) and "Traceback" not in err, err


def test_work_on_sigterm_ends_within_seconds_while_the_target_does_not_answer(ready, gate):
    worker = ready.start("work", env={"ROWVIOLI_TARGET_URL": gate.url})
    time.sleep(1)
    gate.open.clear()
    time.sleep(3)
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=10) == 0
    assert "stopping, 0 runs finish" in worker.stderr.read()


def said(worker):
    """The lines a worker says on stderr, as it says them."""
    lines = []

    def read():
        for line in worker.stderr:
            lines.append(line)
    threading.Thread(target=read, daemon=True).start()
    return lines


def test_work_on_sigterm_between_two_questions_says_stopping_at_once_while_the_target_does_not_answer(ready, gate):
    slow(ready, "hanging", 60, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    worker = ready.start("work", env={"ROWVIOLI_TARGET_URL": gate.url})
    lines = said(worker)
    until(lambda: ready.target("select status from _rowvioli.status") == [("loading",)])
    gate.open.clear()
    worker.send_signal(signal.SIGTERM)  # while it listens to its run: its next question waits a minute
    until(lambda: any("stopping, 1 run finishes" in line for line in lines), timeout=4)


def test_work_stopping_without_a_run_or_a_connection_ends_without_asking_the_target_again(ready, gate):
    worker = ready.start("work", env={"ROWVIOLI_TARGET_URL": gate.url})
    lines = said(worker)
    until(lambda: any(" started with " in line for line in lines))
    gate.open.clear()
    until(lambda: any("the target is unreachable" in line for line in lines), timeout=2 + 60 + 5)
    worker.send_signal(signal.SIGTERM)  # while it waits two seconds to connect again
    assert worker.wait(timeout=5) == 0
    assert any("stopping, 0 runs finish" in line for line in lines), lines


def test_a_target_that_does_not_answer_for_the_bound_is_unreachable_and_reachable_again_when_it_answers(ready, gate):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    worker = ready.start("work", env={"ROWVIOLI_TARGET_URL": gate.url})
    until(lambda: ready.target("select status from _rowvioli.status") == [("ok",)])
    gate.open.clear()
    # every other command that asks the target waits for its answer as long, in the same wait
    (ready.dir / "elsewhere").mkdir()  # `list` without a definition here reads the source's connection in the target
    env = ready._env({"ROWVIOLI_TARGET_URL": gate.url})
    others = [subprocess.Popen([ROWVIOLI, *command], cwd=ready.dir / where, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=env)
              for command, where in ((["status"], "."), (["status", "--check"], "."), (["apply"], "."),
                                     (["list", "erp"], "elsewhere"))]
    # and one whose statement waits for a lock on a target that answers, as during an init
    holder = psycopg.connect(ready.target_url)
    holder.execute("lock table _rowvioli.tables in access exclusive mode")
    others.append(subprocess.Popen([ROWVIOLI, "status"], cwd=ready.dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=ready._env({})))
    ready.started.extend(others)
    time.sleep(2 + 60 + 2)  # the next question, the bound of a minute, and a try to connect again
    for other in others:
        assert other.wait(timeout=10) == 1
        err = other.stderr.read()
        assert err.strip() == ("the target gave no answer for 60 seconds: it cannot be reached, or a statement waits "
                               "for a lock there (pg_stat_activity shows it)") and not other.stdout.read(), err
    holder.close()
    gate.open.set()
    ready.target("update _rowvioli.tables set requested_at = now()")
    until(lambda: ready.target("select count(*) from _rowvioli.runs where status = 'ok'") == [(2,)], timeout=20)
    err = said_after_sigterm(worker)
    assert err.count("⚠ the target is unreachable") == 1, err
    assert re.search(r"⚠ the target is unreachable, connecting again every two seconds: .*60 seconds", err), err
    assert len(re.findall(r"✔ the target is reachable again after \d+s", err)) == 1, err
    assert err.index("⚠ the target is unreachable") < err.index("reachable again"), err


def test_work_says_its_start_and_what_it_loads_and_the_counts_equal_those_in_runs(ready):
    ready.source("create table customers (id int primary key)")
    ready.source("insert into customers select generate_series(1, 1000)")
    ready.source("create table customer_addresses (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }\n"public.customer_addresses" = { key = ["id"] }'))
    worker = ready.start("work", "--slots", "3", env=COLOUR)
    until(lambda: ready.target("select status from _rowvioli.status") == [("ok",), ("ok",)])
    db = ready.target("select current_database()")[0][0]
    err = said_after_sigterm(worker)
    assert re.match(rf"\033\[2m\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d\033\[0m   worker \S+ started with 3 slots on {db}\n", err)
    assert "~~~" not in err  # no mascot when stderr is a pipe
    wide = len("raw_erp.customer_addresses")  # the longest name in scope: the shorter one is padded to it
    assert re.search(rf"\033\[0m ▶ {'raw_erp.customers':<{wide}} started +run \d\n", err)
    [(inserted, updated, deleted)] = ready.target(
        "select inserted, updated, deleted from _rowvioli.runs r join _rowvioli.status s on s.id = r.\"table\" "
        "where s.target_table = 'raw_erp.customers'")
    counts = f"{f'+{inserted:,}':>11} {f'~{updated:,}':>11} {f'-{deleted:,}':>11}"
    assert re.search(rf"\033\[0m \033\[32m✔ {'raw_erp.customers':<{wide}} ok +\d+\.\ds  {re.escape(counts)}\033\[0m\n", err)


def test_work_says_a_failure_with_the_reason_of_the_status(ready):
    apply(ready, source(ready, "erp", "", '"public.missing" = { key = ["id"] }'))
    worker = ready.start("work")
    until(lambda: ready.target("select status from _rowvioli.status") == [("failed",)])
    [(reason,)] = ready.target("select reason from _rowvioli.status")
    assert re.search(rf"✘ raw_erp\.missing +failed +\d+\.\ds  {re.escape(reason)}", said_after_sigterm(worker))


def test_work_with_nothing_due_says_only_its_start(ready):
    worker = ready.start("work")
    time.sleep(3)
    err = said_after_sigterm(worker)
    assert " started with " in err
    assert "nothing due" not in err


def test_an_idle_work_on_sigterm_says_stopping_with_0_runs(ready):
    worker = ready.start("work")
    time.sleep(1)
    assert "stopping, 0 runs finish" in said_after_sigterm(worker)


def test_work_on_sigterm_says_stopping_and_the_run_still_says_ok(ready):
    slow(ready, "first", 3, 1)
    apply(ready, source(ready, "erp", "", '"public.first" = { key = ["id"] }'))
    worker = ready.start("work")
    until(lambda: ready.target("select count(*) from _rowvioli.status where status = 'loading'") == [(1,)])
    err = said_after_sigterm(worker)
    assert "stopping, 1 run finishes" in err
    assert re.search(r"✔ raw_erp\.first +ok ", err)


def test_a_run_ended_after_max_seconds_gives_a_failure_line(ready):
    slow(ready, "hanging", 30, 1)
    apply(ready, source(ready, "erp", "max_seconds = 2", '"public.hanging" = { key = ["id"] }'))
    assert re.search(r"✘ raw_erp\.hanging +failed +2\.\ds  ended after max_seconds = 2", ready.run("run").stderr)


def test_a_run_process_dying_before_its_claim_gives_a_line_with_its_exit_code(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ready.target("alter table _rowvioli.runs add constraint broken check (false) not valid")
    # ticket 15, I1: with its cause, by the one rule of a reason
    assert re.search(r'✘ a run process ended with exit code 1 before it claimed anything: new row for relation "runs" '
                     r'violates check constraint "broken"', ready.run("run", timeout=20).stderr)


def test_a_run_process_ended_by_a_signal_before_its_claim_gives_a_line_with_the_signals_name(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    r = ready.run("run", env=site(ready, "import os; os.abort()"), timeout=20)  # as a library under a limit of threads
    assert r.returncode == 1 and "✘ a run process ended by SIGABRT before it claimed anything" in r.stderr, r.stderr


def test_a_run_process_a_signal_ends_after_its_claim_fails_its_table_naming_the_signal(ready):
    slow(ready, "hanging", 30, 1)
    apply(ready, source(ready, "erp", "", '"public.hanging" = { key = ["id"] }'))
    # killed a second after its claim, while it reads, as the system does when memory runs out
    env = site(ready, "import json, os, threading; d = json.dumps; json.dumps = lambda o, **k: (threading.Timer(1, "
                      "os.kill, (os.getpid(), 9)).start() if 'claimed' in o else None, d(o, **k))[1]")
    r = ready.run("run", env=env, timeout=40)
    cause = ("the run process was ended by SIGKILL; the system ends a process so when memory runs out: give the worker "
             "more memory, or fewer slots")
    assert r.returncode == 1 and json.loads(r.stdout)["tables"] == {
        "raw_erp.hanging": {"status": "failed", "reason": cause}}, r.stdout + r.stderr
    assert re.search(rf"✘ raw_erp\.hanging +failed +\d+\.\ds  {re.escape(cause)}", r.stderr), r.stderr
    assert ready.target("select status, reason from _rowvioli.status") == [("failed", cause)]
    assert ready.target("select status, reason from _rowvioli.runs") == [("failed", cause)]


ABORTS = ("a run process ended by SIGABRT before it claimed anything; likely a limit of processes or threads stopped "
          "the run process; raise it (a container's pids limit, TasksMax of a systemd unit, ulimit -u)")


@pytest.mark.parametrize("first, line", [
    (0, ABORTS), (1, "a run process could not start: [Errno 11] Resource temporarily unavailable: a limit of processes "
                     "or threads stopped the run process; raise it (a container's pids limit, TasksMax of a systemd "
                     "unit, ulimit -u)")])
def test_python_aborting_run_processes_before_their_claim_and_starts_that_fail_are_one_limit_said_once(
        ready, first, line):
    ready.source("create table customers (id int primary key)")  # one start a round, in the order of the calls
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    # under a pids limit some starts fail and some run processes abort, as Python does when it cannot start a thread
    env = failing_starts(ready, "work", f"""
def popen(*args, **kwargs):
    started.append(1)
    if len(started) % 2 == {first}:
        raise OSError(11, 'Resource temporarily unavailable')
    return real([sys.executable, '-c', 'import os; os.abort()'], **kwargs)
subprocess.Popen = popen""")
    worker = ready.start("work", env=env)
    lines = said(worker)
    until(lambda: any("✘" in line for line in lines))
    time.sleep(8)  # shortcut: a time, not a condition: rounds of both, and the later must say nothing
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    crashes = [line for line in lines if "✘" in line]
    assert len(crashes) == 1 and f"✘ {line}\033" in crashes[0], lines


def test_work_says_a_failure_before_the_claim_once_with_its_cause_and_not_four_times_a_second(ready):  # ticket 15, I1
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ready.target("alter table _rowvioli.runs add constraint broken check (false) not valid")
    worker = ready.start("work")
    time.sleep(5)  # shortcut: a time, not a condition: the lines that must not come have no condition to wait for
    worker.send_signal(signal.SIGTERM)
    lines = [line for line in worker.communicate(timeout=20)[1].splitlines() if "before it claimed" in line]
    assert len(lines) == 1 and 'violates check constraint "broken"' in lines[0], lines


def read_only(rv, on):
    """Makes new sessions of the target read-only, or no longer, and requests every table, in one transaction."""
    rv.target(f"""start transaction read write;
                  do $$ begin execute format('alter database %I {"set default_transaction_read_only = on" if on else
                  "reset default_transaction_read_only"}', current_database()); end $$;
                  update _rowvioli.tables set requested_at = now(); commit""")


def test_work_says_a_cause_before_the_claim_again_when_it_comes_back_after_a_claim(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ok(ready)
    worker = ready.start("work")
    lines = said(worker)
    until(lambda: any(" started with " in line for line in lines))
    for runs in (2, 3):  # two episodes of a read-only target with a claim between them
        read_only(ready, True)
        time.sleep(5)  # shortcut: a time, not a condition: two run processes fail, and the second must say nothing
        read_only(ready, False)
        until(lambda: ready.target("select count(*) from _rowvioli.runs where status = 'ok'") == [(runs,)])
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    crashes = [line for line in lines if "before it claimed" in line]
    assert len(crashes) == 2 and all("read-only transaction" in line for line in crashes), lines


def site(rv, code):
    """PYTHONPATH with a sitecustomize.py that runs `code` in every run process at its start, as a library would."""
    (rv.dir / "site").mkdir()
    (rv.dir / "site" / "sitecustomize.py").write_text(f"import sys\nif 'rowvioli.load' in sys.orig_argv:\n    {code}\n")
    return {"PYTHONPATH": str(rv.dir / "site")}


def two_tables(rv):
    rv.source("create table customers (id int primary key)")
    rv.source("create table orders (id int primary key)")
    apply(rv, source(rv, "erp", "", '"public.customers" = { key = ["id"] }\n"public.orders" = { key = ["id"] }'))


def test_a_run_process_that_does_not_exit_after_its_answer_is_killed_and_frees_its_slot(ready):
    two_tables(ready)
    # a library whose handler at exit hangs keeps the process alive after its answer; it notes being asked to end
    asked = ready.dir / "asked"
    env = site(ready, "import atexit, pathlib, signal, time; atexit.register(lambda: (signal.signal(signal.SIGINT, "
                      f"lambda *_: pathlib.Path({str(asked)!r}).touch()), time.sleep(3600)))")
    r = ready.run("run", "--slots", "1", env=env, timeout=40)
    assert r.returncode == 0, r.stderr
    assert not asked.exists()  # killed after its 5 seconds, not asked as a run past its max_seconds
    assert json.loads(r.stdout)["tables"] == {t: {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
                                              for t in ("raw_erp.customers", "raw_erp.orders")}
    assert r.stderr.count(" ok ") == 2 and "failed" not in r.stderr, r.stderr  # each answer once
    assert ready.target("select status, reason from _rowvioli.runs") == [("ok", None), ("ok", None)]


def test_lines_of_a_run_process_that_the_worker_does_not_know_are_skipped(ready):
    two_tables(ready)
    # what a library may print before the run takes fd 1, or a newer program may say
    noise = ["some library 1.2: welcome", "[1, 2]", '"text"', "3", '{"new": 1}', '{"long": "a step"}',
             '{"status": "x"}', '{"claimed": "x"}',  # a key the worker knows without the fields it reads, as a later
             '{"error": "x", "status": "y"}']  # format may send; one of each side of the claim, read before it
    r = ready.run("run", env=site(ready, f"print(*{noise!r}, sep='\\n', flush=True)"))
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr
    assert r.stderr.count(" ok ") == 2, r.stderr


@pytest.mark.parametrize("text", ["some library 1.2: welcome", 'some library {"version": "1.2"} {: welcome'])
def test_a_line_of_a_run_process_with_a_librarys_text_before_it_is_read_from_its_brace(ready, text):
    two_tables(ready)
    # a library's print(..., end="") before the run took fd 1 glues its text to the claim, braces of its own too
    r = ready.run("run", env=site(ready, f"print({text!r}, end='', flush=True)"))
    assert r.returncode == 0 and r.stderr.count(" ok ") == 2, r.stderr


# a newer program's answer, as a worker of the older version reads it: under another key, or without a field it reads
@pytest.mark.parametrize("answer", ["{'answer': o}", "{k: v for k, v in o.items() if k != 'table'}"])
def test_a_run_whose_answer_the_worker_does_not_know_gets_the_answer_of_its_row(ready, answer):
    two_tables(ready)
    ready.source("insert into customers values (1)")
    ready.source("drop table orders")
    env = site(ready, f"import json; d = json.dumps; json.dumps = lambda o, **k: d({answer} if 'table' in o else o, "
                      "**k)")
    r = ready.run("run", env=env)
    [(reason,)] = ready.target("select reason from _rowvioli.status where target_table = 'raw_erp.orders'")
    assert json.loads(r.stdout)["tables"] == {"raw_erp.customers": {"status": "ok", "inserted": 1, "updated": 0, "deleted": 0},
                                              "raw_erp.orders": {"status": "failed", "reason": reason}}, r.stderr
    assert re.search(r"✔ raw_erp\.customers +ok +\d+\.\ds +\+1 ", r.stderr), r.stderr
    assert re.search(rf"✘ raw_erp\.orders +failed +\d+\.\ds  {re.escape(reason)}", r.stderr), r.stderr


def test_a_run_process_that_cannot_start_is_said_once_as_a_crash(ready):
    # under `work` the same cause is said once too: test_starts_that_fail_on_one_limit_with_and_without_a_file_name...
    two_tables(ready)
    r = ready.run("run", "--slots", "4", open_files=10, timeout=20)  # it starts no more and exits 1
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr
    cause = ("a run process could not start: [Errno 24] Too many open files: a limit of open files stopped the run "
             "process; raise it (ulimit -n, LimitNOFILE of a systemd unit, a container's nofile ulimit)")
    assert r.stderr.count(f"✘ {cause}") == 1, r.stderr
    # the tables it never tried fail with the cause, in its lines and its answer
    assert json.loads(r.stdout)["tables"] == {t: {"status": "failed", "reason": cause}
                                              for t in ("raw_erp.customers", "raw_erp.orders")}, r.stderr
    assert all(re.search(rf"✘ raw_erp\.{t} +failed +0\.0s  {re.escape(cause)}", r.stderr)
               for t in ("customers", "orders")), r.stderr


NO_START = """
def popen(*args, **kwargs):
    raise OSError(11, 'Resource temporarily unavailable')
subprocess.Popen = popen"""


def failing_starts(rv, who, code):
    """PYTHONPATH with a sitecustomize.py in which `code` replaces subprocess.Popen in the process of `rowvioli <who>`:
    the worker's starts of run processes, as under a limit of processes or open files."""
    (rv.dir / "site").mkdir()
    (rv.dir / "site" / "sitecustomize.py").write_text(
        f"import subprocess, sys\nif {who!r} in sys.orig_argv:\n    real, started = subprocess.Popen, []\n"
        + "".join(f"    {line}\n" for line in code.strip().split("\n")))
    return {"PYTHONPATH": str(rv.dir / "site")}


@pytest.mark.parametrize("signum, code, name", [(signal.SIGINT, 130, "Ctrl+C"), (signal.SIGTERM, 143, "SIGTERM")])
def test_a_signal_while_run_reads_the_tables_it_never_tried_ends_it_as_at_any_question(ready, signum, code, name):
    two_tables(ready)
    env = failing_starts(ready, "run", """
def popen(*args, **kwargs):
    raise OSError(11, 'Resource temporarily unavailable')
subprocess.Popen = popen
import rowvioli.work as w  # its read of the tables it never tried waits, as a slow target does
w.UNTRIED = w.UNTRIED.replace('ORDER BY', 'AND (SELECT true FROM pg_sleep(8)) ORDER BY')""")
    worker = ready.start("run", env=env)
    until(lambda: ready.target("select 1 from pg_stat_activity where datname = current_database() and query like "
                               "'%pg_sleep(8)%' and pid <> pg_backend_pid()"))
    worker.send_signal(signum)
    assert worker.wait(timeout=10) == code
    err = worker.stderr.read()
    assert "Traceback" not in err and err.strip().endswith(f"stopped by {name}, 0 runs ended"), err


def test_starts_that_fail_on_one_limit_with_and_without_a_file_name_are_one_cause(ready):
    two_tables(ready)
    env = failing_starts(ready, "work", """
def popen(*args, **kwargs):
    started.append(1)  # the system names the file of the descriptor it could not open, or none
    raise OSError(24, 'Too many open files', *(['/dev/null'] if len(started) % 2 else []))
subprocess.Popen = popen""")
    worker = ready.start("work", env=env)
    lines = said(worker)
    until(lambda: any(" started with " in line for line in lines))
    time.sleep(9)  # shortcut: a time, not a condition: about three rounds of starts, and the later must say nothing
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    crashes = [line for line in lines if "could not start" in line]
    assert len(crashes) == 1 and "[Errno 24] Too many open files" in crashes[0] and "/dev/null" not in crashes[0], lines


def test_a_limit_that_fails_the_process_in_one_round_and_its_thread_in_the_next_is_one_cause(ready):
    two_tables(ready)
    tried = ready.dir / "tried"
    env = failing_starts(ready, "work", f"""
import threading
thread, start = [], threading.Thread.start
def popen(*args, **kwargs):
    started.append(1)
    open({str(tried)!r}, "a").write("x\\n")
    if len(started) % 2:
        raise OSError(11, 'Resource temporarily unavailable')
    thread.append(1)  # the start of the thread that reads it fails
    return real(*args, **kwargs)
def no_thread(self):
    if thread:
        thread.clear()
        raise RuntimeError("can't start new thread")
    return start(self)
subprocess.Popen, threading.Thread.start = popen, no_thread""")
    worker = ready.start("work", env=env)
    lines = said(worker)
    until(lambda: tried.exists() and len(tried.read_text().split()) >= 4, timeout=20)  # two rounds of each
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    assert sum("could not start" in line for line in lines) == 1, lines


def test_a_start_that_fails_and_a_run_process_that_dies_before_its_claim_in_one_round_are_both_said(ready):
    two_tables(ready)
    ready.target("alter table _rowvioli.runs add constraint broken check (false) not valid")  # it dies at its claim
    env = failing_starts(ready, "run", """
def popen(*args, **kwargs):
    if started:
        raise OSError(11, 'Resource temporarily unavailable')
    started.append(1)
    return real(*args, **kwargs)
subprocess.Popen = popen""")
    r = ready.run("run", "--slots", "4", env=env, timeout=30)
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr
    cause = ("a run process could not start: [Errno 11] Resource temporarily unavailable: a limit of processes or threads "
             "stopped the run process; raise it (a container's pids limit, TasksMax of a systemd unit, ulimit -u)")
    assert r.stderr.count(f"✘ {cause}") == 1, r.stderr
    assert r.stderr.count("✘ a run process ended with exit code 1 before it claimed anything: new row") == 1, r.stderr
    # the first cause, which stopped it starting more
    assert json.loads(r.stdout)["tables"] == {t: {"status": "failed", "reason": cause}
                                              for t in ("raw_erp.customers", "raw_erp.orders")}, r.stderr


# a later format's claim, as a worker of the older version reads it: its run is still supervised and its answer taken
@pytest.mark.parametrize("claim", ["{k: v for k, v in o.items() if k != 'max_seconds'}",
                                   "o | {'max_seconds': str(o['max_seconds'])}"])
def test_a_claim_whose_max_seconds_the_worker_cannot_read_is_taken_with_the_default(ready, claim):
    two_tables(ready)
    ready.source("insert into customers values (1)")
    env = site(ready, f"import json; d = json.dumps; json.dumps = lambda o, **k: d({claim} if 'claimed' in o else o, "
                      "**k)")
    r = ready.run("run", env=env)
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr
    assert json.loads(r.stdout)["tables"] == {
        "raw_erp.customers": {"status": "ok", "inserted": 1, "updated": 0, "deleted": 0},
        "raw_erp.orders": {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}}, r.stderr
    assert all(re.search(rf"▶ raw_erp\.{t} +started ", r.stderr) for t in ("customers", "orders")), r.stderr


def at_most_two_runs(rv):
    """PYTHONPATH that lets the worker start a run process only while fewer than two of its run processes live, as
    a limit of processes or open files does that fails only some starts."""
    (rv.dir / "site").mkdir()
    (rv.dir / "site" / "sitecustomize.py").write_text(
        "import subprocess, sys\n"
        "if 'work' in sys.orig_argv:\n"
        "    real, started = subprocess.Popen, []\n"
        "    def popen(*args, **kwargs):\n"
        "        if sum(p.poll() is None for p in started) >= 2:\n"
        "            raise OSError(11, 'Resource temporarily unavailable')\n"
        "        started.append(real(*args, **kwargs))\n"
        "        return started[-1]\n"
        "    subprocess.Popen = popen\n")
    return {"PYTHONPATH": str(rv.dir / "site")}


def test_a_start_that_fails_between_starts_that_succeed_is_said_once_and_not_after_every_claim(ready):
    slow(ready, "hanging", 30, 1)
    names = ["a", "b", "c", "d", "e"]
    for name in names:
        ready.source(f"create table {name} (id int primary key)")
    apply(ready, source(ready, "erp", "parallel = 4", '"public.hanging" = { key = ["id"] }\n'
                        + "\n".join(f'"public.{n}" = {{ key = ["id"] }}' for n in names)))
    worker = ready.start("work", "--slots", "4", env=at_most_two_runs(ready))
    lines = said(worker)
    until(lambda: ready.target("select count(*) from _rowvioli.status where status = 'ok'") == [(5,)], timeout=40)
    assert sum("✘ a run process could not start: [Errno 11]" in line for line in lines) == 1, lines


def test_work_reads_its_runs_while_a_run_process_cannot_start_and_starts_one_again_once_it_can(ready):
    two_tables(ready)
    failing = ready.dir / "failing"
    failing.touch()
    (ready.dir / "site").mkdir()  # in the worker: from its second run process on, as under a pids limit
    (ready.dir / "site" / "sitecustomize.py").write_text(
        "import os, subprocess, sys\n"
        "if 'work' in sys.orig_argv:\n"
        "    real, started = subprocess.Popen, []\n"
        "    def popen(*args, **kwargs):\n"
        f"        if started and os.path.exists({str(failing)!r}):\n"
        "            raise OSError(11, 'Resource temporarily unavailable')\n"
        "        started.append(1)\n"
        "        return real(*args, **kwargs)\n"
        "    subprocess.Popen = popen\n")
    worker = ready.start("work", "--slots", "4", env={"PYTHONPATH": str(ready.dir / "site")})
    lines = said(worker)
    first = until(lambda: next((m[1] for line in lines if (m := re.search(r"✔ (raw_erp\.\w+) +ok ", line))), None))
    assert any(re.search(rf"▶ {first} +started ", line) for line in lines), lines
    # said after the round in which the worker listened, so it may come after the first run's answer
    until(lambda: any("✘ a run process could not start: [Errno 11]" in line for line in lines))
    failing.unlink()
    until(lambda: ready.target("select count(*) from _rowvioli.status where status = 'ok'") == [(2,)])
    failing.touch()  # after a round in which every start succeeded, the cause that comes back is said again
    ready.target("update _rowvioli.tables set requested_at = now()")
    until(lambda: sum("✘ a run process could not start: [Errno 11]" in line for line in lines) == 2, timeout=20)
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0


def test_a_start_that_fails_again_after_rounds_without_a_start_is_not_said_again(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ok(ready)  # due again only when requested
    env = failing_starts(ready, "work", NO_START)
    worker = ready.start("work", env=env)
    lines = said(worker)
    until(lambda: any(" started with " in line for line in lines))
    ready.target("update _rowvioli.tables set requested_at = now()")
    until(lambda: any("could not start" in line for line in lines))
    ready.target("update _rowvioli.tables set requested_at = null")  # nothing due: rounds that start nothing
    time.sleep(5)  # shortcut: a time, not a condition: a round or two without a start, which end no spell
    ready.target("update _rowvioli.tables set requested_at = now()")
    time.sleep(5)  # shortcut: a time, not a condition: rounds in which the start fails again
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    assert sum("could not start" in line for line in lines) == 1, lines


def slow_tables(rv, names, settings=""):
    """Tables of a source view each, whose one row takes 3 seconds to read."""
    for name in names:
        slow(rv, name, 1, 3)
    apply(rv, source(rv, "erp", "", "\n".join(f'"public.{n}" = {{ key = ["id"]{settings} }}' for n in names)))


def second_start_fails(rv):
    return failing_starts(rv, "run", """
def popen(*args, **kwargs):
    started.append(1)
    if len(started) == 2:
        raise OSError(11, 'Resource temporarily unavailable')
    return real(*args, **kwargs)
subprocess.Popen = popen""")


def test_run_starts_no_run_process_after_one_could_not_start_while_another_runs(ready):
    slow_tables(ready, ["a", "b", "c"])
    r = ready.run("run", "--slots", "2", env=second_start_fails(ready), timeout=30)
    # the first loads, the two it did not start fail with the cause, though a slot was free while the first ran
    statuses = sorted(answer["status"] for answer in json.loads(r.stdout)["tables"].values())
    assert statuses == ["failed", "failed", "ok"], r.stderr


def test_run_does_not_fail_a_table_it_loaded_that_is_due_again_when_a_start_failed(ready):
    slow_tables(ready, ["a", "b"], ', max_age = "1s"')  # due again by the end of its run
    r = ready.run("run", "--slots", "2", env=second_start_fails(ready), timeout=30)
    statuses = sorted(answer["status"] for answer in json.loads(r.stdout)["tables"].values())
    assert statuses == ["failed", "ok"], r.stderr


def test_run_does_not_fail_a_table_another_worker_is_loading_when_a_start_failed(ready):
    two_tables(ready)
    with psycopg.connect(ready.target_url, autocommit=True) as other:  # its lock, as a run of another worker holds it
        other.execute("select pg_advisory_lock(source_id, id) from _rowvioli.status "
                      "where target_table = 'raw_erp.orders'")
        r = ready.run("run", env=failing_starts(ready, "run", NO_START), timeout=30)
    assert list(json.loads(r.stdout)["tables"]) == ["raw_erp.customers"], r.stderr


def test_a_claim_whose_max_seconds_the_worker_cannot_read_is_bounded_by_the_default(monkeypatch):
    monkeypatch.setattr(work, "say_run", lambda *_: None)
    p, lines, runs = object(), queue.Queue(), {}
    runs[p] = None
    lines.put((p, json.dumps({"claimed": "raw_erp.t", "run": 1, "max_seconds": "60"})))
    work.listen(runs, {}, [], 0.1, lines)
    bound = definition.DEFAULTS["max_seconds"]
    assert runs[p]["max_seconds"] == bound and 0 < runs[p]["deadline"] - time.monotonic() <= bound, runs[p]


def test_a_run_process_whose_target_the_program_refuses_says_why_before_its_claim(ready):  # ticket 15, I1
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    ok(ready)
    worker = ready.start("work")
    until(lambda: ready.target("select 1 from pg_stat_activity where datname = current_database() and query like "
                               "'%The claimable tables%' and pid <> pg_backend_pid()"))  # it asks what is claimable
    ready.target(f"update _rowvioli.meta set schema_version = {SCHEMA_VERSION + 1}; "
                 "update _rowvioli.tables set requested_at = now()")
    time.sleep(4)  # shortcut: a time, not a condition: the run process says it on the worker's stderr alone
    worker.send_signal(signal.SIGTERM)
    assert (f"before it claimed anything: the target has schema version {SCHEMA_VERSION + 1}, this program works with "
            f"version {SCHEMA_VERSION}"
            in worker.communicate(timeout=20)[1])


def test_a_run_process_whose_target_an_init_of_a_later_version_upgrades_after_its_check_claims_nothing(ready):
    """Between a run process's check of the version and its claim: the claim waits for the init and reads the
    version again, so a program of before claims nothing once init has brought the target further."""
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    waiting = ("select 1 from pg_stat_activity where datname = current_database() and wait_event = 'advisory' "
               "and pid <> pg_backend_pid()")
    with psycopg.connect(ready.target_url, autocommit=True) as init:  # as `init` does it: its lock, then its step
        init.execute("select pg_advisory_lock(hashtext('_rowvioli'))")
        init.execute("begin")
        init.execute(f"update _rowvioli.meta set schema_version = {SCHEMA_VERSION + 1}")
        run = ready.start("run")  # its check reads the version of before: the step is not committed
        until(lambda: run.poll() is not None or ready.target(waiting), timeout=30)
        init.execute("commit")
        init.execute("select pg_advisory_unlock(hashtext('_rowvioli'))")
    err = run.communicate(timeout=30)[1]
    assert (f"before it claimed anything: the target has schema version {SCHEMA_VERSION + 1}, this program works with "
            f"version {SCHEMA_VERSION}") in err, err
    assert ready.target("select count(*) from _rowvioli.runs") == [(0,)]


def test_run_processes_waiting_in_their_claim_for_an_init_under_way_are_said_once_and_load_after_it(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    waiting = ("select 1 from pg_stat_activity where datname = current_database() and wait_event = 'advisory' "
               "and pid <> pg_backend_pid()")
    with psycopg.connect(ready.target_url, autocommit=True) as init:  # as `init` holds it, during a long step
        init.execute("select pg_advisory_lock(hashtext('_rowvioli'))")
        run = ready.start("run")
        until(lambda: ready.target(waiting), timeout=30)
        time.sleep(5)  # shortcut: a time, not a condition: the worker says it on its stderr alone
        init.execute("select pg_advisory_unlock(hashtext('_rowvioli'))")
    out, err = run.communicate(timeout=30)
    assert run.returncode == 0 and err.count("waiting for an init") == 1, err
    assert "  run processes are waiting for an init under way, which holds the schema _rowvioli: they claim once it " \
           "has finished\n" in err, err


def test_work_shows_the_mascot_before_its_start_line_at_a_terminal_and_nothing_that_moves_the_cursor(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    master, slave = pty.openpty()
    worker = subprocess.Popen([ROWVIOLI, "work"], cwd=ready.dir, env=ready._env(COLOUR | {"PYTHONIOENCODING": "utf-8"}),
                              stdout=subprocess.DEVNULL, stderr=slave)
    ready.started.append(worker)
    os.close(slave)
    try:
        raw = b""
        while "✔" not in raw.decode(errors="replace"):
            assert select.select([master], [], [], 10)[0], raw
            raw += os.read(master, 4096)
        out = raw.decode()
        assert "{   v   }-[#]-{   v   }" in out.split("started with")[0]
        assert "\033[K" not in out and "\r" not in out.replace("\r\n", "") and not set("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏") & set(out), out
    finally:
        os.close(master)


def one_ok_one_failed(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }\n"public.missing" = { key = ["id"] }'))


def test_no_color_gives_the_same_lines_without_escape_codes(ready):
    one_ok_one_failed(ready)
    coloured, plain = (ready.run("run", "erp", env=COLOUR | e).stderr for e in ({}, {"NO_COLOR": "1"}))
    assert "\033[31m✘ raw_erp.missing" in coloured and "\033" not in plain
    same = lambda err: sorted(re.sub(r"\d", "0", re.sub(r"\033\[\d+m", "", err)).splitlines())  # times, runs
    assert same(coloured) == same(plain), plain
    assert re.search(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ✘ raw_erp\.missing +failed +\d+\.\ds  \S", plain, re.M), plain


def test_term_dumb_gives_no_escape_codes(ready):
    one_ok_one_failed(ready)
    err = ready.run("run", "erp", env=COLOUR | {"TERM": "dumb"}).stderr
    assert "raw_erp.customers" in err and "\033" not in err, err


def test_a_broken_stderr_pipe_does_not_change_the_exit_code(tmp_path):
    r, w = os.pipe()
    os.close(r)  # the reader is gone
    code = "import sys; from rowvioli import work; work.say('x'); sys.exit(0)"
    p = subprocess.run([sys.executable, "-c", code], stderr=w, capture_output=False, stdout=subprocess.PIPE, timeout=30)
    os.close(w)
    assert p.returncode == 0, p.returncode


def test_a_message_the_program_stops_with_keeps_exit_code_1_on_a_broken_stderr_pipe(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "ROWVIOLI_TARGET_URL"}
    r, w = os.pipe()
    os.close(r)  # the reader is gone
    p = subprocess.run([ROWVIOLI, "status"], cwd=tmp_path, env=env, stderr=w, stdout=subprocess.PIPE, timeout=30)
    os.close(w)
    assert p.returncode == 1, p.returncode
    p = subprocess.run([ROWVIOLI, "status"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert (p.returncode, p.stderr) == (1, "ROWVIOLI_TARGET_URL is not set\n")


def test_a_write_that_fails_once_loses_only_its_own_line():
    r, w = os.pipe()
    os.set_blocking(w, False)  # the file description is shared, so the worker's stderr is non-blocking too
    with contextlib.suppress(BlockingIOError):
        while True:
            os.write(w, b"." * 4096)  # full: the first line fails
    code = ("import sys; from rowvioli import work; work.say('lost'); print('tried', flush=True); "
            "sys.stdin.readline(); work.say('written'); sys.exit(0)")
    p = subprocess.Popen([sys.executable, "-c", code], stderr=w, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         text=True)
    os.close(w)
    assert p.stdout.readline() == "tried\n"
    os.set_blocking(r, False)  # the failure passes: the pipe is drained
    with contextlib.suppress(BlockingIOError):
        while os.read(r, 65536):
            pass
    p.communicate("\n", timeout=30)
    os.set_blocking(r, True)
    with os.fdopen(r, "rb") as f:
        err = f.read()
    assert p.returncode == 0 and b"written" in err, err


def test_a_question_without_a_thread_to_ask_in_is_one_the_target_did_not_answer(monkeypatch):
    def start(self):
        raise RuntimeError("can't start new thread")  # a pids limit
    monkeypatch.setattr(threading.Thread, "start", start)
    with pytest.raises(work.Silent, match="no answer: no thread to ask it could start: can't start new thread"):
        work.ask(print)


def test_say_without_a_stderr_does_not_raise(monkeypatch):
    monkeypatch.setattr("sys.stderr", None)
    work.say("x")


def test_say_to_a_stderr_without_an_encoding_does_not_raise():
    with contextlib.redirect_stderr(io.StringIO()):
        work.say("x")


def test_a_stderr_that_is_the_journal_gets_no_colour_and_any_other_does(ready, tmp_path):
    one_ok_one_failed(ready)
    for name, other in (("journal", 0), ("file", 1)):  # JOURNAL_STREAM is inherited: only stderr's own counts
        with open(tmp_path / name, "w+") as f:
            s = os.fstat(f.fileno())
            subprocess.run([ROWVIOLI, "run", "erp"], cwd=ready.dir, stdout=subprocess.DEVNULL, stderr=f, timeout=60,
                           env=ready._env(COLOUR | {"JOURNAL_STREAM": f"{s.st_dev}:{s.st_ino + other}"}))
            f.seek(0)
            err = f.read()
        assert ("\033" in err) == bool(other) and "raw_erp.customers" in err, err


def test_a_stderr_that_cannot_encode_the_marks_loses_no_line(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    r = ready.run("run", env=COLOUR | {"PYTHONIOENCODING": "ascii"})
    assert r.returncode == 0 and re.search(r"\\u2714 raw_erp\.customers +ok ", r.stderr), r.stderr


def test_control_characters_in_a_table_name_never_reach_the_log(ready):
    ready.source("create table customers (id int primary key)")
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }'))
    # `apply` refuses such a name now; one applied by an older version is in the target and keeps loading
    ready.target("update _rowvioli.tables set target_table = %s", ["a\033[2J\nBBB\r\033]0;T\a"])
    r = ready.run("run", "erp", env=COLOUR | {"NO_COLOR": "1"})
    assert "\033" not in r.stderr and "\r" not in r.stderr and "\a" not in r.stderr, repr(r.stderr)
    assert len(r.stderr.splitlines()) == 2, r.stderr  # started and ok, no forged line
    assert "a?[2J?BBB??]0;T?" in r.stderr


def test_say_writes_a_reason_with_control_characters_as_question_marks(capsys):
    work.say("failed: bad \033[31mvalue\r\n\x9bforged")
    err = capsys.readouterr().err
    assert err.endswith(" failed: bad ?[31mvalue???forged\n") and err.count("\n") == 1 and "\033" not in err
    work.say("one\u2028two\u2029three")  # str.splitlines() splits there
    assert capsys.readouterr().err.endswith(" one?two?three\n")


def test_the_marks_are_green_red_and_yellow(monkeypatch, capsys):
    monkeypatch.setattr(work, "colour", lambda: True)
    for mark, code in (("✔", 32), ("✘", 31), ("⚠", 33)):
        work.say("x", mark)
        assert capsys.readouterr().err.endswith(f" \033[{code}m{mark} x\033[0m\n")


def test_the_target_table_of_a_run_line_is_padded_to_width_and_a_longer_name_is_written_whole(monkeypatch, capsys):
    monkeypatch.setattr(work, "colour", lambda: False)
    monkeypatch.setattr(work, "WIDTH", 40)
    work.say_run({"claimed": "raw_erp.t", "started": time.monotonic()}, "started", "run 1")
    work.say_run({"claimed": "x" * 45, "started": time.monotonic()}, "started", "run 2")
    err = capsys.readouterr().err
    assert f"▶ {'raw_erp.t':<40} started " in err and f"▶ {'x' * 45} started " in err


def test_a_run_line_says_the_time_in_tenths_under_a_minute_and_as_a_person_reads_it_from_there(monkeypatch, capsys):
    monkeypatch.setattr(work, "colour", lambda: False)
    for ago in (12, 1840):
        work.say_run({"claimed": "t", "started": time.monotonic() - ago}, "ok", "x")
    short, long = capsys.readouterr().err.splitlines()
    assert re.search(r" ok +12\.\ds  x$", short) and " ok       30m 40s  x" in long


def test_two_workers_and_a_run_on_a_table_whose_shape_changes_publish_each_change_once(ready):  # ticket 14, item 4
    from test_columns import replays
    from test_columns_go_and_come import columns, log_replays
    ready.source("create table customers (id int primary key, v int, city text);"
                 "insert into customers select g, g, 'c' || g from generate_series(1, 30) g")
    # always due: the workers load it again and again, and a `run` beside them tries it once and ends
    apply(ready, source(ready, "erp", "", '"public.customers" = { key = ["id"] }').replace('"1h"', '"1s"'))
    workers = [ready.start("work", "--slots", "2") for _ in range(2)]
    shape = "select format_type(atttypid, atttypmod) from pg_attribute where attrelid = 'raw_erp.customers'::regclass" \
            " and attname = 'v'"
    until(lambda: ready.target("select status from _rowvioli.status") == [("ok",)], timeout=30)
    for change, published in [
            ("alter table customers drop column city", lambda: columns(ready) == ["id", "v"]),
            ("alter table customers add column city text; update customers set city = 'x' || id",
             lambda: "city" in columns(ready) and ready.target("select count(city) from raw_erp.customers") == [(30,)]),
            ("alter table customers alter v type bigint; update customers set v = 10000000000 where id = 1",
             lambda: ready.target(shape) == [("bigint",)]),
            ("alter table customers alter v type text using v || 'x'", lambda: ready.target(shape) == [("text",)])]:
        ready.source(change)
        racing = [ready.start("run", "erp") for _ in range(2)]  # beside the workers, on the same table
        until(published, timeout=30)
        for r in racing:
            assert r.wait(timeout=30) in (0, 1)
    for w in workers:
        w.send_signal(signal.SIGTERM)
        assert w.wait(timeout=30) == 0
    assert ready.target("select reason from _rowvioli.runs where status <> 'ok'") == []
    # each change once in the columns table, in its order
    assert [(c, op, type, mirror) for c, op, type, mirror in ready.target(
        'select "column", _op, type, mirror from _rowvioli.columns__log where "column" in (\'city\', \'v\') '
        'order by _loaded_at, "column"')] == [
        ("city", "I", "text", True), ("v", "I", "integer", True), ("city", "U", "text", False),
        ("city", "U", "text", True), ("v", "U", "bigint", True), ("v", "U", "text", True)]
    replays(ready)
    log_replays(ready)
