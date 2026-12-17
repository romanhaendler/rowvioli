"""A run pins the settings of its session, whatever the database says (lock_timeout stays the role's), and does not run another role's functions."""
import pytest

from test_keyless import bag, erp, rerun  # noqa: F401  (fixtures)

HOSTILE = {"default_transaction_isolation": ("serializable", "read committed"),
           "lock_timeout": ("1ms", "1ms"), "idle_session_timeout": ("1s", "0"), "exit_on_error": ("on", "off"),
           "quote_all_identifiers": ("on", "off"), "standard_conforming_strings": ("off", "on"),
           "vacuum_cost_delay": ("50", "0"), "default_statistics_target": ("10000", "100"),
           "enable_tidscan": ("off", "on"), "enable_hashjoin": ("off", "on"), "enable_mergejoin": ("off", "on"),
           "search_path": ('"$user", public, pg_temp', "pg_catalog, pg_temp")}


def watch(bag):
    bag.target("create table seen (name text, value text)")
    bag.target("create function note() returns trigger language plpgsql as $$ begin "
               + "".join(f"insert into public.seen values ('{n}', current_setting('{n}'));" for n in HOSTILE)
               + " return null; end $$")
    bag.target("create trigger note after insert on raw_erp.bag for each row execute function note()")
    bag.source("insert into bag values (101, 'new')")


def test_a_run_pins_its_session_although_the_database_says_otherwise(bag):
    db = bag.target("select current_database()")[0][0]
    for name, (hostile, _) in HOSTILE.items():
        try:
            bag.target(f"alter database {db} set {name} = {hostile if name == 'search_path' else repr(hostile)}")
        except Exception as e:  # standard_conforming_strings = off is refused by Postgres 19
            if name != "standard_conforming_strings":
                raise
    watch(bag)
    assert rerun(bag)["status"] == "ok"
    seen = dict(bag.target("select name, value from public.seen"))
    assert seen == {name: pinned for name, (_, pinned) in HOSTILE.items()}


def test_another_roles_functions_and_tables_in_public_are_not_used_by_a_run(bag):
    bag.target("create function public.generate_series(integer, bigint) returns setof bigint language sql as "
               "$$ select 1::bigint $$")
    bag.target("create function public.col_description(oid, smallint) returns text language sql as "
               "$$ select 'decoy' $$")
    bag.target("create table public._diff (a int, b text); create table public._stage (a int, b text)")
    bag.target("create table public.called (x int)")
    bag.source("delete from bag where a <= 3; insert into bag values (101, 'new')")
    bag.target("alter database " + bag.target("select current_database()")[0][0] + ' set search_path = "$user", public, pg_temp')
    assert rerun(bag)["status"] == "ok"
    assert bag.target("select count(*) from raw_erp.bag") == [(98,)]
    assert bag.target("select count(*) from public._diff") == [(0,)]


def test_a_role_that_may_not_set_lc_messages_is_not_made_to_try_which_would_log_an_error_at_every_connection(rv):
    # a shakedown's: 1,010 lines of "permission denied to set parameter" in the server log of one session of work
    import os
    import subprocess
    db = rv.target("select current_database()")[0][0]
    role = f"plain_{db}"
    rv.run("init")
    rv.target(f"create role {role} login password 'w'; alter role {role} set lc_messages = 'en_US.utf8'; "
              f"grant usage on schema _rowvioli to {role}; grant select on _rowvioli.status to {role}")

    def denied():
        log = subprocess.run(["docker", "logs", os.environ["ROWVIOLI_TEST_SERVERS"].split(",")[1]],
                             capture_output=True, text=True).stderr
        return log.count('permission denied to set parameter "lc_messages"')
    try:
        before = denied()
        r = rv.run("status", env={"ROWVIOLI_TARGET_URL": rv.target_url.replace("postgres:harness-pw-7@", f"{role}:w@")})
        assert r.returncode == 0, r.stderr
        assert denied() == before
    finally:
        rv.target(f"drop owned by {role}; drop role {role}")
