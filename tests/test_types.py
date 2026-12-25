"""Types: the target keeps its type while the values fit, is widened when one does not, and a type of another family
is a column that goes and comes (spec tests, stage 3; the numbers are those of `.scratch/schema-changes/cases.md`)."""
import os
import re
import subprocess
import uuid

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from test_checks import failed
from test_columns_go_and_come import log_replays
from test_file import files, load  # noqa: F401 (files is a fixture)
from test_history import MIRROR, again, at
from test_init import version_7
from test_run import apply, column_types, definition, erp, ok, rows, run  # noqa: F401 (erp is a fixture)
from test_upgrade import old, released_0_9_3  # noqa: F401 (released_0_9_3 is a fixture)

TYPES = ("select format_type(atttypid, atttypmod) from pg_attribute where attname = %s and attrelid in "
         "(%s::regclass, (%s || '__log')::regclass) order by attrelid::regclass::text")
RECORD = 'select type, source_type, "by" from _rowvioli.columns where "column" = %s'


def types(rv, column, table="raw_erp.amounts"):
    """The column's type in the mirror and in its change log."""
    return [t for (t,) in rv.target(TYPES, [column, table, table])]


def amounts(rv, type, values):
    rv.source(f"create table amounts (id int primary key, a {type})")
    rv.source(f"insert into amounts values {values}")
    apply(rv, definition(rv, '"public.amounts" = { key = ["id"] }\n'))
    ok(rv)


def test_B1_integer_to_bigint_changes_nothing_while_the_values_fit_and_widens_mirror_and_log_when_one_does_not(erp):
    amounts(erp, "integer", "(1, 10), (2, null)")
    erp.source("alter table amounts alter a type bigint")
    erp.source("update amounts set a = 20 where id = 1")
    again(erp)
    assert types(erp, "a") == ["integer", "integer"]
    assert erp.target(RECORD, ["a"]) == [("integer", "bigint", "source")]
    erp.source("update amounts set a = 3000000000 where id = 2")
    again(erp)
    assert types(erp, "a") == ["bigint", "bigint"]
    assert erp.target("select a from raw_erp.amounts order by id") == [(20,), (3000000000,)]
    assert erp.target("select a from raw_erp.amounts__history where id = 2 order by _valid_from") == [
        (None,), (3000000000,)]
    assert erp.target(RECORD, ["a"]) == [("bigint", "bigint", "source")]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("before, after", [("bigint", "integer"), ("numeric(14,4)", "numeric(12,2)")])
def test_B4_a_source_that_narrows_a_type_changes_nothing_in_the_target_and_the_record_notes_its_type(
        erp, before, after):
    amounts(erp, before, "(1, 12)")
    erp.source(f"alter table amounts alter a type {after}")
    erp.source("update amounts set a = 13")
    again(erp)
    assert types(erp, "a") == [before] * 2
    assert erp.target("select a from raw_erp.amounts") == [(13,)]
    assert erp.target(RECORD, ["a"]) == [(before, after, "source")]
    log_replays(erp, "raw_erp.amounts")


def loaded(rv):
    return rv.target("select loaded_at from _rowvioli.tables where target_table = 'amounts'")[0][0]


def max_run(rv):
    return rv.target("select max(run) from _rowvioli.runs")[0][0]


@pytest.mark.parametrize("before, after, old, new", [
    ("integer", "text", 7, "seven"), ("text", "integer", "7", 7), ("boolean", "integer", True, 1),  # B8
    ("integer", "boolean", 1, True),
    ("timestamp", "timestamptz", "2024-01-01 12:00", "2024-01-01 12:00+00"),  # B6
    ("integer[]", "numeric[]", "{1}", "{2}"),  # B13
])
def test_B6_B8_B13_a_type_of_another_family_goes_and_comes_in_one_run_and_the_log_keeps_the_old_values(
        erp, before, after, old, new):
    amounts(erp, before, f"(1, '{old}'), (2, null), (3, '{old}')")
    first = loaded(erp)
    erp.source(f"alter table amounts alter a type {after} using null")
    erp.source(f"update amounts set a = '{new}' where id = 1")
    again(erp)
    second = loaded(erp)
    run = max_run(erp)
    assert [c for (c,) in erp.target("select attname from pg_attribute where attrelid = 'raw_erp.amounts__log'"
                                     "::regclass and attnum > 0 and not attisdropped")][-2:] == [f"a__{run}", "a"]
    named = dict(erp.target("select %s, format_type(%s::regtype, null) union all "
                            "select %s, format_type(%s::regtype, null)", ["before", before, "after", after]))
    assert types(erp, "a") == [named["after"]] * 2
    # one U for each row with a value on either side; the old values end with it
    assert erp.target(f"select _op, id, a__{run} is null, a is null from raw_erp.amounts__log where _run = {run} "
                      "order by id") == [("U", 1, True, False), ("U", 3, True, True)]
    assert erp.target(f"select a__{run} is null, a is null, _valid_from, _valid_to from raw_erp.amounts__history "
                      "where id = 1 order by _valid_from") == [(False, True, first, second), (True, False, second, None)]
    assert erp.target('select _op, "column", mirror, was from _rowvioli.columns__log where _run = %s '
                      'order by "column"', [run]) == [("U", "a", True, None), ("I", f"a__{run}", False, "a")]
    # story 34: the retired column keeps the type the source delivered it in
    assert erp.target('select "column", type, source_type from _rowvioli.columns where "column" like %s order by 1',
                      ["a%"]) == [("a", named["after"], named["after"]),
                                  (f"a__{run}", named["before"], named["before"])]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("table", ['{ key = ["id"], log = false }', "{}"])
def test_B6_B8_without_a_change_log_a_type_of_another_family_stops_and_says_how_to_drop_the_column(erp, table):
    erp.source("create table amounts (id int primary key, a timestamp)")
    erp.source("insert into amounts values (1, '2024-01-01 12:00')")
    apply(erp, definition(erp, f'"public.amounts" = {table}\n'))
    ok(erp)
    erp.source("alter table amounts alter a type timestamptz")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ("column a has changed its type from timestamp without time zone to timestamp with time "
                           "zone, and no change log keeps its values, so a person drops it and the next "
                           'run adds it anew: ALTER TABLE "raw_erp"."amounts" DROP COLUMN "a"')  # x is the password
    erp.target('ALTER TABLE "raw_erp"."amounts" DROP COLUMN "a"')  # the way out
    again(erp)
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'a' "
                      "and attrelid = 'raw_erp.amounts'::regclass") == [("timestamp with time zone",)]


def test_without_a_change_log_every_column_gone_or_of_another_family_is_named_in_the_one_stop_with_its_drop(erp):
    # the shakedown of 0.10.0: a table with two such columns took a run for each
    erp.source("create table amounts (id int primary key, a timestamp, b int, c text)")
    erp.source("insert into amounts values (1, '2024-01-01 12:00', 1, 'x')")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"], log = false }\n'))
    ok(erp)
    erp.source("alter table amounts alter a type timestamptz, alter b type text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    drop = 'ALTER TABLE "raw_erp"."amounts" DROP COLUMN "a", DROP COLUMN "b"'
    assert failed(erp) == ("column a has changed its type from timestamp without time zone to timestamp with time "
                           "zone, column b has changed its type from integer to text, and no change log keeps their "
                           f"values, so a person drops them and the next run adds them anew: {drop}")
    erp.source("alter table amounts drop column c")  # and one gone: the same stop names it first
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ("column c is missing in the source, column a has changed its type from timestamp without "
                           "time zone to timestamp with time zone, column b has changed its type from integer to text, "
                           "and no change log keeps their values, so a person drops them and the next run adds those "
                           "whose type changed "
                           f'anew: ALTER TABLE "raw_erp"."amounts" DROP COLUMN "c", DROP COLUMN "a", DROP COLUMN "b"')
    erp.target("alter table raw_erp.amounts drop column c")
    erp.target(drop)  # the way out
    again(erp)
    assert erp.target("select attname, format_type(atttypid, atttypmod) from pg_attribute where attname in ('a', 'b') "
                      "and attrelid = 'raw_erp.amounts'::regclass order by 1") == [
        ("a", "timestamp with time zone"), ("b", "text")]


# types 0.9.3 delivered as text or text[] (an array of a type the driver cannot name as text), which now arrive as
# themselves
OF_0_9_3 = {"n": "numeric[]", "m": "money[]", "ip": "inet", "r": "int4range", "ips": "inet[]"}


def typed(rv, table):
    return dict(rv.target("select attname, format_type(atttypid, atttypmod) from pg_attribute where attrelid = "
                          "%s::regclass and attname = any(%s) and not attisdropped", [table, list(OF_0_9_3)]))


@pytest.mark.parametrize("table", ['{ key = ["id"] }', '{ key = ["id"], log = false }', "{}"])
def test_a_column_0_9_3_loaded_as_text_for_a_type_that_now_arrives_as_itself_takes_that_type_in_place(
        erp, released_0_9_3, table):
    erp.source(f"create table amounts (id int, {', '.join(f'{c} {t}' for c, t in OF_0_9_3.items())})")
    erp.source("insert into amounts values (1, '{1.50,NaN}', '{2.00}', '10.0.0.1/8', '[1,5)', '{10.0.0.1,::1}'), "
               "(2, '{{1,2},{3,4}}', '{}', '::1', 'empty', '{}'), (3, null, null, null, null, null)")
    erp.definition({"erp.toml": definition(erp, f'"public.amounts" = {table}\n')})
    version_7(erp)
    erp.target("update _rowvioli.meta set schema_version = 6")  # a target of 0.9.3: version 7 adds no object
    for args in (["apply", "sources"], ["run"]):
        assert old(erp, released_0_9_3, *args).returncode == 0
    assert erp.run("init").returncode == 0  # the upgrade
    logged = table == '{ key = ["id"] }'
    for name in ["raw_erp.amounts"] + ["raw_erp.amounts__log"] * logged:  # as 0.9.3 left them
        assert typed(erp, name) == {"n": "text[]", "m": "text[]", "ip": "text", "r": "text", "ips": "text"}
    assert erp.target("select n from raw_erp.amounts where id < 3 order by id") == [(["1.50", "nan"],),
                                                                                    (["1", "2", "3", "4"],)]
    erp.target("grant select (n, ip) on raw_erp.amounts to public")  # a consumer's grant on the columns
    acl = "select attname, attacl::text from pg_attribute where attrelid = 'raw_erp.amounts'::regclass and attacl " \
          "is not null order by 1"
    grants = erp.target(acl)
    erp.target("update _rowvioli.tables set requested_at = now()")
    # with a key only the flattened row differs; without one the mirror is replaced, as for a widening
    counts = {"status": "ok", "inserted": 0, "updated": 1, "deleted": 0} if "key" in table else \
        {"status": "ok", "inserted": 3, "updated": 0, "deleted": 3}
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == counts
    now = {**OF_0_9_3, "m": "numeric[]"}
    for name in ["raw_erp.amounts"] + ["raw_erp.amounts__log"] * logged:
        assert typed(erp, name) == now
    values = "select id, n::text, {}::text, ip::text, r::text, ips::text from {} order by id"  # NaN is no NaN in Python
    assert erp.target(values.format("m", "raw_erp.amounts")) == erp.source(values.format("m::numeric[]", "amounts"))
    assert erp.target(acl) == grants
    assert erp.target('select type from _rowvioli.columns where "column" = %s and mirror', ["n"]) == [("numeric[]",)]
    if logged:  # the history of the columns goes on: no old value is kept aside, only the flattened row is a U
        assert [c for (c,) in erp.target("select attname from pg_attribute where attrelid = "
                                         "'raw_erp.amounts__log'::regclass and attnum > 0 and not attisdropped")] \
            == ["_run", "_op", "_loaded_at", "id", *OF_0_9_3]
        assert erp.target("select _op, id from raw_erp.amounts__log where _run = %s", [max_run(erp)]) == [("U", 2)]
        assert erp.target("select count(*) from raw_erp.amounts__history where id = 1") == [(1,)]
        replayed = "(select distinct on (id) * from raw_erp.amounts__log order by id, _loaded_at desc, _op = 'D') l " \
                   "where _op <> 'D'"  # log_replays, by the values' text
        assert erp.target(values.format("m", replayed)) == erp.target(values.format("m", "raw_erp.amounts"))
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                               "deleted": 0}


@pytest.mark.parametrize("table", ['{ key = ["id"] }', '{ key = ["id"], log = false }', "{}"])
def test_a_text_column_with_a_value_that_does_not_cast_to_the_sources_new_type_goes_and_comes_or_stops(erp, table):
    erp.source("create table amounts (id int, a text); insert into amounts values (1, 'x'), (2, '::1')")
    apply(erp, definition(erp, f'"public.amounts" = {table}\n'))
    ok(erp)
    logged = table == '{ key = ["id"] }'
    if logged:  # every value of the mirror casts, one of the change log does not
        erp.source("update amounts set a = '10.0.0.1' where id = 1")
        again(erp)
    erp.source("alter table amounts alter a type inet using (case a when 'x' then '10.0.0.1' else a end)::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    if not logged:
        assert failed(erp) == ("column a has changed its type from text to inet, and no change log keeps its values, "
                               "so a person drops it and the next run adds it anew: ALTER TABLE "
                               '"raw_erp"."amounts" DROP COLUMN "a"')
        return
    ok(erp)
    run = max_run(erp)
    assert types(erp, "a") == ["inet", "inet"]
    assert erp.target(f"select a__{run} from raw_erp.amounts__history where id = 1 order by _valid_from") == [
        ("x",), ("10.0.0.1",), (None,)]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("type", ["int4range", "tsquery", "tsvector"])
def test_a_value_that_does_not_cast_in_place_stays_out_of_the_targets_server_log_from_postgres_16(erp, type):
    # the probe's error wrote it there (malformed range literal: "..."), and the failed run's ROLLBACK outside a
    # transaction a warning; a tsquery's or tsvector's raised outside class 22 and failed the run with it
    column, value = f"a_{uuid.uuid4().hex[:8]}", f"'secret {uuid.uuid4().hex[:8]}"
    erp.source(f"create table amounts (id int primary key, {column} text)")
    erp.source("insert into amounts values (1, %s)", [value])
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"], log = false }\n'))
    ok(erp)
    erp.target(f"alter database {erp.target('select current_database()')[0][0]} set log_statement = 'all'")
    erp.source(f"alter table amounts alter {column} type {type} using null")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp).startswith(f"column {column} has changed its type from text to {type}, and no change log")
    lines = subprocess.run(["docker", "logs", os.environ["ROWVIOLI_TEST_SERVERS"].split(",")[1]], capture_output=True,
                           text=True).stderr.splitlines()
    log = [line for line in lines if re.search(r"\[\d+\]", line)]  # the first line of each entry
    run = {re.search(r"\[(\d+)\]", line)[1] for line in log if column in line}  # the run's session
    assert not [line for line in log if "there is no transaction in progress" in line
                and re.search(r"\[(\d+)\]", line)[1] in run]
    if erp.target("select current_setting('server_version_num')::int >= 160000")[0][0]:
        assert not [line for line in lines if value.split()[1] in line]


def test_every_object_of_a_consumer_in_the_way_of_a_cast_in_place_is_named_in_one_stop(erp):
    # first the views were named, and in the next run the index and the check
    erp.source("create table hosts (ip text primary key, name text); insert into hosts values ('10.0.0.1', 'a')")
    apply(erp, definition(erp, '"public.hosts" = { key = ["ip"] }\n'))
    ok(erp)
    erp.target("create view public.ips as select ip from raw_erp.hosts; "
               "create index lowered on raw_erp.hosts (lower(ip)); "
               "alter table raw_erp.hosts add constraint filled check (ip <> ''); "
               "create index patterned on raw_erp.hosts (ip, name text_pattern_ops)")  # an operator class of name's
    erp.source("alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('"raw_erp"."hosts" would be given the source\'s type, which each of its values casts to, '
                           "column ip to inet, but view public.ips depends on column ip of table raw_erp.hosts; "
                           "constraint filled on table raw_erp.hosts depends on column ip of table raw_erp.hosts; "
                           "index raw_erp.lowered depends on column ip of table raw_erp.hosts: change or drop that, and "
                           "the next run goes on")
    erp.target("drop view public.ips; drop index raw_erp.lowered; alter table raw_erp.hosts drop constraint filled")
    again(erp)
    assert types(erp, "ip", "raw_erp.hosts") == ["inet", "inet"]


def test_a_text_column_that_takes_the_sources_type_in_place_stops_at_a_consumers_view_which_it_names(erp):
    amounts(erp, "text", "(1, '10.0.0.1'), (2, null)")
    erp.target("create view public.hosts as select a from raw_erp.amounts")
    erp.source("alter table amounts alter a type inet using a::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('"raw_erp"."amounts" would be given the source\'s type, which each of its values casts to, '
                           "column a to inet, but view public.hosts depends on column a of table raw_erp.amounts: "
                           "change or drop that, and the next run goes on")
    assert types(erp, "a") == ["text", "text"]
    erp.target("drop view public.hosts")
    again(erp)
    assert types(erp, "a") == ["inet", "inet"]
    log_replays(erp, "raw_erp.amounts")


def test_a_text_key_column_whose_values_all_cast_takes_the_sources_type_in_place(erp):
    erp.source("create table hosts (ip text primary key, n int); insert into hosts values ('10.0.0.1', 1), ('::1', 2)")
    apply(erp, definition(erp, '"public.hosts" = { key = ["ip"] }\n'))
    ok(erp)
    erp.source("alter table hosts alter ip type inet using ip::inet; update hosts set n = 3 where ip = '::1'")
    again(erp)
    assert types(erp, "ip", "raw_erp.hosts") == ["inet", "inet"]
    assert erp.target("select _op, host(ip), n from raw_erp.hosts__log where _run = %s", [max_run(erp)]) == [
        ("U", "::1", 3)]
    log_replays(erp, "raw_erp.hosts")


@pytest.mark.parametrize("statement, named", [
    ("create index lowered on raw_erp.hosts (lower(ip))", "index raw_erp.lowered"),
    ("alter table raw_erp.hosts add constraint filled check (ip <> '')", "constraint filled on table raw_erp.hosts"),
    ("create table public.refs (ip text references raw_erp.hosts)", "constraint refs_ip_fkey on table public.refs")])
def test_a_text_column_that_takes_the_sources_type_in_place_stops_at_a_consumers_index_check_or_foreign_key(
        erp, statement, named):
    erp.source("create table hosts (ip text primary key, n int); insert into hosts values ('10.0.0.1', 1)")
    apply(erp, definition(erp, '"public.hosts" = { key = ["ip"] }\n'))
    ok(erp)
    erp.target(statement)  # its function or operator is one of text: Postgres cannot carry it over to inet
    erp.source("alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('"raw_erp"."hosts" would be given the source\'s type, which each of its values casts to, '
                           f"column ip to inet, but {named} depends on column ip of table raw_erp.hosts: change or "
                           "drop that, and the next run goes on")
    assert types(erp, "ip", "raw_erp.hosts") == ["text", "text"]
    erp.target("drop table if exists public.refs; drop index if exists raw_erp.lowered; "
               "alter table raw_erp.hosts drop constraint if exists filled")
    again(erp)
    assert types(erp, "ip", "raw_erp.hosts") == ["inet", "inet"]


def test_a_text_column_whose_source_column_became_a_date_goes_and_comes_and_the_change_log_keeps_its_text(erp):
    # the target would read the text by its own DateStyle, which may not be the order the source wrote it in
    amounts(erp, "text", "(1, '03/04/2020'), (2, null)")
    erp.source("alter table amounts alter a type date using to_date(a, 'DD/MM/YYYY')")
    again(erp)
    run = max_run(erp)
    assert types(erp, "a") == ["date", "date"]
    assert erp.target(f"select a__{run}, a::text from raw_erp.amounts__history where id = 1 order by _valid_from") \
        == [("03/04/2020", None), (None, "2020-04-03")]
    log_replays(erp, "raw_erp.amounts")


# ranges over dates and timestamps as 0.9.1 to 0.9.3 left them in a text column: in ISO, which every DateStyle reads
# alike, a timestamptz with the offset of the source role's TimeZone; the source column's type and the value it has then
SPANS = {"d": ("daterange", "[2024-01-01,2024-02-01)"), "b": ("daterange", '["4713-01-01 BC",12345-06-07)'),
         "s": ("tsrange", '["2024-01-01 10:00:00","2024-01-02 00:00:00.5")'),
         "z": ("tstzrange", '["2024-01-01 10:00:00+05:30",infinity)'),
         "o": ("tstzrange", '["1800-01-01 00:00:00+00:53:28",)'),
         "m": ("datemultirange", "{[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)}"),
         "a": ("tstzrange[]", r'{"[\"2024-01-01 00:00:00-03:30\",)",empty}')}


@pytest.mark.parametrize("table", ['{ key = ["id"] }', '{ key = ["id"], log = false }', "{}"])
def test_a_text_column_of_ranges_over_dates_or_timestamps_in_iso_takes_the_sources_type_in_place(erp, table):
    # ticket arrays/01: they went and came, or stopped the run without a change log
    erp.source("create table spans (id int, " + ", ".join(f"{c} text{'[]' * t.endswith('[]')}"
                                                         for c, (t, _) in SPANS.items()) + ")")
    erp.source(f"insert into spans values (1, {', '.join(['%s'] * len(SPANS))}), (2{', null' * len(SPANS)})",
               [v for _, v in SPANS.values()])
    apply(erp, definition(erp, f'"public.spans" = {table}\n'))
    ok(erp)
    erp.source("alter table spans " + ", ".join(f"alter {c} type {t} using {c}::{t}" for c, (t, _) in SPANS.items()))
    # the source role's offsets are now others than the text's, the moments the same
    erp.source(f"alter database {erp.source('select current_database()')[0][0]} set timezone = 'America/St_Johns'")
    erp.target("update _rowvioli.tables set requested_at = now()")
    # without a key too: the rows stay where they are (an upgrade host's: up to 0.10.1 every one was written anew)
    assert run(erp, "erp")[1]["tables"]["raw_erp.spans"] == {"status": "ok", "updated": 0, "inserted": 0, "deleted": 0}
    named = {t: erp.source("select format_type(%s::regtype, null)", [t])[0][0] for t, _ in SPANS.values()}
    for name in ["raw_erp.spans"] + ["raw_erp.spans__log"] * (table == '{ key = ["id"] }'):
        assert [t for c, t in column_types(erp, name) if c in SPANS] == [named[t] for t, _ in SPANS.values()]
    # the source's text, with its offsets, read by the target: the same moments
    [(_, *texts)] = erp.source(f"select id, {', '.join(f'{c}::text' for c in SPANS)} from spans where id = 1")
    assert erp.target("select " + ", ".join(f"{c} = %s::{t}" for c, (t, _) in SPANS.items())
                      + " from raw_erp.spans where id = 1", texts) == [(True,) * len(SPANS)]


def test_a_text_column_of_a_range_over_dates_not_in_iso_goes_and_comes_and_the_change_log_keeps_its_text(erp):
    # as 0.9.0 left it, in the source role's DateStyle: the target would read 03/04 by its own order of day and month
    amounts(erp, "text", "(1, '[03/04/2020,05/04/2020)'), (2, null)")
    erp.source("alter table amounts alter a type daterange using '[2020-04-03,2020-04-05)'")
    again(erp)
    run = max_run(erp)
    assert types(erp, "a") == ["daterange", "daterange"]
    assert erp.target(f"select a__{run}, a::text from raw_erp.amounts__history where id = 1 order by _valid_from") \
        == [("[03/04/2020,05/04/2020)", None), (None, "[2020-04-03,2020-04-05)")]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("was, value, now", [("text", "1.234", "numeric(10,2)"),
                                             ("text[]", "{1.234}", "numeric(10,2)[]")])
def test_a_text_column_whose_value_the_sources_numeric_would_round_goes_and_comes_and_keeps_it(erp, was, value, now):
    amounts(erp, was, f"(1, '{value}'), (2, null)")
    erp.source(f"alter table amounts alter a type {now} using a::{now}")
    again(erp)
    run = max_run(erp)
    assert types(erp, "a") == [now, now]
    assert erp.target(f"select a__{run}::text from raw_erp.amounts__log where id = 1 and _run < {run}") == [(value,)]


def test_a_text_key_column_whose_values_would_become_one_goes_the_way_of_a_key_of_another_family(erp):
    erp.source("create table hosts (ip text primary key, n int); "
               "insert into hosts values ('10.0.0.1', 1), ('10.0.0.1/32', 2)")
    apply(erp, definition(erp, '"public.hosts" = { key = ["ip"] }\n'))
    ok(erp)
    erp.source("delete from hosts where n = 2; alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ("column ip has changed its type from text to inet, a type of another family in the key "
                           "whose values do not all cast to it unchanged (two would become one, or one does not cast "
                           "or would round), so a row before cannot be told from one after: give the table another "
                           "target_table, which begins a new mirror")


@pytest.mark.parametrize("log", [True, False])
def test_a_text_column_under_a_consumers_unique_index_whose_values_would_become_one_stops_naming_it(erp, log):
    # ticket arrays/02: the cast in place failed every run with Postgres's "could not create unique index"
    erp.source("create table hosts (id int primary key, ip text); "
               "insert into hosts values (1, '10.0.0.1'), (2, '10.0.0.1/32'), (3, '::1')")
    apply(erp, definition(erp, f'"public.hosts" = {{ key = ["id"]{"" if log else ", log = false"} }}\n'))
    ok(erp)
    erp.target("create unique index ips on raw_erp.hosts (ip)")  # a consumer's
    erp.source("alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    if not log:
        assert failed(erp) == ("column ip has changed its type from text to inet, and no change log keeps its values, "
                               "so a person drops it and the next run adds it anew: ALTER TABLE "
                               '"raw_erp"."hosts" DROP COLUMN "ip"; dropping column ip drops index raw_erp.ips too')
        return
    # the column would go and come, and Postgres would drop the index with it
    assert failed(erp) == ("column ip has another type in the source and would leave the mirror raw_erp.hosts, but "
                           "Postgres would drop index raw_erp.ips with it without a word: change or drop that, and the "
                           "next run goes on")
    erp.target("drop index raw_erp.ips")  # without it the values cast in place
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert types(erp, "ip", "raw_erp.hosts") == ["inet", "inet"]
    assert erp.target("select attname from pg_attribute where attrelid = 'raw_erp.hosts__log'::regclass "
                      "and attnum > 0 order by attnum") == [("_run",), ("_op",), ("_loaded_at",), ("id",), ("ip",)]
    log_replays(erp, "raw_erp.hosts")


@pytest.mark.parametrize("index", ["(id) include (ip)", "(ip, id)", "(ip) where id > 100"])
def test_a_text_column_under_a_unique_index_that_does_not_hold_it_unique_alone_takes_the_sources_type_in_place(
        erp, index):
    # the review of arrays/02: such a column got the count of distinct values, and a table without a change log stopped
    erp.source("create table hosts (id int primary key, ip text); "
               "insert into hosts values (1, '10.0.0.1'), (2, '10.0.0.1/32')")
    apply(erp, definition(erp, '"public.hosts" = { key = ["id"], log = false }\n'))
    ok(erp)
    erp.target(f"create unique index ips on raw_erp.hosts {index}")  # a consumer's
    erp.source("alter table hosts alter ip type inet using ip::inet")
    again(erp)
    assert dict(column_types(erp, "raw_erp.hosts"))["ip"] == "inet"


@pytest.mark.parametrize("statement, named", [
    ("create index ips on raw_erp.hosts (ip text_pattern_ops)", "index raw_erp.ips"),  # an operator class of text
    ("create unique index ips on raw_erp.hosts ((ip || ''))", "index raw_erp.ips"),  # values that become one
    ("alter table raw_erp.hosts add constraint ips exclude using btree (ip with =)",
     "constraint ips on table raw_erp.hosts")])
def test_a_text_column_that_takes_the_sources_type_in_place_stops_at_a_consumers_index_or_constraint_it_breaks(
        erp, statement, named):
    # the review of arrays/02: each failed every run with Postgres's sentence, which named no way out
    erp.source("create table hosts (id int primary key, ip text); "
               "insert into hosts values (1, '10.0.0.1'), (2, '10.0.0.1/32'), (3, '::1')")
    apply(erp, definition(erp, '"public.hosts" = { key = ["id"] }\n'))
    ok(erp)
    erp.target(statement)
    erp.source("update hosts set ip = '10.0.0.2' where id = 2; alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('"raw_erp"."hosts" would be given the source\'s type, which each of its values casts to, '
                           f"column ip to inet, but {named} depends on column ip of table raw_erp.hosts: change or "
                           "drop that, and the next run goes on")
    assert types(erp, "ip", "raw_erp.hosts") == ["text", "text"]
    erp.target("alter table raw_erp.hosts drop constraint if exists ips; drop index if exists raw_erp.ips")
    again(erp)
    assert types(erp, "ip", "raw_erp.hosts") == ["inet", "inet"]


@pytest.mark.parametrize("log", [True, False])
def test_an_integer_array_of_0_9_3_for_an_oid_array_takes_bigint_in_place(erp, log):
    erp.source("create table amounts (id int primary key, a integer[]); insert into amounts values (1, '{1,2}'), "
               "(2, null)")  # 0.9.3 loaded an oid[] as integer[], which now arrives as bigint[]
    apply(erp, definition(erp, f'"public.amounts" = {{ key = ["id"]{"" if log else ", log = false"} }}\n'))
    ok(erp)
    erp.source("alter table amounts alter a type oid[] using a::oid[]")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                               "deleted": 0}
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'a' and attrelid = "
                      "'raw_erp.amounts'::regclass") == [("bigint[]",)]
    if log:
        assert types(erp, "a") == ["bigint[]", "bigint[]"]
        assert [c for (c,) in erp.target("select attname from pg_attribute where attrelid = "
                                         "'raw_erp.amounts__log'::regclass and attnum > 0 and not attisdropped")] \
            == ["_run", "_op", "_loaded_at", "id", "a"]


def test_a_regproc_0_9_3_loaded_as_integer_changes_no_row_and_widens_to_bigint_for_an_oid_above_2_31(
        erp, released_0_9_3):
    erp.source("create table procs (id int primary key, p regproc, ps regproc[]); "
               "insert into procs values (1, 'now', '{now,pg_backend_pid}'), (2, null, null)")
    erp.definition({"erp.toml": definition(erp, '"public.procs" = { key = ["id"] }\n')})
    version_7(erp)
    erp.target("update _rowvioli.meta set schema_version = 6")  # a target of 0.9.3: version 7 adds no object
    for args in (["apply", "sources"], ["run"]):
        assert old(erp, released_0_9_3, *args).returncode == 0
    assert erp.run("init").returncode == 0
    assert types(erp, "p", "raw_erp.procs") + types(erp, "ps", "raw_erp.procs") == ["integer"] * 2 + ["integer[]"] * 2
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.procs"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                             "deleted": 0}
    # the array takes bigint[] in place, as an oid[]'s; the single column keeps integer while its oids fit
    assert types(erp, "p", "raw_erp.procs") + types(erp, "ps", "raw_erp.procs") == ["integer"] * 2 + ["bigint[]"] * 2
    erp.source("update procs set p = 4000000000::oid::regproc, ps = array[4000000000::oid::regproc] where id = 2")
    again(erp)
    assert types(erp, "p", "raw_erp.procs") + types(erp, "ps", "raw_erp.procs") == ["bigint"] * 2 + ["bigint[]"] * 2
    assert erp.target("select p, ps from raw_erp.procs where id = 2") == [(4000000000, [4000000000])]
    assert erp.target("select _op from raw_erp.procs__log where id = 1") == [("I",)]
    log_replays(erp, "raw_erp.procs")


def test_an_array_of_0_9_3_flattened_from_two_dimensions_is_written_again_once_in_its_shape(erp):
    amounts(erp, "integer[]", "(1, '{{1,2},{3,4}}'), (2, '{5,6}')")
    for table in ("raw_erp.amounts", "raw_erp.amounts__log"):  # as 0.9.3 left them
        erp.target(f"update {table} set a = array(select unnest(a))")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == {"status": "ok", "inserted": 0, "updated": 1,
                                                               "deleted": 0}
    assert erp.target("select a::text from raw_erp.amounts order by id") == [("{{1,2},{3,4}}",), ("{5,6}",)]
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                               "deleted": 0}
    log_replays(erp, "raw_erp.amounts")


def test_C7_a_key_column_is_widened_like_any_other_and_a_consumers_foreign_key_keeps_its_type(erp):  # story 21
    amounts(erp, "integer", "(1, 10)")
    erp.target("create table public.orders (amount_id integer references raw_erp.amounts (id))")
    erp.target("insert into public.orders values (1)")
    erp.source("alter table amounts alter id type bigint")
    erp.source("insert into amounts values (3000000000, 30)")
    again(erp)
    assert types(erp, "id") == ["bigint", "bigint"]
    assert erp.target("select id from raw_erp.amounts order by id") == [(1,), (3000000000,)]
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'amount_id' "
                      "and attrelid = 'public.orders'::regclass") == [("integer",)]
    log_replays(erp, "raw_erp.amounts")


def test_B19_a_column_empty_in_every_row_that_changes_its_family_writes_no_row(erp):
    amounts(erp, "text", "(1, null), (2, null)")
    erp.source("alter table amounts alter a type integer using null")
    again(erp)
    run = max_run(erp)
    assert types(erp, "a") == ["integer", "integer"]
    assert erp.target(f"select count(*) from raw_erp.amounts__log where _run = {run}") == [(0,)]
    assert f"a__{run}" in [c for (c,) in erp.target("select attname from pg_attribute where attrelid = "
                                                    "'raw_erp.amounts__log'::regclass and not attisdropped")]
    log_replays(erp, "raw_erp.amounts")


def test_a_table_stuck_on_a_changed_type_resolves_with_the_first_run(erp):  # story 45
    amounts(erp, "integer", "(1, 10)")
    erp.source("alter table amounts alter a type text")
    # as a run of the version before left it, failing for a while
    erp.target("update _rowvioli.tables set reason = 'column a has changed its type from integer to text', "
               "attempts = 3, requested_at = now()")
    ok(erp)
    assert erp.target("select status, attempts, reason from _rowvioli.status where target_table = 'raw_erp.amounts'") \
        == [("ok", 0, None)]
    assert types(erp, "a") == ["text", "text"]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("before, wide", [("integer", "bigint"), ("date", "timestamp without time zone"),
                                          ("real", "double precision")])
def test_a_type_of_any_family_widened_by_hand_in_the_mirror_is_followed_in_the_change_log(erp, before, wide):
    amounts(erp, before, "(1, '1')" if before != "date" else "(1, '2024-01-01')")
    erp.target(f"alter table raw_erp.amounts alter a type {wide}")  # by hand, within its family
    again(erp)
    assert types(erp, "a") == [wide, wide]
    assert erp.target(RECORD, ["a"]) == [(wide, before, "hand")]
    log_replays(erp, "raw_erp.amounts")


@pytest.mark.parametrize("source, values", [("integer", [(1, 10), (2, None)]), ("text", [(1, "10"), (2, None)])])
def test_G4_a_type_changed_by_hand_to_another_family_stops_and_says_the_way_out_which_works(erp, source, values):
    amounts(erp, "integer", "(1, 10), (2, null)")  # story 47; the source changing too is ticket 17, M4
    erp.target("alter table raw_erp.amounts alter a type text")
    erp.source(f"alter table amounts alter a type {source}")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "column a of the mirror has the type text, of another family than the integer it has in the change log, and a "
        "run does not change it back; drop it from the mirror and the next run brings it again: "
        'ALTER TABLE "raw_erp"."amounts" DROP COLUMN "a"')
    erp.target('ALTER TABLE "raw_erp"."amounts" DROP COLUMN "a"')
    again(erp)
    assert types(erp, "a") == [source, source]
    assert erp.target("select id, a from raw_erp.amounts order by id") == values
    log_replays(erp, "raw_erp.amounts")


def test_G1_a_column_a_person_added_whose_name_the_source_brings_in_another_family_is_not_one_to_drop(erp):
    amounts(erp, "integer", "(1, 10)")  # story 8: its values are nowhere else, so no next run brings them again
    erp.target("alter table raw_erp.amounts add column memo text")
    erp.target("update raw_erp.amounts set memo = 'mine'")
    erp.source("alter table amounts add column memo integer")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "column memo of the mirror is not in the change log, so it is not known to be from the source; the source "
        "brings a column memo, which a run would write into: drop it from the mirror, after copying its values into "
        'a table of your own if they are to be kept: CREATE TABLE <a table of yours> AS SELECT "id", "memo" FROM '
        '"raw_erp"."amounts"; ALTER TABLE "raw_erp"."amounts" DROP COLUMN "memo"')
    assert erp.target("select memo from raw_erp.amounts") == [("mine",)]


def test_G1_a_column_a_person_added_whose_name_the_source_brings_in_its_family_is_never_written(erp):  # story 8
    amounts(erp, "integer", "(1, 10)")
    erp.target("alter table raw_erp.amounts add column memo text")
    erp.target("update raw_erp.amounts set memo = 'mine'")
    erp.source("alter table amounts add column memo text")
    erp.source("update amounts set memo = 'theirs'")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "column memo of the mirror is not in the change log, so it is not known to be from the source; the source "
        "brings a column memo, which a run would write into: drop it from the mirror, after copying its values into "
        'a table of your own if they are to be kept: CREATE TABLE <a table of yours> AS SELECT "id", "memo" FROM '
        '"raw_erp"."amounts"; ALTER TABLE "raw_erp"."amounts" DROP COLUMN "memo"')
    assert erp.target("select memo from raw_erp.amounts") == [("mine",)]
    # the way out as the reason says it: the person's values kept in a table of their own, the source's come
    erp.target('CREATE TABLE public.my_memos AS SELECT "id", "memo" FROM "raw_erp"."amounts"; '
               'ALTER TABLE "raw_erp"."amounts" DROP COLUMN "memo"')
    again(erp)
    assert erp.target("select memo from raw_erp.amounts") == [("theirs",)]
    assert erp.target("select id, memo from public.my_memos") == [(1, "mine")]
    log_replays(erp, "raw_erp.amounts")


def test_a_run_ended_after_max_seconds_while_it_widened_says_so_and_names_the_column(erp):  # story 16
    erp.source("create table amounts (id int primary key, a integer)")
    erp.source("insert into amounts values (1, 1)")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"], max_seconds = 2 }\n'))
    ok(erp)
    # a consumer's index whose function waits as long as public.pause says: not while it is built, longer than
    # max_seconds once the widening rebuilds it
    erp.target("create table public.pause (seconds float); insert into public.pause values (0)")
    erp.target("create function public.slow(v numeric) returns numeric immutable language plpgsql "
               "as $$ begin perform pg_sleep(seconds) from public.pause; return v; end $$")
    erp.target("create index on raw_erp.amounts (public.slow(a))")
    erp.target("update public.pause set seconds = 3")
    erp.source("alter table amounts alter a type bigint")
    erp.source("update amounts set a = 3000000000 where id = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('ended after max_seconds = 2 while widening "raw_erp"."amounts", column a to bigint; raise '
                           "max_seconds once, until a run has widened it")
    assert types(erp, "a") == ["integer", "integer"]


def parquet(rv, values, type):
    pq.write_table(pa.table({"id": pa.array([1, 2], pa.int32()), "n": pa.array(values, type)}),
                   rv.dir / "files" / "counts.parquet")


COUNTS = '"counts.parquet" = { key = ["id"] }\n'


def test_F4_a_guessed_type_that_flips_to_another_family_stops_with_the_hint_to_pin_it(files):
    parquet(files, [42, 43], pa.int64())
    assert load(files, COUNTS)[0] == 0
    parquet(files, ["42", "N/A"], pa.string())
    code, answer = load(files, COUNTS)
    assert code == 1
    assert answer["raw_files.counts"]["reason"] == (
        "column n has changed its type from bigint to text; a source without a catalog guesses its types, so pin it "
        "under columns in the table's definition; where its pin was taken out, a person drops it and the next run adds "
        'it anew: ALTER TABLE "raw_files"."counts" DROP COLUMN "n"')
    assert files.target("select n from raw_files.counts order by id") == [(42,), (43,)]


def test_a_parquet_key_column_that_flips_to_another_family_stops_with_the_way_out_of_a_key(files):  # ticket 15, D1
    pq.write_table(pa.table({"id": pa.array([1, 2], pa.int32())}), files.dir / "files" / "counts.parquet")
    assert load(files, COUNTS)[0] == 0
    pq.write_table(pa.table({"id": pa.array(["1", "2"], pa.string())}), files.dir / "files" / "counts.parquet")
    code, answer = load(files, COUNTS)  # the drop of the generic way out would take the key column for good
    assert answer["raw_files.counts"]["reason"] == (
        "column id has changed its type from integer to text, a type of another family in the key, so a row before "
        "cannot be told from one after: give the table another target_table, which begins a new mirror")


def test_F4_a_parquet_column_that_flips_to_json_stops_with_the_hint_to_pin_it_as_well(files):
    parquet(files, [42, 43], pa.int64())
    assert load(files, COUNTS)[0] == 0
    parquet(files, ["42", '{"n": 43}'], pa.json_())  # Parquet's JSON, a type the file brings itself too
    code, answer = load(files, COUNTS)
    assert code == 1
    assert answer["raw_files.counts"]["reason"].startswith(
        "column n has changed its type from bigint to jsonb; a source without a catalog guesses its types, so pin it "
        "under columns"), answer
    assert files.target("select n from raw_files.counts order by id") == [(42,), (43,)]


def test_F4_a_pin_taken_out_of_a_parquet_column_stops_and_the_drop_it_names_brings_the_file_s_type(files):
    # Parquet's own types can flip, so the run cannot tell a pin taken out; the drop is the way to the file's type
    parquet(files, [42, 43], pa.int64())
    assert load(files, '"counts.parquet" = { key = ["id"], columns = { n = "varchar" } }\n')[0] == 0
    code, answer = load(files, COUNTS)
    assert code == 1
    assert answer["raw_files.counts"]["reason"].endswith('ALTER TABLE "raw_files"."counts" DROP COLUMN "n"')
    files.target('ALTER TABLE "raw_files"."counts" DROP COLUMN "n"')
    assert load(files, COUNTS)[0] == 0
    assert types(files, "n", "raw_files.counts") == ["bigint", "bigint"]
    run = max_run(files)
    assert files.target(f"select n__{run} from raw_files.counts__log where _run < {run} order by id") == [
        ("42",), ("43",)]
    log_replays(files, "raw_files.counts")


def test_a_pin_taken_out_of_a_csv_column_read_by_a_pattern_without_an_extension_goes_back_to_text(files):
    (files.dir / "files" / "counts_1.csv").write_text("id;n\n1;42\n2;7\n")
    table = '"counts_*" = {{ key = ["id"], sep = ";", target_table = "counts"{} }}\n'
    assert load(files, table.format(', columns = { n = "integer" }'))[0] == 0
    code, answer = load(files, table.format(""))
    assert code == 0, answer
    assert types(files, "n", "raw_files.counts") == ["text", "text"]
    assert files.target(RECORD, ["n"]) == [("text", "text", "definition")]
    log_replays(files, "raw_files.counts")


def test_F5_a_guessed_type_that_widens_within_its_family_widens_the_target(files):
    parquet(files, [42, 43], pa.int32())
    assert load(files, COUNTS)[0] == 0
    parquet(files, [42, 3000000000], pa.int64())
    assert load(files, COUNTS)[0] == 0
    assert types(files, "n", "raw_files.counts") == ["bigint", "bigint"]
    assert files.target("select n from raw_files.counts order by id") == [(42,), (3000000000,)]
    log_replays(files, "raw_files.counts")


def test_B11_a_cast_under_columns_that_changes_goes_by_the_same_rules_and_is_recorded_as_by_definition(files):
    (files.dir / "files" / "counts.csv").write_text("id;n\n1;42\n2;3000000000\n")
    table = '"counts.csv" = {{ key = ["id"], sep = ";", columns = {{ n = "{}" }} }}\n'
    code, answer = load(files, table.format("decimal(12,0)"))
    assert code == 0, answer
    code, answer = load(files, table.format("decimal(14,2)"))  # the values fit: nothing to widen
    assert code == 0, answer
    (files.dir / "files" / "counts.csv").write_text("id;n\n1;42.5\n2;3000000000\n")
    assert load(files, table.format("decimal(14,2)"))[0] == 0
    assert types(files, "n", "raw_files.counts") == ["numeric(14,2)", "numeric(14,2)"]
    assert files.target(RECORD, ["n"]) == [("numeric(14,2)", "numeric(14,2)", "definition")]
    log_replays(files, "raw_files.counts")


def test_B11_a_first_type_under_columns_for_a_csv_column_loaded_as_text_goes_and_comes_by_definition(files):
    (files.dir / "files" / "counts.csv").write_text("id;n\n1;42\n2;\n3;7\n")
    table = '"counts.csv" = {{ key = ["id"], sep = ";"{} }}\n'
    assert load(files, table.format(""))[0] == 0
    code, answer = load(files, table.format(', columns = { n = "integer" }'))
    assert code == 0, answer
    run = max_run(files)
    assert types(files, "n", "raw_files.counts") == ["integer", "integer"]
    # a U for each row with a value; the old values end with it and stay in the log under n__<run>
    assert files.target(f"select id, n__{run}, n from raw_files.counts__log where _run = {run} order by id") == [
        ("1", None, 42), ("3", None, 7)]
    assert files.target(f"select n__{run} from raw_files.counts__history where id = '1' order by _valid_from") == [
        ("42",), (None,)]
    assert files.target('select _op, "column", mirror, was, "by" from _rowvioli.columns__log where _run = %s '
                        'order by "column"', [run]) == [("U", "n", True, None, "definition"),
                                                       ("I", f"n__{run}", False, "n", "definition")]
    log_replays(files, "raw_files.counts")


@pytest.mark.parametrize("file, content, back, old", [
    ("counts.csv", "id;n\n1;42\n2;\n3;7\n", "text", "42"),
    ("counts.json", '{"id": "1", "n": 42}\n{"id": "2"}\n{"id": "3", "n": 7}\n', "jsonb", "42")])
def test_B11_a_pin_taken_out_of_columns_goes_and_comes_back_to_what_the_file_brings_by_definition(
        files, file, content, back, old):
    (files.dir / "files" / file).write_text(content)
    table = f'"{file}" = {{{{ key = ["id"], sep = ";"{{}} }}}}\n' if file.endswith(".csv") else \
        f'"{file}" = {{{{ key = ["id"]{{}} }}}}\n'
    code, answer = load(files, table.format(', columns = { n = "integer" }'))
    assert code == 0, answer
    code, answer = load(files, table.format(""))
    assert code == 0, answer
    run = max_run(files)
    assert types(files, "n", "raw_files.counts") == [back, back]
    assert files.target(f"select id, n__{run}, n::text from raw_files.counts__log where _run = {run} order by id") == [
        ("1", None, old), ("3", None, "7")]
    assert files.target('select _op, "column", mirror, was, "by" from _rowvioli.columns__log where _run = %s '
                        'order by "column"', [run]) == [("U", "n", True, None, "definition"),
                                                       ("I", f"n__{run}", False, "n", "definition")]
    log_replays(files, "raw_files.counts")


def test_without_a_change_log_a_pin_taken_out_of_columns_stops_and_says_how_to_drop_it(files):
    (files.dir / "files" / "counts.csv").write_text("id;n\n1;42\n")
    table = '"counts.csv" = {{ key = ["id"], log = false, sep = ";"{} }}\n'
    assert load(files, table.format(', columns = { n = "integer" }'))[0] == 0
    code, answer = load(files, table.format(""))
    assert code == 1
    assert answer["raw_files.counts"]["reason"] == (
        "column n has changed its type from integer to text, and no change log keeps its values, so a "
        'person drops it and the next run adds it anew: ALTER TABLE "raw_files"."counts" DROP COLUMN "n"')


def test_without_a_change_log_a_type_under_columns_of_another_family_stops_and_says_how_to_drop_it(files):
    (files.dir / "files" / "counts.csv").write_text("id;n\n1;42\n")
    table = '"counts.csv" = {{ key = ["id"], log = false, sep = ";"{} }}\n'
    assert load(files, table.format(""))[0] == 0
    code, answer = load(files, table.format(', columns = { n = "integer" }'))
    assert code == 1
    assert answer["raw_files.counts"]["reason"] == (
        "column n has changed its type from text to integer, and no change log keeps its values, so a "
        'person drops it and the next run adds it anew: ALTER TABLE "raw_files"."counts" DROP COLUMN "n"')


def test_a_retired_or_gone_column_keeps_in_the_record_the_type_the_source_last_delivered(erp):  # story 34
    erp.source("create table amounts (id int primary key, a bigint, b bigint)")
    erp.source("insert into amounts values (1, 12, 13)")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"] }\n'))
    ok(erp)
    erp.source("alter table amounts alter a type integer, alter b type integer")  # narrowed: the target keeps bigint
    again(erp)
    erp.source("alter table amounts alter a type text, drop column b")
    again(erp)
    assert erp.target('select "column", type, source_type, mirror from _rowvioli.columns where "column" <> %s '
                      "order by 1", ["id"]) == [("a", "text", "text", True),
                                                (f"a__{max_run(erp)}", "bigint", "integer", False),
                                                ("b", "bigint", "integer", False)]
    log_replays(erp, "raw_erp.amounts")


FILE = "select relfilenode from pg_class where oid = 'raw_erp.amounts'::regclass"


@pytest.mark.parametrize("before, after, kept, value, widened, rewritten", [
    ("numeric(12,2)", "numeric(14,2)", "1.50", "123456789012.5", "numeric(14,2)", False),  # B2
    ("numeric(12,2)", "numeric(12,4)", "1.50", "1.2345", "numeric(14,4)", True),  # B3: 10 before the point, 4 after
    ("integer", "numeric(12,2)", "1", "1.5", "numeric(12,2)", True),  # B5: an integer counts as 10 digits
    ("date", "timestamp", "2024-01-01", "2024-01-01 12:30", "timestamp without time zone", True),  # B7
    ("real", "double precision", "0.5", "0.1", "double precision", True),
])
def test_B2_B3_B5_B7_a_type_of_the_same_family_is_kept_while_the_values_fit_and_widened_to_hold_both(
        erp, before, after, kept, value, widened, rewritten):
    amounts(erp, before, f"(1, '{kept}')")
    erp.source(f"alter table amounts alter a type {after}")
    file = erp.target(FILE)
    again(erp)
    assert types(erp, "a") == [before] * 2
    erp.source(f"update amounts set a = '{value}'")
    again(erp)
    assert types(erp, "a") == [widened] * 2
    assert erp.target("select a::text from raw_erp.amounts") == erp.source("select a::text from amounts")
    assert (erp.target(FILE) != file) == rewritten  # more digits before the point alone rewrite nothing
    log_replays(erp, "raw_erp.amounts")


ANOTHER_KEY = '"public.customers" = { key = ["customer_no", "name"] }\n'


def test_C7_a_key_column_widened_in_the_run_that_changes_the_key_keeps_the_history(erp):
    ok(erp)
    before = erp.target("select loaded_at from _rowvioli.tables")[0][0], rows(erp.target, MIRROR)
    apply(erp, definition(erp, ANOTHER_KEY))
    erp.source("alter table customers alter customer_no type bigint")
    erp.source("insert into customers values (3000000000, 'Dora', 'Ulm')")
    after = again(erp), rows(erp.source, "select customer_no, name, city from customers")
    assert types(erp, "customer_no", "raw_erp.customers") == ["bigint", "bigint"]
    assert rows(erp.target, MIRROR) == after[1]
    for moment, mirror in (before, after):
        assert at(erp, moment) == mirror, moment
    log_replays(erp)


def test_a_column_of_another_family_in_the_run_that_changes_the_key_keeps_its_old_values_in_the_log(erp):
    ok(erp)
    first = erp.target("select loaded_at from _rowvioli.tables")[0][0]
    old = rows(erp.target, MIRROR)
    apply(erp, definition(erp, ANOTHER_KEY))
    erp.source("alter table customers alter city type integer using length(city)")
    seam = again(erp)
    run = max_run(erp)
    then = f"select customer_no, name, city__{run} from raw_erp.customers__history where _valid_from <= %s and " \
           "(_valid_to > %s or _valid_to is null)"
    assert rows(lambda q: erp.target(q, [first, first]), then) == old
    assert rows(lambda q: erp.target(q, [seam, seam]), "select customer_no, name, city from raw_erp.customers__history"
                " where _valid_from <= %s and (_valid_to > %s or _valid_to is null)") \
        == rows(erp.source, "select customer_no, name, city from customers")
    assert types(erp, "city", "raw_erp.customers") == ["integer", "integer"]
    # the D of every old row carries its old value under the retired name, the I of every new one the new value
    log = f"select _op, customer_no, city__{run}, city from raw_erp.customers__log where _run = {run}"
    assert rows(erp.target, log) == sorted([("D", n, c, None) for n, _, c in old]
                                           + [("I", n, None, c and len(c)) for n, _, c in old], key=repr)
    log_replays(erp)


def slow_index(rv, table, column):
    """A consumer's index on `table` whose function waits as long as public.pause says, per row it indexes."""
    rv.target("create table if not exists public.pause (seconds float); insert into public.pause values (0)")
    rv.target("create or replace function public.slow(v anyelement) returns anyelement immutable language plpgsql "
              "as $$ begin perform pg_sleep(seconds) from public.pause; return v; end $$")
    rv.target(f"create index on {table} (public.slow({column}))")


@pytest.mark.parametrize("change, step", [
    ("alter table customers drop column city",
     'writing a row of the change log for every row of raw_erp.customers that had a value in city; raise max_seconds '
     "once, until a run has written them"),
    ("key", 'replacing raw_erp.customers under the key (customer_no, name), with a D and an I in the change log for '
            "every row; raise max_seconds once, until a run has replaced it"),
    ("alter table customers rename city to town",
     "comparing city with town in every row of raw_erp.customers to prove a rename; raise max_seconds once, until a "
     "run has proven it")])
def test_a_run_ended_after_max_seconds_in_a_long_step_of_a_change_says_which_rolls_back_and_the_next_finishes(
        erp, change, step):  # decision 54, ticket 14 of schema changes
    erp.source("insert into customers select g, 'n' || g, 'c' || (g % 7) from generate_series(4, 30) g")
    table = '"public.customers" = {{ key = [{}], max_seconds = {} }}\n'
    apply(erp, definition(erp, table.format('"customer_no"', 3)))
    ok(erp)
    before = rows(erp.target, MIRROR), rows(erp.target, "select * from raw_erp.customers__log")
    holder = None
    if change == "key":  # the mirror's rows are written anew
        slow_index(erp, "raw_erp.customers", "customer_no")
        apply(erp, definition(erp, table.format('"customer_no", "name"', 3)))
    elif "drop" in change:  # the change log gets a row per row
        slow_index(erp, "raw_erp.customers__log", "customer_no")
    else:  # the proof reads every row of the mirror, which a consumer holds meanwhile
        holder = psycopg.connect(erp.target_url)
        holder.execute("lock table raw_erp.customers in access exclusive mode")
    if holder is None:
        erp.target("update public.pause set seconds = 0.3")  # 9 s for the 30 rows
    if change != "key":
        erp.source(change)
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    if holder:
        holder.close()
    assert reason == f"ended after max_seconds = 3 while {step}"
    assert (rows(erp.target, MIRROR), rows(erp.target, "select * from raw_erp.customers__log")) == before
    if holder is None:  # the next run's rows go through the index at once
        erp.target("update public.pause set seconds = 0")
    apply(erp, definition(erp, table.format('"customer_no", "name"' if change == "key" else '"customer_no"', 30)))
    again(erp)
    log_replays(erp)


def test_a_short_step_after_a_long_one_that_a_consumer_holds_up_names_no_step(erp):
    """The long step said its end, so a short step after it that a consumer holds up is not blamed on it: the run
    does not wait for it while it holds the mirror, and after ten seconds of tries it says what was in use (ticket 15)."""
    erp.source("insert into customers select g, 'n' || g, 'c' || (g % 7) from generate_series(4, 30) g")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], max_seconds = 30 }\n'))
    ok(erp)
    erp.source("alter table customers drop column city")  # a row of the change log per row: a long step
    erp.target("update _rowvioli.tables set requested_at = now()")
    holder = psycopg.connect(erp.target_url)
    try:  # the record of the columns, after the rows, waits for it; reading it does not
        holder.execute("lock table _rowvioli.columns__log in exclusive mode")
        reason = failed(erp)
    finally:
        holder.close()
    assert reason.startswith("raw_erp.customers, its change log and its history view were held by this run when an "
                             "object it needed was in use"), reason
    again(erp)
    log_replays(erp)


# a value in its own text for every type a text column takes in place (plan.IN_PLACE), which the connector gives its
# own type (connectors/postgres.py NAMED): the test below keeps the three lists one
IN_PLACE = {
    "numeric": "1.50", "numeric(10,2)": "1.50", "inet": "10.0.0.1/8", "cidr": "10.0.0.0/8",
    "macaddr": "08:00:2b:01:02:03", "macaddr8": "08:00:2b:01:02:03:04:05", "bit varying": "101",
    "time with time zone": "10:00:00+02", "tsvector": "'a' 'b'", "tsquery": "'a' & 'b'", "pg_lsn": "16/B374D848",
    "xid8": "42", "int4range": "[1,3)", "int4multirange": "{[1,3),[5,7)}", "int8range": "[1,3)",
    "int8multirange": "{[1,3)}", "numrange": "[1.5,3)", "nummultirange": "{[1.5,3)}",
    "daterange": "[2024-01-01,2024-02-01)", "datemultirange": "{[2024-01-01,2024-02-01)}",
    "tsrange": '["2024-01-01 10:00:00","2024-01-02 00:00:00")',
    "tsmultirange": '{["2024-01-01 10:00:00","2024-01-02 00:00:00")}',
    "tstzrange": '["2024-01-01 10:00:00+00","2024-01-02 00:00:00+00")',
    "tstzmultirange": '{["2024-01-01 10:00:00+00","2024-01-02 00:00:00+00")}'}


def test_the_types_a_text_column_takes_in_place_are_those_the_connector_names_and_have_a_value_here(rv):
    # a type taken out of one list, or added to one, fails here (the review of 0.10.1: pg_lsn out of IN_PLACE stayed
    # green)
    from rowvioli.connectors.postgres import NAMED
    from rowvioli.plan import IN_PLACE as admits
    known = [t for (t,) in rv.target("select format_type(oid, null) from pg_type where typnamespace = "
                                     "'pg_catalog'::regnamespace and typtype in ('b', 'r', 'm') and typelem = 0")]
    named = [t for (t,) in rv.target("select format_type(t::regtype, null) from unnest(%s::text[]) t",
                                     [sorted(set(NAMED.values()))])]
    assert sorted(t for t in known if admits.fullmatch(t)) == sorted([*named, "numeric"])
    assert sorted(t for t in IN_PLACE if not t.startswith("numeric(")) == sorted([*named, "numeric"])
    assert all(admits.fullmatch(t) for t in IN_PLACE)


@pytest.mark.parametrize("log", [True, False])
@pytest.mark.parametrize("brackets", ["", "[]"])
@pytest.mark.parametrize("type", IN_PLACE)
def test_a_text_column_takes_each_type_it_may_in_place_with_its_values(erp, type, brackets, log):
    erp.source(f"create table amounts (id int primary key, a text{brackets})")
    if brackets:  # an array in two dimensions, with a null
        erp.source("insert into amounts values (1, array[[%s, null], [%s, %s]]), (2, null)", [IN_PLACE[type]] * 3)
    else:
        erp.source("insert into amounts values (1, %s), (2, null)", [IN_PLACE[type]])
    apply(erp, definition(erp, f'"public.amounts" = {{ key = ["id"]{"" if log else ", log = false"} }}\n'))
    ok(erp)  # a text mirror, as 0.9.3 left one of these types
    erp.source(f"alter table amounts alter a type {type}{brackets} using a::{type}{brackets}")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.amounts"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                               "deleted": 0}
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'a' and attrelid "
                      "= any(array[to_regclass('raw_erp.amounts'), to_regclass('raw_erp.amounts__log')])") \
        == [(type + brackets,)] * (2 if log else 1)
    assert erp.target("select id, a::text from raw_erp.amounts order by id") == \
        erp.source("select id, a::text from amounts order by id")
    if log:  # no column retired: the values stay where they were
        assert [c for (c,) in erp.target("select attname from pg_attribute where attrelid = "
                                         "'raw_erp.amounts__log'::regclass and attnum > 0 and not attisdropped")] \
            == ["_run", "_op", "_loaded_at", "id", "a"]
        log_replays(erp, "raw_erp.amounts")


def test_a_text_column_whose_value_does_not_cast_does_not_take_another_that_casts_with_it(erp):
    # a test auditor's: the check fell back to none for both when one did not cast. Reached on Postgres 14 and 15,
    # where the cast raises; from 16 pg_input_is_valid tells each column without an error
    erp.source("create table amounts (id int primary key, a text, b text); "
               "insert into amounts values (1, 'x', '10.0.0.5'), (2, '::1', '::2')")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"] }\n'))
    ok(erp)
    erp.source("update amounts set a = '10.0.0.1' where id = 1")  # the change log keeps the x, which does not cast
    again(erp)
    erp.source("alter table amounts alter a type inet using a::inet, alter b type inet using b::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    run = max_run(erp)
    assert types(erp, "a") == types(erp, "b") == ["inet", "inet"]
    assert [c for (c,) in erp.target("select attname from pg_attribute where attrelid = 'raw_erp.amounts__log'"
                                     "::regclass and attnum > 0 and not attisdropped")] \
        == ["_run", "_op", "_loaded_at", "id", f"a__{run}", "b", "a"]  # a goes and comes, b is cast in place


def test_a_cancel_while_the_values_are_cast_fails_the_run_and_is_not_taken_for_a_value_that_does_not_cast(
        monkeypatch):
    from rowvioli import plan

    class Cancel(Exception):
        sqlstate = "57014"

    def sql(conn, query, params=None):
        if "server_version_num" in query:
            return [(True,)]
        raise Cancel("canceling statement due to user request")
    monkeypatch.setattr(plan, "sql", sql)
    with pytest.raises(Cancel):
        plan.casts(None, '"raw_erp"."amounts"', [("a", "inet"), ("b", "inet")])


def test_a_type_of_ones_own_named_as_one_of_postgres_arrives_as_its_text(erp):
    # the connector's catalogue takes only pg_catalog's types by name: a composite named inet is no inet
    erp.source("create type public.inet as (x int); create table amounts (id int primary key, a public.inet); "
               "insert into amounts values (1, row(5))")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"] }\n'))
    ok(erp)
    assert types(erp, "a") == ["text", "text"]
    assert erp.target("select a from raw_erp.amounts") == [("(5)",)]


class Refused(Exception):
    def __init__(self, sqlstate):
        super().__init__(f"SQLSTATE {sqlstate}")
        self.sqlstate = sqlstate


@pytest.mark.parametrize("alter, probe, said", [("57014", None, "57014"), ("08006", None, "08006"),
                                               ("22P02", "57014", "57014"), ("22P02", "22P02", "a value")])
def test_staging_names_a_column_only_where_postgres_refused_a_value_of_it(monkeypatch, alter, probe, said):
    # a review's: a cancel or a timeout while the staging table was typed, and another on the probe, read as a value
    from rowvioli import stage

    def sql(conn, query, params=None):
        raise Refused(alter if query.startswith("ALTER") else probe)
    monkeypatch.setattr(stage, "sql", sql)
    monkeypatch.setattr(stage.target, "SERVER_VERSION", 140000)  # Postgres 14 or 15, which have no pg_input_is_valid
    with pytest.raises(Exception) as e:
        stage.cast_staged(None, {"source_table": "public.amounts", "type": "lab"},
                         ['ALTER "a" TYPE inet USING "a"::inet'], {"a": "inet"})
    assert (str(e.value).startswith("public.amounts: column a has a value") if said == "a value"
            else getattr(e.value, "sqlstate", None) == said), str(e.value)


@pytest.mark.parametrize("connector, asked", [("postgres", False), ("lab", True)])
def test_the_staged_values_are_asked_before_their_cast_only_of_a_connector_other_than_postgres(monkeypatch, connector,
                                                                                              asked):
    # a review's: a scan of every run of every table with a numeric, an array or an inet column, for the postgres
    # connector, whose text is the source's own output of the type
    from rowvioli import stage
    sent = []
    monkeypatch.setattr(stage, "sql", lambda conn, query, params=None: sent.append(query) or [(True,)])
    monkeypatch.setattr(stage.target, "SERVER_VERSION", 160000)
    stage.cast_staged(None, {"source_table": "public.amounts", "type": connector},
                     ['ALTER "a" TYPE inet USING "a"::inet'], {"a": "inet"})
    assert [q.startswith("SELECT bool_and(pg_input_is_valid") for q in sent] == [True] * asked + [False]


@pytest.mark.parametrize("stated", [True, False])
def test_a_text_column_renamed_and_retyped_in_one_run_is_never_cast_in_place(erp, stated):
    # a review's: with the guard on a rename's old name gone from the cast list, could such a column be cast in place?
    erp.source("create table hosts (id int primary key, ip text); insert into hosts values (1, '10.0.0.1'), (2, '::1')")
    apply(erp, definition(erp, '"public.hosts" = { key = ["id"] }\n'))
    ok(erp)
    first = erp.target("select loaded_at from _rowvioli.tables where target_table = 'hosts'")[0][0]
    erp.source("alter table hosts rename ip to addr; alter table hosts alter addr type inet using addr::inet")
    renamed = ', renamed = { addr = "ip" }' if stated else ""
    apply(erp, definition(erp, f'"public.hosts" = {{ key = ["id"]{renamed} }}\n'))
    erp.target("update _rowvioli.tables set requested_at = now()")
    if stated:
        assert failed(erp) == ("column ip is renamed addr in the table's definition, but text and inet are types of "
                               "two families, so their values are not the same: take addr out of renamed")
        return
    ok(erp)  # ip goes, addr comes
    second = erp.target("select loaded_at from _rowvioli.tables where target_table = 'hosts'")[0][0]
    assert erp.target("select id, addr::text from raw_erp.hosts order by id") == \
        erp.source("select id, addr::text from hosts order by id")
    assert erp.target("select id, ip, addr::text from raw_erp.hosts__history where _valid_from <= %s and "
                      "(_valid_to > %s or _valid_to is null) order by id", [first + (second - first) / 2] * 2) == [
        (1, "10.0.0.1", None), (2, "::1", None)]
    log_replays(erp, "raw_erp.hosts")


@pytest.mark.parametrize("type, value", [("tsvector", "a" * 2100), ("tsquery", "a & | !")])
def test_a_value_whose_cast_raises_outside_class_22_goes_and_comes_on_every_version(erp, type, value):
    # a word too long (54000), a syntax error (42601): Postgres 14 and 15 raise them in the cast, 16 tells them by
    # pg_input_is_valid; neither fails the run with the server's words
    erp.source("create table amounts (id int primary key, a text)")
    erp.source("insert into amounts values (1, %s)", [value])
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"] }\n'))
    ok(erp)
    erp.source(f"alter table amounts alter a type {type} using 'b'::{type}")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert types(erp, "a") == [type, type]
    assert erp.target(f"select a__{max_run(erp)} = %s from raw_erp.amounts__log where _run < {max_run(erp)}",
                      [value]) == [(True,)]


@pytest.mark.parametrize("before, after, value, widened", [
    ("integer", "bigint", "3000000000", "bigint"), ("smallint", "integer", "-40000", "integer"),
    ("numeric(5,2)", "numeric(12,2)", "123456.78", "numeric(12,2)"), ("numeric(5,2)", "numeric(12,2)", "NaN", None)])
def test_a_value_out_of_the_range_of_the_kept_type_widens_it_and_writes_nothing_to_the_targets_server_log(
        erp, before, after, value, widened):
    # a host's: every run of a 0.9.3 mirror whose integer column got an oid above 2^31 wrote "integer out of range"
    column = f"a_{uuid.uuid4().hex[:8]}"
    erp.source(f"create table amounts (id int primary key, {column} {before})")
    erp.source("insert into amounts values (1, 1)")
    apply(erp, definition(erp, '"public.amounts" = { key = ["id"] }\n'))
    ok(erp)
    erp.source(f"alter table amounts alter {column} type {after}")
    erp.source(f"update amounts set {column} = %s", [value])
    again(erp)
    again(erp)
    assert types(erp, column) == [widened or before] * 2
    assert erp.target(f"select {column}::text from raw_erp.amounts") == \
        erp.source(f"select {column}::text from amounts")
    lines = subprocess.run(["docker", "logs", os.environ["ROWVIOLI_TEST_SERVERS"].split(",")[1]], capture_output=True,
                         text=True).stderr
    assert column not in lines


@pytest.mark.parametrize("log", [True, False])
def test_a_text_column_of_a_table_without_a_key_takes_its_type_in_place_and_writes_no_row(erp, log):
    # an upgrade host's: every row was deleted and inserted again in that run, though no value changed
    erp.source("create table hosts (ip text, n int); insert into hosts values ('10.0.0.1', 1), ('::1', 2), "
               "('::1', 2), (null, 3)")
    apply(erp, definition(erp, f'"public.hosts" = {{{"" if log else " log = false "}}}\n'))
    ok(erp)
    erp.source("alter table hosts alter ip type inet using ip::inet")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.hosts"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                             "deleted": 0}
    erp.source("insert into hosts values ('10.0.0.9', 4)")  # a widening with a row that comes keeps the others too
    erp.source("alter table hosts alter n type bigint")
    erp.source("insert into hosts values ('10.0.0.9', 5000000000)")
    assert run(erp, "erp")[1]["tables"]["raw_erp.hosts"] == {"status": "ok", "inserted": 2, "updated": 0,
                                                             "deleted": 0}
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'ip' and attrelid "
                      "= any(array[to_regclass('raw_erp.hosts'), to_regclass('raw_erp.hosts__log')])") \
        == [("inet",)]  # a table without a key has no change log, also with log = true
    assert erp.target("select ip::text, n from raw_erp.hosts order by 2, 1") == \
        erp.source("select ip::text, n from hosts order by 2, 1")
