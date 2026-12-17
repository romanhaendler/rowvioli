"""`rowvioli apply`: the definition written into the target (spec tests 1-4, 18 first part, 20)."""
import os
import shutil
import zoneinfo
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

ERP = """
[erp]
type = "postgres"
max_age = "1h"
parallel = 4

[erp.connection]
url = "postgresql://reader:$ERP_PASSWORD@nowhere.invalid:1/erp"

[erp.tables]
"dbo.Customers" = { key = ["customer_no"] }
"dbo.Orders"    = { key = ["order_no"], max_age = "5m" }
"dbo.Notes"     = {}
"""
ENV = {"ERP_PASSWORD": "s3cret-pw"}


@pytest.fixture
def ready(rv):
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    return rv


def apply(rv, files, env=ENV):
    rv.definition(files)
    return rv.run("apply", "sources", env=env)


def tables(rv):
    return rv.target("""select t.id, t.source, source_table, target_schema, target_table, key, max_age, log,
                               max_delete_share, max_seconds, options, t.enabled, loaded_at, attempted_at, attempts, requested_at, reason,
                               read_at, usual_run
                          from _rowvioli.tables t order by source_table""")


def test_apply_writes_sources_and_tables_and_new_tables_are_due_at_once(ready):
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode == 0, r.stderr
    assert ready.target("select name, type, parallel, enabled from _rowvioli.sources") == [
        ("erp", "postgres", 4, True)]
    assert ready.target("select distinct target_schema from _rowvioli.tables") == [("raw_erp",)]
    assert ready.target("select s.source_table, s.target_table, t.key, s.max_age, s.status, s.due_at <= now() "
                        "from _rowvioli.status s join _rowvioli.tables t using (id) order by 1") == [
        ("dbo.Customers", "raw_erp.customers", ["customer_no"], timedelta(hours=1), "new", True),
        ("dbo.Notes", "raw_erp.notes", None, timedelta(hours=1), "new", True),
        ("dbo.Orders", "raw_erp.orders", ["order_no"], timedelta(minutes=5), "new", True)]


def test_apply_twice_gives_the_same_rows_and_keeps_what_the_workers_experienced(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    ready.target("""update _rowvioli.tables set loaded_at = '2026-01-01 00:00Z', attempted_at = '2026-01-01 00:05Z',
                           attempts = 2, requested_at = '2026-01-01 00:06Z', reason = 'zero rows',
                           read_at = '2025-12-31 23:59Z', usual_run = '1 minute'""")
    sources = "select id, name, type, parallel, options, key_id, enabled from _rowvioli.sources"
    before = tables(ready), ready.target(sources)
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode == 0, r.stderr
    assert (tables(ready), ready.target(sources)) == before


def everything(rv):
    return tables(rv), rv.target("select * from _rowvioli.sources order by id")


def test_apply_with_a_missing_variable_fails_and_changes_nothing(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    before = everything(ready)
    changed = ERP.replace('max_age = "1h"', 'max_age = "2h"') + '"dbo.Items" = { key = ["item_no"] }\n'
    r = apply(ready, {"erp.toml": changed, "crm.toml": CRM}, env={})
    assert r.returncode != 0 and "variable ERP_PASSWORD is not set" in r.stderr
    assert "Traceback" not in r.stderr
    assert everything(ready) == before


CRM = """
[crm]
type = "postgres"
max_age = "1d"
[crm.connection]
url = "postgresql://crm@nowhere.invalid/crm"
[crm.tables]
"public.contacts" = { key = ["id"] }
"""


def test_apply_fills_a_placeholder_nested_in_the_connection(ready):
    nested = ERP.replace('1/erp"', '1/erp"\nssl = { cert = ["$ERP_CERT"] }')
    r = apply(ready, {"erp.toml": nested})
    assert r.returncode != 0 and "ERP_CERT" in r.stderr
    assert apply(ready, {"erp.toml": nested}, env={**ENV, "ERP_CERT": "c"}).returncode == 0


def test_apply_fails_when_two_tables_of_a_source_get_the_same_target_table(ready):
    twice = ERP + '"sales.CUSTOMERS" = { key = ["id"] }\n'
    r = apply(ready, {"erp.toml": twice})
    assert r.returncode != 0
    assert "erp: dbo.Customers" in r.stderr and "erp: sales.CUSTOMERS" in r.stderr and "target_table" in r.stderr
    assert ready.target("select count(*) from _rowvioli.tables") == [(0,)]


@pytest.mark.parametrize("other, name", [('"dbo.notes__log" = {}', "dbo.notes__log"),
                                         ('"dbo.x" = { target_table = "notes__history" }', "dbo.x")])
def test_apply_fails_when_a_table_takes_the_log_or_history_name_of_another_and_names_both(ready, other, name):
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n' + other)})
    assert r.returncode != 0 and "erp: dbo.Notes" in r.stderr and f"erp: {name}" in r.stderr
    assert "target_table" in r.stderr


def test_a_removed_table_is_disabled_and_nothing_is_deleted(ready):
    assert apply(ready, {"erp.toml": ERP, "crm.toml": CRM}).returncode == 0
    ready.target("create schema raw_erp; create table raw_erp.notes (x int); insert into raw_erp.notes values (1)")
    (ready.dir / "sources" / "crm.toml").unlink()
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', "")})
    assert r.returncode == 0, r.stderr
    assert ready.target("select source_table, enabled from _rowvioli.tables order by 1") == [
        ("dbo.Customers", True), ("dbo.Notes", False), ("dbo.Orders", True), ("public.contacts", False)]
    assert ready.target("select name, enabled from _rowvioli.sources order by 1") == [("crm", False), ("erp", True)]
    assert ready.target("select source_table from _rowvioli.status order by 1") == [("dbo.Customers",), ("dbo.Orders",)]
    assert ready.target("select * from raw_erp.notes") == [(1,)]


def test_apply_says_what_it_disables_and_nothing_when_nothing_left(ready):
    assert apply(ready, {"erp.toml": ERP, "crm.toml": CRM}).returncode == 0
    (ready.dir / "sources" / "crm.toml").unlink()
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', "")})
    assert r.stdout.splitlines() == ["disabled, since no longer in the definition: 1 sources (crm) and 2 tables "
                                     "(crm: public.contacts, erp: dbo.Notes)", "applied 1 sources with 2 tables"]
    assert apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', "")}).stdout == "applied 1 sources with 2 tables\n"
    assert check(ready, {"erp.toml": ERP}).stdout == "the definition is valid\n"  # --check says nothing new


def test_a_table_that_comes_back_is_enabled_again_and_keeps_its_id(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    id = ready.target("select id from _rowvioli.tables where source_table = 'dbo.Notes'")
    assert apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', "")}).returncode == 0
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    assert ready.target("select id from _rowvioli.status where source_table = 'dbo.Notes'") == id


def test_a_shortened_max_age_changes_due_at_without_a_run(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    ready.target("update _rowvioli.tables set loaded_at = '2026-01-01 00:00Z', attempted_at = '2026-01-01 00:00Z', "
                 "read_at = '2026-01-01 00:00Z'")
    due = "select due_at - read_at from _rowvioli.status where source_table = 'dbo.Customers'"
    assert ready.target(due) == [(timedelta(minutes=59, seconds=50),)]  # ten seconds for a worker to take it
    assert apply(ready, {"erp.toml": ERP.replace('max_age = "1h"', 'max_age = "1m"')}).returncode == 0
    assert ready.target(due) == [(timedelta(seconds=50),)]


def test_the_stored_connection_and_the_output_do_not_contain_the_password(ready):
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode == 0, r.stderr
    [(blob,)] = ready.target("select connection from _rowvioli.sources where name = 'erp'")
    assert blob and b"s3cret-pw" not in blob and b"nowhere.invalid" not in blob
    assert "s3cret-pw" not in r.stdout + r.stderr


def test_apply_needs_no_source_and_no_driver_for_it(ready):
    # the address does not resolve and no connector of this type exists
    r = apply(ready, {"erp.toml": ERP.replace('type = "postgres"', 'type = "nosuch"')})
    assert r.returncode == 0, r.stderr
    assert ready.target("select type from _rowvioli.sources") == [("nosuch",)]


def test_dollar_dollar_is_a_literal_dollar_and_needs_no_variable(ready):
    r = apply(ready, {"erp.toml": ERP.replace("$ERP_PASSWORD", "pa$$word")}, env={})
    assert r.returncode == 0, r.stderr


def test_apply_without_the_public_key_fails_and_changes_nothing(ready):
    (ready.dir / "worker.pub").unlink()
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode != 0 and "`rowvioli key new` creates it, or pass --key <file>" in r.stderr, r.stderr
    assert ready.target("select count(*) from _rowvioli.sources") == [(0,)]


def test_apply_against_a_target_without_init_says_to_run_init_first(rv):
    assert rv.run("key", "new").returncode == 0
    r = apply(rv, {"erp.toml": ERP})
    assert r.returncode != 0 and "rowvioli init" in r.stderr
    assert rv.target("select count(*) from pg_namespace where nspname = '_rowvioli'") == [(0,)]


def test_two_sources_may_share_a_target_schema_when_no_table_name_meets(ready):
    crm = CRM.replace('max_age = "1d"', 'max_age = "1d"\ntarget_schema = "raw_erp"')
    r = apply(ready, {"erp.toml": ERP, "crm.toml": crm})
    assert r.returncode == 0, r.stderr
    assert ready.target("select distinct target_schema from _rowvioli.tables") == [("raw_erp",)]


def test_apply_fails_when_two_sources_get_the_same_target_name_and_names_both_and_the_way_out(ready):
    crm = CRM.replace('max_age = "1d"', 'max_age = "1d"\ntarget_schema = "raw_erp"').replace(
        "public.contacts", "dbo.Customers")
    r = apply(ready, {"erp.toml": ERP, "crm.toml": crm})
    assert r.returncode != 0 and "erp: dbo.Customers" in r.stderr and "crm: dbo.Customers" in r.stderr
    assert "target_table" in r.stderr
    assert ready.target("select count(*) from _rowvioli.sources") == [(0,)]


def test_a_table_that_left_the_definition_holds_no_name(ready):
    assert apply(ready, {"erp.toml": ERP, "crm.toml": CRM}).returncode == 0
    (ready.dir / "sources" / "crm.toml").unlink()
    assert apply(ready, {"erp.toml": ERP}).returncode == 0  # crm is disabled now, raw_crm is free
    sales = CRM.replace("[crm", "[sales").replace('max_age = "1d"', 'max_age = "1d"\ntarget_schema = "raw_crm"')
    assert apply(ready, {"erp.toml": ERP, "sales.toml": sales}).returncode == 0
    assert check(ready, {"erp.toml": ERP, "sales.toml": sales}).returncode == 0


def test_apply_says_a_changed_target_name_and_nothing_when_nothing_changes(ready):
    assert apply(ready, {"erp.toml": ERP}).stdout == "applied 1 sources with 3 tables\n"
    again = apply(ready, {"erp.toml": ERP})
    assert again.stdout == "applied 1 sources with 3 tables\n"
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', '"dbo.Notes" = { target_table = "memos" }')})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == 2 and "erp: dbo.Notes" in lines[0]
    assert "raw_erp.notes" in lines[0] and "raw_erp.memos" in lines[0]
    assert "stay where they are" in lines[0]


def test_target_table_and_target_schema_at_a_table_are_stored(ready):
    tables_ = ERP.replace('"dbo.Notes"     = {}', '"dbo.Notes" = { target_table = "memos", target_schema = "raw_x" }')
    assert apply(ready, {"erp.toml": tables_}).returncode == 0
    assert ready.target("select target_schema, target_table from _rowvioli.tables where source_table = 'dbo.Notes'"
                        ) == [("raw_x", "memos")]
    assert ready.target("select target_table from _rowvioli.status where source_table = 'dbo.Notes'") == [
        ("raw_x.memos",)]


def test_meta_holds_the_hash_of_the_definition_and_a_changed_definition_changes_it(ready):
    definition = "select definition from _rowvioli.meta"
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    [(first,)] = ready.target(definition)
    assert first
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    assert ready.target(definition) == [(first,)]
    assert apply(ready, {"erp.toml": ERP.replace('max_age = "1h"', 'max_age = "2h"')}).returncode == 0
    assert ready.target(definition) != [(first,)]


def test_a_table_overrides_the_source_settings_and_other_keys_reach_the_connector_as_options(ready):
    erp = ERP.replace('parallel = 4', 'parallel = 4\nlog = false\nmax_seconds = 60\nschema_hint = "dbo"').replace(
        '"dbo.Notes"     = {}', '"dbo.Notes"     = { log = true, max_delete_share = 0.9, max_seconds = 5, sheet = "A" }')
    r = apply(ready, {"erp.toml": erp})
    assert r.returncode == 0, r.stderr
    assert ready.target("select options from _rowvioli.sources") == [({"schema_hint": "dbo"},)]
    assert ready.target("select source_table, log, max_delete_share, max_seconds, options from _rowvioli.tables "
                        "order by 1") == [("dbo.Customers", False, Decimal("0.5"), 60, {}),
                                          ("dbo.Notes", True, Decimal("0.9"), 5, {"sheet": "A"}),
                                          ("dbo.Orders", False, Decimal("0.5"), 60, {})]


LOAD_TIMES = ERP.replace("parallel = 4", 'parallel = 4\nat = ["06:00", "14:00"]\ntimezone = "Europe/Berlin"')


def test_apply_stores_the_load_times_and_the_time_zone_of_the_source_or_the_tables_own(ready):
    erp = LOAD_TIMES.replace('max_age = "5m" }', 'at = ["23:59"], timezone = "America/New_York" }').replace(
        '"dbo.Notes"     = {}', '"dbo.Notes"     = { at = [] }')
    r = apply(ready, {"erp.toml": erp})
    assert r.returncode == 0, r.stderr
    assert ready.target("select source_table, at::text[], timezone, options from _rowvioli.tables order by 1") == [
        ("dbo.Customers", ["06:00:00", "14:00:00"], "Europe/Berlin", {}),
        ("dbo.Notes", [], "Europe/Berlin", {}),
        ("dbo.Orders", ["23:59:00"], "America/New_York", {})]
    assert ready.target("select options from _rowvioli.sources") == [({},)]


def test_changed_load_times_change_due_at_without_a_run_and_leave_what_the_workers_experienced(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    ready.target("""update _rowvioli.tables set loaded_at = '2026-01-01 00:00Z', attempted_at = '2026-01-01 00:00Z',
                           read_at = '2026-01-01 00:00Z', attempts = 0, requested_at = '2025-12-31 00:00Z'""")
    facts = "select loaded_at, attempted_at, read_at, attempts, requested_at from _rowvioli.tables order by id"
    due = "select due_at - read_at from _rowvioli.status where source_table = 'dbo.Customers'"
    before = ready.target(facts)
    assert ready.target(due) == [(timedelta(minutes=59, seconds=50),)]
    # 01:30 in Berlin is 00:30 UTC in winter
    late = ERP.replace("parallel = 4", 'parallel = 4\nat = ["01:30", "01:45"]\ntimezone = "Europe/Berlin"')
    assert apply(ready, {"erp.toml": late}).returncode == 0
    assert ready.target(due) == [(timedelta(minutes=30),)]
    assert apply(ready, {"erp.toml": late.replace("01:30", "01:40")}).returncode == 0
    assert ready.target(due) == [(timedelta(minutes=40),)]
    assert apply(ready, {"erp.toml": late.replace("Europe/Berlin", "Europe/London")}).returncode == 0
    assert ready.target(due) == [(timedelta(minutes=59, seconds=50),)]  # 01:30 in London is after the maximum age
    assert ready.target(facts) == before


def test_apply_with_a_time_zone_the_target_does_not_know_names_it_and_changes_nothing(ready, tmp_path):
    assert apply(ready, {"erp.toml": LOAD_TIMES}).returncode == 0
    before = everything(ready)
    # a zone this program's machine knows and the target's Postgres does not
    utc = next(p / "UTC" for p in map(Path, zoneinfo.TZPATH) if (p / "UTC").is_file())
    (tmp_path / "Mars").mkdir()
    shutil.copy(utc, tmp_path / "Mars" / "Phobos")
    changed = LOAD_TIMES.replace("Europe/Berlin", "Mars/Phobos").replace('max_age = "1h"', 'max_age = "2h"')
    r = apply(ready, {"erp.toml": changed}, env={**ENV, "PYTHONTZPATH": str(tmp_path)})
    assert r.returncode != 0 and "Mars/Phobos" in r.stderr, r.stderr
    assert "Traceback" not in r.stderr and "SQLSTATE" not in r.stderr and "\n" not in r.stderr.strip(), r.stderr
    assert "[libpq]" not in r.stderr, r.stderr
    assert everything(ready) == before


NO_TARGET = {"ROWVIOLI_TARGET_URL": "postgresql://nobody@nowhere.invalid:1/none"}


def check(rv, files):
    rv.definition(files)
    return rv.run("apply", "--check", "sources", env=NO_TARGET)


def test_check_passes_a_valid_definition_without_a_target_a_key_or_the_variables(rv):
    r = check(rv, {"erp.toml": ERP.replace("$ERP_PASSWORD", "$ERP_PASSWORD$$"), "crm.toml": CRM})
    assert r.returncode == 0, r.stderr


def test_check_passes_load_times_a_time_zone_without_them_and_a_source_whose_tables_all_bring_the_zone(rv):
    r = check(rv, {"erp.toml": LOAD_TIMES.replace('"dbo.Notes"     = {}', '"dbo.Notes"     = { at = [] }'),
                   "crm.toml": CRM.replace('"1d"', '"1d"\ntimezone = "UTC"')})
    assert r.returncode == 0, r.stderr
    no_source_zone = ERP.replace("parallel = 4", 'parallel = 4\nat = ["00:00", "23:59"]').replace(
        "{}", "{ at = [] }").replace(" }", ', timezone = "Asia/Kolkata" }')
    r = check(rv, {"erp.toml": no_source_zone})
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("old, new, says", [
    ('"dbo.Notes"     = {}', '"dbo.Notes"     = {', "erp.toml"),               # syntax
    ('type = "postgres"', "", "type"),                                          # required setting missing
    ('max_age = "1h"', "", "max_age"),
    ('max_age = "1h"', 'max_age = "1 hour"', "max_age"),                        # unit
    ('max_age = "1h"', 'max_age = "90"', "max_age"),
    ('max_age = "5m"', 'max_age = "5w"', "5w"),
    ("parallel = 4", 'parallel = "4"', "parallel"),                             # kind of value
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { log = "no" }', "log"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { key = "id" }', "key"),            # keys
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { key = [] }', "key"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { key = [""] }', "key must be a list of column names"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { log = 1 }', "log must be true or false"),   # bool is not int, nor int bool
    ("parallel = 4", "parallel = true", "parallel must be a whole number"),
    ("parallel = 4", 'parallel = 4\nkey = ["id"]', "erp: key belongs to a table"),  # a setting at the wrong level
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { parallel = 1 }', "dbo.Notes: parallel belongs to the source"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n"sales.NOTES" = {}', "notes"),  # duplicate target table
    ('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n"dbo.notes__log" = {}', "notes__log"),  # the change log of another
    ('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n"dbo.x" = { target_table = "notes__history" }', "notes__history"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n"sales.NOTES" = { target_table = "notes" }', "target_table"),
    ('"dbo.Notes"     = {}', f'"dbo.{"n" * 55}" = {{}}', "longer than 54 bytes"),      # Postgres would cut it
    ('"dbo.Notes"     = {}', f'"dbo.Notes" = {{ target_table = "{"n" * 55}" }}', "longer than 54 bytes"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { target_table = "" }', "empty"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { target_schema = "" }', "empty"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { target_schema = "_rowvioli" }', "_rowvioli"),
    ("parallel = 4", 'parallel = 4\ntarget_schema = "_rowvioli"', "_rowvioli"),
    *[("parallel = 4", f'parallel = 4\ntarget_schema = "{schema}"', f"target_schema {schema} is a schema of Postgres "
       "itself: the schemas pg_* and information_schema are its own") for schema in
      ("pg_catalog", "information_schema", "pg_toast", "pg_temp", "pg_mine")],  # its own: Postgres refuses pg_*
    ("parallel = 4", 'parallel = 4\ntarget_table = "x"', "erp: target_table belongs to a table"),
    ('"dbo.Notes"     = {}', f'"dbo.Notes" = {{ target_schema = "{"s" * 64}" }}', "longer than 63 bytes"),
    ("parallel = 4", f'parallel = 4\ntarget_schema = "{"s" * 64}"', "longer than 63 bytes"),
    ("$ERP_PASSWORD", "$erp_password", "$"),                                    # malformed placeholder
    ("$ERP_PASSWORD", "pa$", "$"),
    ('1/erp"', '1/erp"\nssl = { cert = ["pa$"] }', "connection.ssl"),           # also nested in the connection
    ('[erp.connection]\nurl = "postgresql://reader:$ERP_PASSWORD@nowhere.invalid:1/erp"\n', "", "connection"),
    ('[erp.tables]', "[erp.other]", "tables"),
    ('max_age = "1h"', 'max_age = "0m"', "max_age"),                           # an interval of nothing
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { max_age = "0h" }', "max_age"),
    ("parallel = 4", "parallel = 0", "parallel"),                               # ranges
    ("parallel = 4", "parallel = 4\nmax_delete_share = 1.5", "max_delete_share"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { max_delete_share = -0.1 }', "max_delete_share"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { max_seconds = 0 }', "max_seconds"),
    ("parallel = 4", 'parallel = 4\nat = "14:00"\ntimezone = "Europe/Berlin"', "erp: at "),  # load times
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = "14:00", timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["14"], timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["6:00"], timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["14:00:00"], timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = [14:00:00], timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["14:60"], timezone = "Europe/Berlin" }', "dbo.Notes: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["06:00", "24:00"], timezone = "Europe/Berlin" }', "dbo.Notes: at '24:00'"),
    ("parallel = 4", 'parallel = 4\nat = ["25:00"]\ntimezone = "Europe/Berlin"', "erp: at "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["14:00"] }', "dbo.Notes: at needs a timezone"),
    ("parallel = 4", 'parallel = 4\nat = ["14:00"]', "dbo.Customers: at needs a timezone"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { at = ["14:00"], timezone = "Europe/Bonn" }', "dbo.Notes: timezone "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { timezone = "" }', "dbo.Notes: timezone "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { timezone = "../x" }', "dbo.Notes: timezone "),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { timezone = "Europe" }', "dbo.Notes: timezone "),
    ("parallel = 4", 'parallel = 4\ntimezone = "Mars/Phobos"', "erp: timezone "),
    ('max_age = "1h"', 'max_age = "1000000d"', "erp: max_age '1000000d' is too long: at most 6 digits"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { max_age = "1000000d" }', "dbo.Notes: max_age '1000000d' is too long"),
    ("parallel = 4", 'parallel = 4\nlog_keep = "1000000d"', "dbo.Customers: log_keep '1000000d' is too long"),
    ('key = ["customer_no"]', 'key = ["customer_no", "customer_no"]', "dbo.Customers: key must name each column once"),
])
def test_check_fails_each_invalid_definition_without_a_target_or_the_variables(rv, old, new, says):
    assert old in ERP
    r = check(rv, {"erp.toml": ERP.replace(old, new), "crm.toml": CRM})
    assert r.returncode != 0 and says in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


@pytest.mark.parametrize("old, new, setting, shown", [
    ("[erp", '["e\\u001bp"', "source name", r"e\x1bp"),
    ('"dbo.Notes"     = {}', '"dbo.No\\u001btes" = {}', "source table", r"dbo.No\x1btes"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { key = ["i\\u0085d"] }', "key", r"i\x85d"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { target_table = "a\\u001b[2J\\nB" }', "target_table", r"a\x1b[2J\x0aB"),
    ('"dbo.Notes"     = {}', '"dbo.Notes" = { target_schema = "s\\u007f" }', "target_schema", r"s\x7f"),
    ("parallel = 4", 'parallel = 4\ntarget_schema = "s\\u2028x"', "target_schema", r"s\u2028x"),
    ('type = "postgres"', 'type = "pos\\u202egres"', "type", r"pos\u202egres"),
])
def test_a_control_character_in_a_name_of_the_definition_fails_apply_check_and_list(ready, old, new, setting, shown):
    ready.definition({"erp.toml": ERP.replace(old, new)})
    for args in (("apply", "sources"), ("apply", "--check", "sources"), ("list", "erp", "--definition", "sources")):
        r = ready.run(*args, env=ENV)
        assert r.returncode != 0 and "erp.toml" in r.stderr and setting in r.stderr and shown in r.stderr, (args, r.stderr)
        assert "Traceback" not in r.stderr and "\033" not in r.stderr and "\n" not in r.stderr.strip()


def test_apply_init_creates_the_schema_on_a_fresh_target_and_applies(rv):
    assert rv.run("key", "new").returncode == 0
    rv.definition({"erp.toml": ERP})
    r = rv.run("apply", "--init", "sources", env=ENV)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["the schema _rowvioli is ready in the target", "applied 1 sources with 3 tables"]
    assert rv.target("select count(*) from _rowvioli.tables") == [(3,)]


def test_apply_init_on_an_existing_schema_prints_only_applied_and_keeps_the_rows(ready):
    rv = ready
    rv.definition({"erp.toml": ERP})
    assert rv.run("apply", "--init", "sources", env=ENV).returncode == 0
    r = rv.run("apply", "--init", "sources", env=ENV)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["applied 1 sources with 3 tables"]
    assert rv.target("select count(*) from _rowvioli.tables") == [(3,)]


def test_apply_without_init_on_a_fresh_target_names_init(rv):
    assert rv.run("key", "new").returncode == 0
    rv.definition({"erp.toml": ERP})
    r = rv.run("apply", "sources", env=ENV)
    assert r.returncode != 0
    assert "rowvioli init" in r.stderr


def test_apply_init_with_a_broken_definition_creates_no_schema(rv):
    assert rv.run("key", "new").returncode == 0
    rv.definition({"erp.toml": ERP.replace('max_age = "1h"', 'max_age = "soon"')})
    r = rv.run("apply", "--init", "sources", env=ENV)
    assert r.returncode != 0
    assert rv.target("select to_regclass('_rowvioli.meta') is null") == [(True,)]


def test_a_refusal_of_the_target_is_printed_with_question_marks_for_control_characters(ready):
    ready.target("""create function refuse() returns trigger language plpgsql
                    as $$ begin raise exception E'refused \\033[2J here\\rnow'; end $$""")
    ready.target("create trigger refuse before insert on _rowvioli.sources for each row execute function refuse()")
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode == 1 and "refused ?[2J here?now" in r.stderr, repr(r.stderr)
    assert "\033" not in r.stderr and "\r" not in r.stderr, repr(r.stderr)


def test_an_old_target_name_with_a_control_character_is_said_with_a_question_mark(ready):
    assert apply(ready, {"erp.toml": ERP}).returncode == 0
    # applied by an older version, which let such names in; the definition's own names are refused
    ready.target("update _rowvioli.tables set target_table = %s where source_table = 'dbo.Notes'", ["n\033[2Jotes"])
    r = apply(ready, {"erp.toml": ERP})
    assert r.returncode == 0 and "raw_erp.n?[2Jotes" in r.stdout and "\033" not in r.stdout, repr(r.stdout)


def test_a_name_with_an_umlaut_arrives_right_whatever_the_encoding_of_the_platform(ready):
    """The files are UTF-8, as TOML is: `read_text` read them in the locale's encoding (Latin-1: `kÃ¼nde`)."""
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', '"public.künde" = {}')},
              env={**ENV, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "en_US.ISO8859-1"})
    assert r.returncode == 0, r.stderr
    assert ready.target("select source_table, target_table from _rowvioli.tables where source_table like '%nde'") \
        == [("public.künde", "künde")]


def test_a_file_that_is_not_utf8_fails_apply_with_a_message(rv):
    rv.definition({"erp.toml": ERP})
    (rv.dir / "sources" / "erp.toml").write_bytes(ERP.replace('"dbo.Notes"', '"dbo.K\xfcnde"').encode("latin-1"))
    r = rv.run("apply", "--check", "sources", env=NO_TARGET)
    assert r.returncode == 1, r.stderr
    assert r.stderr.strip() == "erp.toml: cannot be read: it is not UTF-8; save it as UTF-8", r.stderr


@pytest.mark.parametrize("named", ["team", "team/crm.toml", "team/x.toml", "team/.#y.toml"])
def test_a_folder_a_file_or_a_link_that_cannot_be_read_stops_apply_and_names_it(ready, named):
    ready.definition({"erp.toml": ERP})
    sub = ready.dir / "sources" / "team"
    sub.mkdir()
    (sub / "crm.toml").write_text(CRM)
    assert ready.run("apply", "sources", env=ENV).returncode == 0
    before = tables(ready)
    if named in ("team", "team/crm.toml"):
        if os.geteuid() == 0:
            pytest.skip("root reads what is not readable")
        (ready.dir / "sources" / named).chmod(0)
    elif named == "team/x.toml":
        (sub / "x.toml").mkdir()
    else:
        (sub / ".#y.toml").symlink_to("nowhere.toml")
    try:
        for args in (("apply", "--check", "sources"), ("apply", "sources")):
            r = ready.run(*args, env=ENV)
            assert r.returncode == 1 and named in r.stderr and "Traceback" not in r.stderr, (args, r.stderr)
            # a folder with no .toml in it too, such as a volume's lost+found, which skipping cannot tell
            assert r.stderr.endswith(": cannot be read: Permission denied; make it readable, or keep the definition "
                                     "in a folder of its own, since every folder below it is read\n") == (
                named == "team"), r.stderr
            assert tables(ready) == before
    finally:
        (sub).chmod(0o755), (sub / "crm.toml").chmod(0o644)


def test_a_link_to_a_folder_is_not_followed(ready):
    ready.definition({"erp.toml": ERP})
    (ready.dir / "elsewhere").mkdir()
    (ready.dir / "elsewhere" / "crm.toml").write_text(CRM)
    (ready.dir / "sources" / "team").symlink_to(ready.dir / "elsewhere")
    assert ready.run("apply", "sources", env=ENV).returncode == 0
    assert {r[2] for r in tables(ready)} == {"dbo.Customers", "dbo.Orders", "dbo.Notes"}


def test_a_date_in_the_connection_is_sealed_as_text(ready):
    r = apply(ready, {"erp.toml": ERP.replace('"dbo.Notes"     = {}', '"dbo.Notes" = {}\n[erp.connection.extra]\nsince = 2026-01-02')})
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr
