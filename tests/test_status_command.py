"""`rowvioli status`: the view as a table, read as the user reads it."""
import re
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from rowvioli.target import SCHEMA_VERSION


@pytest.fixture
def add(rv):
    """Creates sources 'erp' and 'crm'; returns a function that adds a table with the given facts."""
    assert rv.run("init").returncode == 0
    for s in ("erp", "crm"):
        rv.target("insert into _rowvioli.sources (name, type) values (%s, 'postgres')", [s])

    def add(source, name, max_age="1h", **facts):
        cols = ", ".join(["source", "source_table", "target_schema", "target_table", "max_age", *facts])
        vals = ", ".join(["%s"] * (5 + len(facts)))
        rv.target(f"insert into _rowvioli.tables ({cols}) values ({vals})",
                  [source, name, "raw_" + source, name, max_age, *facts.values()])
    return add


def rows(rv, *args):
    r = rv.run("status", *args)
    assert r.returncode == 0, r.stderr
    header, *lines = r.stdout.splitlines()
    assert header.split() == ["source", "table", "target", "max_age", "age", "late", "due", "kept", "status", "reason"]
    return [line.split() for line in lines]


def test_one_row_per_table_with_max_age_due_and_status(rv, add):
    recent = datetime.now(timezone.utc) - timedelta(minutes=1)
    add("erp", "late", loaded_at="2026-01-01 00:00Z", read_at="2026-01-01 00:00Z", attempted_at="2026-01-01 00:00Z", attempts=0)
    add("erp", "fresh", max_age="1d", loaded_at=recent, read_at=recent, attempted_at=recent, attempts=0)
    add("erp", "never")
    got = {r[1]: r for r in rows(rv)}
    assert " now " in " ".join(got["late"]) and " ok due for " in " ".join(got["late"])  # ok, yet due: nobody took it
    assert ("no worker took it: none is running (start rowvioli work), every slot is busy, or a worker's output says "
            "why") in " ".join(got["late"])
    assert "in" in got["fresh"] and got["fresh"][-1] == "ok"  # how the age splits depends on rounding
    assert got["never"][2:] == ["raw_erp.never", "1h", "now", "new"]  # the target name; no age


def test_a_failed_table_shows_its_reason_and_a_dead_run_worker_lost(rv, add):
    add("erp", "a", attempted_at="2026-01-01 00:00Z", attempts=1, reason="zero rows")
    add("erp", "b", attempted_at="2026-01-01 00:00Z", attempts=1)
    got = {r[1]: r for r in rows(rv)}
    assert got["a"][-3:] == ["failed", "zero", "rows"]
    assert got["b"][-3:] == ["failed", "worker", "lost"]


def test_durations_use_the_notation_of_the_definition(rv, add):
    add("erp", "t", max_age="2d")
    add("erp", "u", max_age="63m")
    got = {r[1]: r for r in rows(rv)}
    assert got["t"][2:4] == ["raw_erp.t", "2d"]
    assert got["u"][3:5] == ["1h", "3m"]


def test_names_narrow_the_rows_and_a_disabled_table_is_not_shown(rv, add):
    add("erp", "a")
    add("erp", "b")
    add("crm", "c")
    add("crm", "off", enabled=False)
    assert [r[:2] for r in rows(rv)] == [["crm", "c"], ["erp", "a"], ["erp", "b"]]
    assert [r[:2] for r in rows(rv, "erp")] == [["erp", "a"], ["erp", "b"]]
    assert [r[:2] for r in rows(rv, "erp", "b")] == [["erp", "b"]]


def test_status_needs_the_target_only_and_names_init_without_the_schema(rv, add):
    assert rv.run("status", env={"ROWVIOLI_KEY_FILE": ""}).returncode == 0  # no key file: the command needs none
    rv.target("drop schema _rowvioli cascade")
    r = rv.run("status")
    assert r.returncode != 0 and "rowvioli init" in r.stderr


def test_a_loading_table_without_progress_shows_no_reason(rv, add):
    add("erp", "t", attempted_at="2026-01-01 00:00Z", attempts=1, reason="old failure")
    [(source_id, id)] = rv.target("select source_id, id from _rowvioli.status")
    with psycopg.connect(rv.target_url, autocommit=True) as holder:
        holder.execute("select pg_advisory_lock(%s, %s)", [source_id, id])
        assert rows(rv)[0][-1] == "loading"
        assert rv.target("select reason from _rowvioli.status") == [("old failure",)]


def test_progress_shows_to_a_role_with_pg_read_all_stats_and_is_empty_without(rv, add):
    add("erp", "t")
    [(source_id, id)] = rv.target("select source_id, id from _rowvioli.status")
    # roles belong to the cluster, which other tests and runs share: names of their own
    plain, stats = (f"{name}_{rv.target_url.rsplit('/', 1)[1]}" for name in ("plain_reader", "stats_reader"))
    for role, extra in ((plain, ""), (stats, " in role pg_read_all_stats")):
        rv.target(f"create role {role} login password 'v'{extra}")
        rv.target(f"grant usage on schema _rowvioli to {role}")
        rv.target(f"grant select on _rowvioli.status to {role}")

    def written(role):
        url = rv.target_url.replace("postgres:harness-pw-7@", f"{role}:v@")
        with psycopg.connect(url) as c:
            return c.execute("select status, rows_written from _rowvioli.status").fetchone()
    # a run's session as the worker's role: the table lock, then a COPY into staging that is still going on
    with psycopg.connect(rv.target_url, autocommit=True) as run:
        run.execute("select pg_advisory_lock(%s, %s)", [source_id, id])
        run.execute("create temp table _stage (i int)")
        with run.cursor().copy("copy _stage from stdin") as copy:
            for i in range(200_000):  # enough that psycopg has sent most of it
                copy.write_row([i])
            assert written(plain) == ("loading", None)
            assert written(stats)[0] == "loading" and written(stats)[1] > 0


def test_a_role_that_may_only_read_the_status_view_can_run_status(rv, add):
    add("erp", "t")
    role = f"viewer_{rv.target_url.rsplit('/', 1)[1]}"  # roles belong to the cluster: its own name
    rv.target(f"create role {role} login password 'v'")
    rv.target(f"grant usage on schema _rowvioli to {role}")
    rv.target(f"grant select on _rowvioli.status to {role}")
    url = rv.target_url.replace("postgres:harness-pw-7@", f"{role}:v@")
    r = rv.run("status", env={"ROWVIOLI_TARGET_URL": url})
    assert r.returncode == 0 and "erp" in r.stdout, r.stderr
    rv.target("drop schema _rowvioli cascade")
    r = rv.run("status", env={"ROWVIOLI_TARGET_URL": url})
    assert r.returncode != 0 and "rowvioli init" in r.stderr and "Traceback" not in r.stderr


@pytest.mark.parametrize("version", [SCHEMA_VERSION - 1, SCHEMA_VERSION + 1])
def test_status_against_another_schema_version_says_so_on_stderr_and_prints_and_exits_as_always(rv, add, version):
    add("erp", "late", loaded_at="2026-01-01 00:00Z", read_at="2026-01-01 00:00Z", attempted_at="2026-01-01 00:00Z",
        attempts=0)
    same = [rv.run("status", *args) for args in ([], ["--check"])]
    rv.target("update _rowvioli.meta set schema_version = %s", [version])
    for args, before in zip(([], ["--check"]), same):
        r = rv.run("status", *args)
        assert (r.returncode, r.stdout) == (before.returncode, before.stdout) and before.stderr == ""
        assert r.stderr == (f"the target has schema version {version}, this program works with version "
                            f"{SCHEMA_VERSION}: what status shows may lack what version {max(version, SCHEMA_VERSION)} "
                            "added\n"), r.stderr


def test_kept_is_one_decimal_and_empty_for_a_table_never_published(rv, add):
    add("erp", "a", max_age="1h")
    add("erp", "never")
    rv.target("insert into _rowvioli.runs (\"table\", worker, started_at, finished_at, status) "
              "select id, 'w', m, m, 'ok' from _rowvioli.tables, "
              "generate_series(now() - interval '10 days', now() - interval '3 hours', interval '30 minutes') m "
              "where source_table = 'a'")
    lines = {line.split()[1]: line for line in rv.run("status").stdout.splitlines()[1:]}
    assert re.search(r"\b\d\d\.\d %", lines["a"]), lines["a"]  # late for the last two of 240 hours: 99.2
    assert "%" not in lines["never"]


def test_kept_of_a_table_that_was_late_never_reads_100(rv, add):
    add("erp", "a", max_age="1h")
    # a publish every hour and a second for 30 days: late for 720 seconds, 99.97 %
    rv.target("insert into _rowvioli.runs (\"table\", worker, started_at, finished_at, status) "
              "select id, 'w', m, m, 'ok' from _rowvioli.tables, "
              "generate_series(now() - interval '31 days', now(), interval '1 hour 1 second') m")
    line = rv.run("status").stdout.splitlines()[1]
    assert "99.9 %" in line, line


def test_a_role_without_usage_on_the_bookkeeping_is_told_the_two_grants_that_let_it_read_the_status(rv, add):
    add("erp", "t")
    role = f"nobody_{rv.target_url.rsplit('/', 1)[1]}"
    rv.target(f"create role {role} login password 'nobody-pw'")
    try:
        r = rv.run("status", env={"ROWVIOLI_TARGET_URL": rv.target_url.replace("postgres:harness-pw-7@",
                                                                                f"{role}:nobody-pw@")})
        assert r.returncode == 1 and r.stderr == (
            "permission denied for schema _rowvioli: a role reads the status with GRANT USAGE ON SCHEMA _rowvioli TO "
            "<its role>; GRANT SELECT ON _rowvioli.status TO <its role>\n"), r.stderr
    finally:
        rv.target(f"drop role {role}")


def test_a_role_that_may_only_read_the_status_view_gets_an_empty_kept(rv, add):
    add("erp", "t")
    role = f"viewer_{rv.target_url.rsplit('/', 1)[1]}"
    rv.target(f"create role {role} login password 'v'")
    try:
        rv.target(f"grant usage on schema _rowvioli to {role}")
        rv.target(f"grant select on _rowvioli.status to {role}")
        r = rv.run("status", env={"ROWVIOLI_TARGET_URL": rv.target_url.replace("postgres:harness-pw-7@", f"{role}:v@")})
        assert r.returncode == 0 and r.stderr == "" and "%" not in r.stdout and "erp" in r.stdout, r.stderr
    finally:
        rv.target(f"drop owned by {role}")
        rv.target(f"drop role {role}")


def test_a_reason_with_control_characters_is_printed_with_question_marks(rv, add):
    add("erp", "a", attempted_at="2026-01-01 00:00Z", attempts=1, reason="bad \033[2J value\r1")
    out = rv.run("status").stdout
    assert "bad ?[2J value?1" in out and "\033" not in out and "\r" not in out


def test_names_with_control_characters_are_printed_with_question_marks(rv, add):
    rv.target("insert into _rowvioli.sources (name, type) values (%s, 'postgres')", ["e\033rp"])
    add("e\033rp", "a\033[2J\rb\u202ec")  # applied by an older version, which let such names in
    out = rv.run("status").stdout
    assert "e?rp" in out and "a?[2J?b?c" in out and "raw_e?rp.a?[2J?b?c" in out, out
    assert "\033" not in out and "\r" not in out, repr(out)


def test_check_prints_exactly_the_tables_that_break_it_and_exits_1(rv, add):
    recent = datetime.now(timezone.utc) - timedelta(minutes=1)
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    add("erp", "ok", max_age="1d", loaded_at=recent, read_at=recent, attempted_at=recent, attempts=0)
    add("erp", "failed", attempted_at=recent, attempts=1, reason="zero rows")
    add("erp", "stale", loaded_at=old, read_at=old, attempted_at=old, attempts=0)  # due since 1h, nobody took it
    add("erp", "new")  # due now, which is within the grace time
    r = rv.run("status", "--check")
    assert r.returncode == 1 and r.stderr == "", r.stderr
    header, *lines = r.stdout.splitlines()
    assert header.split()[:2] == ["source", "table"]
    assert sorted(line.split()[1] for line in lines) == ["failed", "stale"]
    assert rv.run("status").returncode == 0  # on the same target


def test_check_prints_nothing_and_exits_0_when_all_is_well(rv, add):
    recent = datetime.now(timezone.utc) - timedelta(minutes=1)
    add("erp", "ok", max_age="1d", loaded_at=recent, read_at=recent, attempted_at=recent, attempts=0)
    r = rv.run("status", "--check")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_grace_moves_the_line_and_a_loading_table_does_not_break_the_check(rv, add):
    old = datetime.now(timezone.utc) - timedelta(minutes=40)  # due for 10 minutes, not late
    add("erp", "late", loaded_at=old, read_at=old, usual_run="14m 55s", attempted_at=old, attempts=0)
    assert rv.run("status", "--check", "--grace", "30m").returncode == 0
    assert rv.run("status", "--check", "--grace", "5m").returncode == 1
    [(source_id, id)] = rv.target("select source_id, id from _rowvioli.status")
    with psycopg.connect(rv.target_url, autocommit=True) as holder:
        holder.execute("select pg_advisory_lock(%s, %s)", [source_id, id])
        assert rv.run("status", "--check").returncode == 0


def test_check_takes_a_source_and_a_table_and_refuses_a_bad_grace(rv, add):
    add("erp", "a", attempted_at="2026-01-01 00:00Z", attempts=1, reason="x")
    add("crm", "b", attempted_at="2026-01-01 00:00Z", attempts=1, reason="x")
    out = rv.run("status", "--check", "crm").stdout.splitlines()
    assert [line.split()[1] for line in out[1:]] == ["b"]
    assert rv.run("status", "--check", "erp", "b").stdout == ""
    r = rv.run("status", "--check", "--grace", "soon")
    assert r.returncode != 0 and "--grace" in r.stderr and "Traceback" not in r.stderr


def test_check_with_a_name_of_no_table_exits_1_and_says_so(rv, add):
    add("erp", "a")
    for names in (["nosuch"], ["erp", "nosuch"]):
        r = rv.run("status", "--check", *names)
        assert r.returncode == 1 and r.stdout == "" and f"{' '.join(names)} names no enabled table" in r.stderr, r.stderr
    assert rv.run("status", "nosuch").returncode == 0  # plain status still answers 0


def test_grace_0s_counts_every_due_table_and_a_grace_the_target_cannot_hold_is_refused_at_the_argument(rv, add):
    add("erp", "new")  # due now, which no grace time is over
    assert rv.run("status", "--check", "--grace", "0s").returncode == 0
    old = datetime.now(timezone.utc) - timedelta(minutes=31)  # due for a minute, not late
    add("erp", "late", loaded_at=old, read_at=old, usual_run="14m 55s", attempted_at=old, attempts=0)
    assert rv.run("status", "--check").returncode == 0
    r = rv.run("status", "--check", "--grace", "0s")
    assert r.returncode == 1 and [line.split()[1] for line in r.stdout.splitlines()[1:]] == ["late"], r.stdout
    assert rv.run("status", "--check", "--grace", "999999d").returncode == 0
    r = rv.run("status", "--check", "--grace", "999999999999d")
    assert r.returncode == 2 and "--grace '999999999999d'" in r.stderr and "SQLSTATE" not in r.stderr, r.stderr


def test_grace_without_check_is_refused_and_the_help_gives_its_form(rv, add):
    r = rv.run("status", "--grace", "5m")
    assert r.returncode == 2 and "--grace needs --check" in r.stderr and "usage: rowvioli status" in r.stderr, r.stderr
    r = rv.run("status", "--check", "--grace", "soon")
    assert "usage: rowvioli status" in r.stderr, r.stderr
    assert re.search(r"--grace GRACE +with --check: .*whole number.*s, m, h or d", " ".join(
        rv.run("status", "--help").stdout.split())), rv.run("status", "--help").stdout


def test_check_with_an_unreachable_target_exits_1_with_the_message_on_stderr(rv, add):
    r = rv.run("status", "--check", env={"ROWVIOLI_TARGET_URL": "postgresql://x:y@127.0.0.1:1/postgres"})
    assert r.returncode == 1 and r.stdout == "" and r.stderr.strip() and "Traceback" not in r.stderr


def test_late_is_a_column_after_age_and_empty_while_the_promise_is_kept(rv, add):
    now = datetime.now(timezone.utc)
    add("erp", "kept", max_age="1h", loaded_at=now, read_at=now - timedelta(minutes=10), attempted_at=now, attempts=0)
    add("erp", "late", max_age="1h", loaded_at=now, read_at=now - timedelta(hours=3), attempted_at=now, attempts=0)
    out = rv.run("status").stdout.splitlines()
    cols = [m.start() for m in re.finditer(r"\S+", out[0])]
    got = {line.split()[1]: line for line in out[1:]}
    assert out[0].split()[4:6] == ["age", "late"]
    assert got["kept"][cols[5]:cols[6]].strip() == ""
    # 3h old, 1h allowed; the seconds the program takes to start under load are shown too
    assert re.fullmatch(r"2h( \d+s)?", got["late"][cols[5]:cols[6]].strip()), got["late"]


def test_the_last_column_shows_the_reason_else_the_progress_else_the_warning(rv, add):
    now = datetime.now(timezone.utc)
    slow = dict(loaded_at=now, read_at=now, usual_run="40m", attempted_at=now, attempts=0)
    add("erp", "slow", max_age="1h", **slow)
    add("erp", "failed", max_age="1h", **{**slow, "attempts": 1}, reason="zero rows")
    out = rv.run("status").stdout
    assert re.search(r"slow .* ok +runs usually take .*max_age 1h", out), out
    assert re.search(r"failed .* failed +zero rows", out), out
    [(source_id, id)] = rv.target("select source_id, id from _rowvioli.status where source_table = 'slow'")
    with psycopg.connect(rv.target_url, autocommit=True) as holder:
        holder.execute("select pg_advisory_lock(%s, %s)", [source_id, id])
        out = rv.run("status").stdout
    assert re.search(r"slow .* loading +runs usually take", out), out  # no progress: the warning stays


def test_check_prints_a_late_table_with_no_grace_time_and_status_still_exits_0(rv, add):
    now = datetime.now(timezone.utc)
    add("erp", "kept", max_age="1h", loaded_at=now, read_at=now, attempted_at=now, attempts=0)
    add("erp", "late", max_age="1h", loaded_at=now, read_at=now - timedelta(hours=2), attempted_at=now, attempts=0)
    [(source_id, id)] = rv.target("select source_id, id from _rowvioli.status where source_table = 'late'")
    with psycopg.connect(rv.target_url, autocommit=True) as holder:  # loading: the grace time does not apply
        holder.execute("select pg_advisory_lock(%s, %s)", [source_id, id])
        r = rv.run("status", "--check", "--grace", "999d")
        assert r.returncode == 1 and [l.split()[1] for l in r.stdout.splitlines()[1:]] == ["late"], r.stdout
        assert rv.run("status").returncode == 0
    assert "late" in " ".join(rv.run("status", "--help").stdout.split())


def test_ctrl_c_while_status_waits_for_the_target_ends_it_as_run_does_without_a_traceback(rv, add):
    # a review's: Ctrl+C in the wait of a minute ended in a KeyboardInterrupt traceback from work.ask
    import signal

    from conftest import until
    add("erp", "orders")
    with psycopg.connect(rv.target_url) as held:
        held.execute("lock table _rowvioli.tables in access exclusive mode")
        p = rv.start("status")
        until(lambda: rv.target("select count(*) from pg_stat_activity where datname = current_database() and "
                                "wait_event_type = 'Lock'")[0][0] == 1)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=30)
    assert (p.returncode, out, err) == (130, "", "stopped by Ctrl+C\n")
