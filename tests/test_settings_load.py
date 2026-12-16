"""A run under a target's or a source's settings it does not choose: the language of the server's messages, DateStyle
and TimeZone, the planner's costs, a role whose name needs quotes, transaction_timeout."""
import time

import adbc_driver_manager

from test_run import (ARRAYS, NAMED, apply, column_types, definition, erp, ok, rows,  # noqa: F401  (erp is a fixture)
                      run)
from rowvioli.reason import reason_line

UPDATE = "UNAUTHORIZED: [libpq] Failed to execute query 'UPDATE t SET x = $1': "


class Driver(adbc_driver_manager.Error):  # ADBC's error: the server's fields in details
    def __init__(self, text, state, primary, context=None):
        fields = {"PG_DIAG_SQLSTATE": state, "PG_DIAG_MESSAGE_PRIMARY": primary, "PG_DIAG_CONTEXT": context,
                  "PG_DIAG_SEVERITY_NONLOCALIZED": "ERROR"}
        super().__init__(text, status_code=adbc_driver_manager.AdbcStatusCode.IO,
                         details=[(k.encode(), v.encode()) for k, v in fields.items() if v])


def german(state, primary, context=None):
    return Driver(f"{UPDATE}FEHLER:  {primary}" + (f"\nCONTEXT:  {context}" if context else "") + f"\n. SQLSTATE: {state}",
                  state, primary, context)


def test_a_message_of_a_server_not_in_english_is_withheld_with_its_sqlstate_and_the_way_back():
    said = reason_line([], german("42501", "secret TOPSECRET", "PL/pgSQL-Funktion guard() Zeile 2 bei RAISE"),
                       "publishing")
    assert said == ("a statement raised an error (SQLSTATE 42501) in the target; its message may hold a row's values, "
                    "so it is left out here: the target's server log has it; the target's server writes its messages in "
                    "a language other than English, which rowvioli cannot read: ALTER ROLE <the worker's role> SET "
                    "lc_messages = 'C', by a superuser, brings the precise reasons back")
    # in English the same message is withheld by its frame, without the clause
    english = Driver(f"{UPDATE}ERROR:  secret TOPSECRET\nCONTEXT:  PL/pgSQL function guard() line 2 at RAISE", "42501",
                     "secret TOPSECRET", "PL/pgSQL function guard() line 2 at RAISE")
    assert reason_line([], english, "publishing").startswith("function guard() raised an error (SQLSTATE 42501)")
    # and a message that holds names alone is still shown
    shown = Driver(f"{UPDATE}ERROR:  permission denied for table t", "42501", "permission denied for table t")
    assert reason_line([], shown, "publishing") == "permission denied for table t"


def test_a_cancel_of_a_server_not_in_english_still_names_the_statement_timeout():
    said = reason_line([], german("57014", "storniere Anfrage wegen Zeitüberschreitung der Anfrage"),
                       "reading the source")
    assert "Anfrage" not in said
    assert said.startswith("a statement in the source was canceled (SQLSTATE 57014): the statement_timeout of the role "
                           "in the source ended it, or a cancel")
    assert "ALTER ROLE <its role> SET lc_messages = 'C'" in said


def test_a_transaction_timeout_is_told_by_its_sqlstate_in_any_language():
    for word in ("FATAL", "SCHWERWIEGEND"):
        e = Driver(f"IO: [libpq] Failed to fetch: {word}:  terminating connection due to transaction timeout", "25P04",
                   "terminating connection due to transaction timeout")
        e.details = [(k, b"FATAL" if k == b"PG_DIAG_SEVERITY_NONLOCALIZED" else v) for k, v in e.details]
        assert reason_line([], e, "reading the source") == (
            "terminating connection due to transaction timeout (SQLSTATE 25P04): the transaction_timeout of the role in "
            "the source ended it; to let a run take longer, ALTER ROLE <its role> IN DATABASE <its database> SET "
            "transaction_timeout = 0")


def database(rv):
    return rv.target("select current_database()")[0][0]


def test_pruning_under_a_datestyle_and_timezone_that_print_an_ambiguous_zone_keeps_what_ended_within_log_keep(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log_keep = "1d" }\n'))
    ok(erp)
    erp.target("update raw_erp.customers__log set _loaded_at = now() - interval '40 hours'")
    for no, hours in ((1, 12), (2, 30)):  # the first version of 1 ended 12 hours ago, of 2 30 hours ago
        erp.target("insert into raw_erp.customers__log (_run, _op, _loaded_at, customer_no, name, city) select _run, "
                   "'U', now() - make_interval(hours => %s), customer_no, name, city from raw_erp.customers__log "
                   "where customer_no = %s", [hours, no])
    erp.target("update _rowvioli.tables set pruned_at = null")
    # ::text writes CST for Asia/Shanghai under SQL, which reads back as US Central: 14 hours later
    erp.target(f"alter database {database(erp)} set datestyle = 'SQL, DMY'")
    erp.target(f"alter database {database(erp)} set timezone = 'Asia/Shanghai'")
    erp.source("insert into customers values (4, 'Dora', 'Ulm')")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert erp.target("select customer_no, _op from raw_erp.customers__log where customer_no in (1, 2) "
                      "order by 1, _loaded_at") == [(1, "I"), (1, "U"), (2, "U")]


def test_a_table_without_a_key_deletes_its_copies_by_place_whatever_the_databases_planner_costs(erp):
    erp.source("create table bag (a int, b text); insert into bag select i, 'v' || i from generate_series(1, 40000) i")
    apply(erp, definition(erp, '"public.bag" = {}\n'))
    ok(erp)
    erp.target(f"alter database {database(erp)} set random_page_cost = 10000")
    erp.target(f"alter database {database(erp)} set enable_tidscan = off")
    erp.source("delete from bag where a % 4 = 0")
    erp.target("update _rowvioli.tables set requested_at = now()")
    began = time.monotonic()
    code, answer = run(erp, "erp")
    assert (code, answer["tables"]["raw_erp.bag"]["deleted"]) == (0, 10000)
    assert time.monotonic() - began < 5  # a seq scan of the mirror per copy: 10 s and more


def test_a_worker_role_whose_name_needs_quotes_changes_the_columns(erp):
    role = f"Etl User {database(erp)}"
    try:
        erp.target(f"""create role "{role}" superuser login password 'w'""")
        env = {"ROWVIOLI_TARGET_URL": erp.target_url.replace("postgres:harness-pw-7@",
                                                             f"{role.replace(' ', '%20')}:w@")}
        assert erp.run("run", env=env).returncode == 0
        erp.source("alter table customers add column phone text")
        erp.target("update _rowvioli.tables set requested_at = now()")
        r = erp.run("run", env=env)
        assert r.returncode == 0, r.stdout
    finally:
        erp.target(f"""drop owned by "{role}" cascade; drop role "{role}" """)


def test_types_read_as_text_arrive_alike_whatever_the_settings_of_source_and_target(erp):
    erp.source("create type mood as enum ('sad', 'ok'); create domain whole as int")
    columns = {**{c: t for c, (t, *_) in ARRAYS.items()}, **{c: t for c, (t, _, _) in NAMED.items()},
               "s_ts": "timestamp", "s_tz": "timestamptz", "s_n": "numeric", "s_m": "money"}
    erp.source(f"create table mixed (id int primary key, {', '.join(f'{c} {t}' for c, t in columns.items())})")
    erp.source("insert into mixed (id) values (1), (2)")
    for c, (t, one, two, _) in ARRAYS.items():
        erp.source(f"update mixed set {c} = case id when 1 then array[[%s, %s], [%s, null]]::{t} "
                   f"else ('[0:1]=' || array[%s, %s]::{t}::text)::{t} end", [one, two, two, one, two])
    for c, (t, one, two) in NAMED.items():
        erp.source(f"update mixed set {c} = case id when 1 then %s::{t} else %s::{t} end", [one, two])
    erp.source("update mixed set s_ts = 'infinity', s_tz = '1800-01-01 00:00+00', s_n = 'NaN', s_m = 12.5 where id = 1;"
               "update mixed set s_ts = '0044-03-15 12:00 BC', s_tz = 'infinity', s_n = 1.50, s_m = -3 where id = 2")
    hostile = {erp.source: ["datestyle = 'SQL, DMY'", "intervalstyle = 'sql_standard'", "timezone = 'America/St_Johns'",
                            "bytea_output = 'escape'", "extra_float_digits = 0"],
               erp.target: ["datestyle = 'German, DMY'", "intervalstyle = 'iso_8601'", "timezone = 'Asia/Kolkata'",
                            "extra_float_digits = -15", "bytea_output = 'escape'"]}
    for query, settings in hostile.items():
        for setting in settings:
            query(f"alter database {query('select current_database()')[0][0]} set {setting}")
    apply(erp, definition(erp, '"public.mixed" = { key = ["id"] }\n'))
    ok(erp)
    assert run(erp, "erp")[1]["tables"]["raw_erp.mixed"] == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
    for query in hostile:
        query(f"alter database {query('select current_database()')[0][0]} reset all")
    cast = {"js": "::jsonb[]", "m": "::numeric[]", "o": "::bigint[]", "s_m": "::numeric"}
    assert rows(erp.target, f"select id, {', '.join(f'{c}::text' for c in columns)} from raw_erp.mixed") == rows(
        erp.source, f"select id, {', '.join(f'{c}{cast.get(c, str())}::text' for c in columns)} from mixed")
    assert ("s_m", "numeric") in column_types(erp, "raw_erp.mixed")
