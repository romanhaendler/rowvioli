"""A column goes and comes back: the mirror follows the source, the change log keeps what was (spec tests, stage 2;
the numbers are those of `.scratch/schema-changes/cases.md`)."""
import json
import re
import time

import psycopg
import pytest

from conftest import until
from test_checks import MIRROR, UNPUBLISHED, failed
from test_columns import LAST, heard, listen
from test_history import LOADED_AT, again
from test_run import apply, definition, erp, ok, rows  # noqa: F401 (erp is a fixture)
from test_secrets import lab


def columns(rv, table="raw_erp.customers"):
    return [c for (c,) in rv.target("select attname from pg_attribute where attrelid = %s::regclass and attnum > 0 "
                                    "and not attisdropped order by attnum", [table])]


def log_replays(rv, table="raw_erp.customers"):
    """The invariant: the change log replayed from the last change of key, the latest version of each key without the
    D rows, gives the mirror, by the query of docs/target.md (ticket 17, E1). The comment on _op says when the key
    changed last."""
    key = ", ".join(f'"{k}"' for (k,) in rv.target(
        "select a.attname from pg_index i join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey) "
        "where i.indrelid = %s::regclass and i.indisprimary", [table]))
    names = ", ".join(f'"{c}"' for c in columns(rv, table))
    [(keys,)] = rv.target("select col_description(%s::regclass, (select attnum from pg_attribute where attrelid = "
                          "%s::regclass and attname = '_op'))", [f"{table}__log"] * 2)
    since = json.loads(keys)[-1].get("from") if keys else None
    stretch = "_loaded_at > %s or _loaded_at = %s and _op = 'I'" if since else "true"
    replay = rows(lambda q: rv.target(q, [since, since] if since else None),
                  f"select {names} from (select distinct on ({key}) _op, {names} from only {table}__log where {stretch} "
                  f"order by {key}, _loaded_at desc, _op = 'D') r where _op <> 'D'")
    assert replay == rows(rv.target, f"select {names} from {table}")


LOG = "select _op, customer_no, city from raw_erp.customers__log where _run = (select max(run) from _rowvioli.runs) " \
      "order by customer_no"
CITY = "select city, _valid_from, _valid_to from raw_erp.customers__history where customer_no = 1 order by _valid_from"


def test_A5_a_column_gone_from_the_source_leaves_the_mirror_and_its_values_stay_in_the_change_log(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    places = erp.target("select customer_no, ctid::text from raw_erp.customers order by 1")
    erp.source("alter table customers drop column city")
    second = again(erp)
    assert columns(erp) == ["customer_no", "name"]
    assert "city" in columns(erp, "raw_erp.customers__log")
    # one U for every row that had a value (Cleo had none), which ends the version that had it
    assert erp.target(LOG) == [("U", 1, None), ("U", 2, None)]
    assert erp.target(CITY) == [("Bonn", first, second), (None, second, None)]
    # story 5: the mirror's rows are not rewritten for it
    assert erp.target("select customer_no, ctid::text from raw_erp.customers order by 1") == places
    assert erp.target(COUNTS) == [(0, 0, 0)]  # the counts are the mirror's rows (H1 saw ~60 for 3 rows changed)
    assert erp.target(LAST) == [("U", "city", False, "source", None)]
    log_replays(erp)


COUNTS = "select inserted, updated, deleted from _rowvioli.runs order by run desc limit 1"


def test_a_column_a_person_dropped_from_the_mirror_before_the_run_that_follows_the_source_is_closed_in_the_log(erp):
    ok(erp)  # ticket 17, M3: the history showed its last values as current for good
    first = erp.target(LOADED_AT)[0][0]
    erp.source("alter table customers drop column city")
    erp.target("alter table raw_erp.customers drop column city")
    erp.source("update customers set name = 'Bert2' where customer_no = 2")  # a row this run writes anyway
    second = again(erp)
    assert erp.target(LOG) == [("U", 1, None), ("U", 2, None)]
    assert erp.target(CITY) == [("Bonn", first, second), (None, second, None)]
    assert erp.target("select count(*) from raw_erp.customers__history where _valid_to is null and city is not null") \
        == [(0,)]
    assert erp.target(COUNTS) == [(0, 1, 0)]
    assert erp.target(LAST) == [("U", "city", False, "hand", None)]
    log_replays(erp)
    third = again(erp)  # once
    assert erp.target("select count(*) from raw_erp.customers__log where _loaded_at = %s", [third]) == [(0,)]


@pytest.mark.parametrize("by_hand, source", [
    ("retyped", "update customers set city = null where customer_no = 1"),  # the way out of G4 (ticket 18)
    ("retyped", "update customers set city = 'Ulm' where customer_no = 1"),
    ("retyped", None),
    ("retyped", "alter table customers alter city type int using nullif(length(city), 4)"),
    ("dropped", None),
    ("dropped", "update customers set city = null where customer_no = 1"),
    ("dropped before the record", "update customers set city = null where customer_no = 1"),
    ("dropped before the record", "alter table customers alter city type int using nullif(length(city), 4)")])
def test_a_column_a_person_dropped_from_the_mirror_that_the_source_keeps_is_closed_in_the_log_and_comes_back(
        erp, by_hand, source):
    ok(erp)  # ticket 18: the source's values came against null, and a null left the change log's last value current
    moments = [(erp.target(LOADED_AT)[0][0], rows(erp.target, MIRROR))]
    if by_hand == "retyped":
        erp.target("alter table raw_erp.customers alter city type int using length(city)")
        erp.target("update _rowvioli.tables set requested_at = now()")
        drop = re.search(r"(ALTER TABLE .*)$", failed(erp))[1]
    else:
        drop = 'ALTER TABLE "raw_erp"."customers" DROP COLUMN "city"'
    if source:
        erp.source(source)
    erp.target(drop)
    if by_hand == "dropped before the record":  # a table last loaded by a program that kept none (before version 4)
        erp.target("delete from _rowvioli.columns where target_table = 'customers'")
    moments.append((again(erp), rows(erp.target, MIRROR)))
    assert rows(erp.target, MIRROR) == rows(erp.source, "select * from customers")
    log_replays(erp)
    retired = [c for c in columns(erp, "raw_erp.customers__log") if c.startswith("city__")]
    for i, (moment, mirror) in enumerate(moments):  # the history at every moment is the mirror then
        city = retired[0] if retired and not i else "city"
        assert rows(lambda q: erp.target(q, [moment, moment]), f"select customer_no, name, {city} from "
                    "raw_erp.customers__history where _valid_from <= %s and (_valid_to > %s or _valid_to is null)") \
            == mirror, i
    for c in retired:  # a retired column has no current value
        assert erp.target(f'select count(*) from raw_erp.customers__history where _valid_to is null and "{c}" is not '
                          "null") == [(0,)]
    third = again(erp)  # once
    assert erp.target("select count(*) from raw_erp.customers__log where _loaded_at = %s", [third]) == [(0,)]


def test_two_columns_a_person_dropped_from_the_mirror_close_a_row_that_had_a_value_in_only_one(erp):
    ok(erp)  # customer 3 has a name and no city: the closing U is written for a value in any of the columns
    erp.source("alter table customers drop column name, drop column city")
    erp.target("alter table raw_erp.customers drop column name, drop column city")
    again(erp)
    assert erp.target("select _op, customer_no from raw_erp.customers__log where _run = (select max(run) from "
                      "_rowvioli.runs) order by customer_no") == [("U", 1), ("U", 2), ("U", 3)]


def test_a_column_a_person_dropped_is_closed_by_the_latest_version_of_a_key_the_i_not_the_d_of_one_moment(erp):
    ok(erp)  # a change of key writes a D and an I of one key at one _loaded_at: the I, whose city is null here, is latest
    erp.source("update customers set city = null where customer_no = 1")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no", "name"] }\n'))
    again(erp)
    erp.source("alter table customers drop column city")
    erp.target("alter table raw_erp.customers drop column city")
    again(erp)
    assert erp.target("select _op, customer_no from raw_erp.customers__log where _run = (select max(run) from "
                      "_rowvioli.runs) order by customer_no") == [("U", 2)]


def test_a_column_a_person_dropped_without_a_value_to_close_sends_the_change_log_no_statement(erp):
    erp.source("update customers set city = null")
    ok(erp)  # a consumer's statement trigger fires for a change alone (docs/target.md)
    erp.target("create table calls (op text); create function note() returns trigger language plpgsql as "
               "$$ begin insert into public.calls values (tg_op); return null; end $$; "
               "create trigger note after insert on raw_erp.customers__log for each statement execute function note()")
    erp.source("alter table customers drop column city")
    erp.target("alter table raw_erp.customers drop column city")
    again(erp)
    assert erp.target(LAST) == [("U", "city", False, "hand", None)]
    assert erp.target("select * from calls") == []


@pytest.mark.parametrize("table", ['{ key = ["customer_no"], log = false }', "{}", "begins"])
def test_A5_without_a_change_log_a_gone_column_stops_the_run_and_says_how_to_drop_it(erp, table):
    if table == "begins":  # the first run onto a table it did not create, whose change log begins (ticket 17, M5)
        erp.target("create schema raw_erp; create table raw_erp.customers (customer_no int primary key, name text, "
                   "city text); insert into raw_erp.customers values (1, 'Anna', 'Bonn')")
    else:
        apply(erp, definition(erp, f'"public.customers" = {table}\n'))
        ok(erp)
    before = rows(erp.target, MIRROR)
    erp.source("alter table customers drop column city")
    erp.target("update _rowvioli.tables set requested_at = now()")
    # a table rowvioli has not published is never told to drop a column (a target_table naming a consumer's table)
    assert failed(erp) == ("column city is missing in the source, and no change log keeps its values, "
                           'so a person drops it: ALTER TABLE "raw_erp"."customers" DROP COLUMN "city"'
                           if table != "begins" else UNPUBLISHED.format("column city is not in the source"))
    assert rows(erp.target, MIRROR) == before


def test_without_a_change_log_the_drop_a_stop_names_says_what_goes_with_the_column(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log = false }\n'))
    ok(erp)  # followed literally, the drop took a consumer's unique index and grants on it without a word
    erp.target("create unique index city_once on raw_erp.customers (city); grant select (city) on raw_erp.customers "
               "to public")
    erp.source("alter table customers drop column city, alter name type int using null")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "column city is missing in the source, column name has changed its type from text to integer, and no change "
        "log keeps their values, so a person drops them and the next run adds those whose type changed anew: ALTER "
        'TABLE "raw_erp"."customers" DROP COLUMN "city", DROP COLUMN "name"; dropping column city drops index '
        "raw_erp.city_once, the grant of SELECT to public too")


@pytest.mark.parametrize("gone", [False, True])  # with a column that goes, whose rows the update in place keeps
def test_a_row_a_person_deletes_from_the_mirror_while_the_run_compares_is_back_with_its_update(erp, gone):
    ok(erp)  # ticket 18: the update in place changed no row, the change log said U, and the mirror lacked the row
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    if gone:
        erp.source("alter table customers drop column name")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as person:  # lets the run compare and holds it before it writes
        person.execute("lock table raw_erp.customers in share row exclusive mode")
        worker = erp.start("run")
        until(lambda: erp.target("select 1 from pg_locks where not granted and mode = 'RowExclusiveLock' and relation "
                                 "= 'raw_erp.customers'::regclass") if not gone else  # its own lock it tries again
              erp.target("select 1 from pg_stat_activity where datname = current_database() "
                         "and (query like 'LOCK TABLE%' or query = 'ROLLBACK')"))
        # customer 2 differs only in the column that went, the change log's U alone
        person.execute(f"delete from raw_erp.customers where customer_no in (1{', 2' * gone})")
    assert worker.wait(timeout=30) == 0
    assert rows(erp.target, MIRROR) == rows(erp.source, "select * from customers")
    log_replays(erp)
    assert erp.target("select inserted, updated, deleted from _rowvioli.runs order by run desc limit 1") == [
        (0, 1 + gone, 0)]


def test_a_column_goes_in_the_run_that_changes_deletes_and_inserts_rows(erp):  # story 4
    ok(erp)
    erp.source("alter table customers drop column city")
    erp.source("update customers set name = 'Anna2' where customer_no = 1")
    erp.source("delete from customers where customer_no = 2")
    erp.source("insert into customers values (4, 'Dora')")
    again(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select * from customers")
    assert erp.target(LOG) == [("U", 1, None), ("D", 2, "Essen"), ("I", 4, None)]
    assert erp.target(COUNTS) == [(1, 1, 1)]
    erp.source("alter table customers drop column name")  # a U in the log for each row, none in the mirror
    erp.source("update customers set customer_no = 5 where customer_no = 4")
    again(erp)
    assert erp.target(COUNTS) == [(1, 0, 1)]
    log_replays(erp)


def test_a_column_a_person_added_to_the_mirror_is_never_dropped_and_stops_the_run(erp):  # story 8, cases G1
    ok(erp)
    erp.target("alter table raw_erp.customers add column memo text")
    erp.target("update raw_erp.customers set memo = 'mine'")
    erp.target("update _rowvioli.tables set requested_at = now()")
    # the way out keeps the values: a column added to the change log too would leave the mirror and its values with it
    assert failed(erp) == ("column memo of the mirror is not in the change log, so it is not known to be from the "
                           "source; drop it from the mirror, after copying its values into a table of your own if "
                           "they are to be kept: CREATE TABLE <a table of yours> AS SELECT \"customer_no\", \"memo\" "
                           'FROM "raw_erp"."customers"; ALTER TABLE "raw_erp"."customers" DROP COLUMN "memo"')
    assert erp.target("select distinct memo from raw_erp.customers") == [("mine",)]
    erp.target('CREATE TABLE public.my_memos AS SELECT "customer_no", "memo" FROM "raw_erp"."customers"; '
               'ALTER TABLE "raw_erp"."customers" DROP COLUMN "memo"')  # the way out as the reason says it
    again(erp)
    assert erp.target("select distinct memo from public.my_memos") == [("mine",)]
    assert columns(erp) == ["customer_no", "name", "city"]
    log_replays(erp)


def test_a_table_stuck_on_a_column_missing_in_the_source_resolves_with_the_first_run(erp):  # story 45, cases E12
    ok(erp)
    erp.source("alter table customers drop column city")
    # as a run of the version before left it, failing for a while
    erp.target("update _rowvioli.tables set reason = 'column city is missing in the source', attempts = 3, "
               "requested_at = now()")
    ok(erp)
    assert erp.target("select status, attempts, reason from _rowvioli.status") == [("ok", 0, None)]
    assert columns(erp) == ["customer_no", "name"]
    log_replays(erp)


def test_A6_a_gone_column_a_consumers_view_reads_stops_the_run_naming_the_view_and_nothing_is_published(erp):
    ok(erp)
    erp.target("create schema reporting")
    erp.target("create view reporting.by_city as select city, count(*) from raw_erp.customers group by city")
    before = rows(erp.target, MIRROR), erp.target("select count(*) from raw_erp.customers__log")
    erp.source("alter table customers drop column city")
    erp.source("update customers set name = 'Anna2' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    listener = listen(erp)
    reason = failed(erp)
    assert reason.startswith("column city is gone from the source and would leave the mirror raw_erp.customers, but "
                             "view reporting.by_city depends on column city of table raw_erp.customers"), reason
    assert (rows(erp.target, MIRROR), erp.target("select count(*) from raw_erp.customers__log")) == before
    assert erp.target("select count(*) from _rowvioli.columns__log where _op <> 'I'") == [(0,)]
    assert heard(listener) == []
    listener.close()
    erp.target("drop view reporting.by_city")  # the way out
    again(erp)
    assert columns(erp) == ["customer_no", "name"]
    log_replays(erp)


def test_D6_a_view_on_the_history_view_stops_a_change_of_any_column_and_is_named(erp):  # story 41
    ok(erp)
    erp.target("create view public.names as select customer_no, name from raw_erp.customers__history")
    erp.source("alter table customers drop column city")  # a column the view does not read
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith("the columns of raw_erp.customers change, but view public.names depends on view "
                             "raw_erp.customers__history: change or drop that"), reason
    assert columns(erp) == ["customer_no", "name", "city"]
    erp.target("drop view public.names")  # the way out
    again(erp)
    log_replays(erp)


def test_a_consumers_event_trigger_that_needs_the_search_path_sees_the_run_change_columns(erp):
    ok(erp)  # a trigger on every change of a table's definition, whose function finds its table on the search path
    erp.target("create table public.changes (tag text);"
               "create function public.note() returns event_trigger language plpgsql as "
               "$$ begin insert into public.changes values (tg_tag); end $$;"
               "create event trigger note on ddl_command_end execute function public.note()")
    erp.source("alter table customers drop column city")
    again(erp)
    assert columns(erp) == ["customer_no", "name"]
    assert ("ALTER TABLE",) in erp.target("select tag from public.changes")
    log_replays(erp)


def test_a_stop_names_every_object_in_the_way_through_the_layers_so_one_round_of_work_clears_it(erp):  # P20
    ok(erp)
    erp.target("create view public.v1 as select customer_no, name from raw_erp.customers__history;"
               "create view public.v2 as select * from public.v1; create view public.v3 as select * from public.v2;"
               "create materialized view public.m as select customer_no, city from raw_erp.customers;"
               "create view public.w as select city from raw_erp.customers")
    erp.source("alter table customers drop column city")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason == ("the columns of raw_erp.customers change, but view public.v1 depends on view "
                      "raw_erp.customers__history; view public.v2 depends on view public.v1; view public.v3 depends "
                      "on view public.v2; and column city is gone from the source and would leave the mirror "
                      "raw_erp.customers, but materialized view public.m depends on column city of table "
                      "raw_erp.customers; view public.w depends on column city of table raw_erp.customers: change or "
                      "drop that, and the next run goes on"), reason
    assert columns(erp) == ["customer_no", "name", "city"]
    erp.target("drop view public.v3, public.v2, public.v1, public.w; drop materialized view public.m")  # one round
    again(erp)
    assert columns(erp) == ["customer_no", "name"]
    log_replays(erp)


def test_G6_a_column_gone_from_a_mirror_that_is_a_parent_leaves_its_children_too(erp):
    ok(erp)
    erp.target("create table public.branch () inherits (raw_erp.customers)")
    erp.source("alter table customers drop column city")
    again(erp)
    assert columns(erp, "public.branch") == ["customer_no", "name"]
    log_replays(erp)


def test_H3_several_changes_in_one_run_are_published_together_with_one_record_each(erp):  # story 44
    ok(erp)
    erp.source("alter table customers drop column city")
    erp.source("alter table customers add column phone text")
    erp.source("alter table customers alter column customer_no type bigint")
    erp.source("insert into customers values (3000000000, 'Dora', '0228')")
    loaded_at = again(erp)
    assert erp.target(LAST) == [("U", "city", False, "source", None), ("U", "customer_no", True, "source", None),
                                ("I", "phone", True, "source", None)]
    assert erp.target("select distinct _loaded_at from _rowvioli.columns__log where _run = "
                      "(select max(run) from _rowvioli.runs)") == [(loaded_at,)]
    log_replays(erp)


def test_A7_A9_indexes_statistics_comments_and_column_grants_that_go_with_a_column_are_in_the_note(erp):
    ok(erp)
    role = "consumer_" + erp.target("select current_database()")[0][0]
    erp.target(f"create role {role}")
    try:
        erp.target("create index by_name_city on raw_erp.customers (name, city)")
        erp.target("create statistics raw_erp.names_cities on name, city from raw_erp.customers")
        erp.target("comment on column raw_erp.customers.city is 'where'")
        erp.target(f"grant select (city) on raw_erp.customers to {role}")
        erp.target(f"grant select on raw_erp.customers to {role}")
        erp.source("alter table customers drop column city")
        again(erp)
        assert erp.target(LAST) == [("U", "city", False, "source",
                                     f"index raw_erp.by_name_city, statistics object raw_erp.names_cities, "
                                     f"the grant of SELECT to {role}, its comment went with it")]
        assert erp.target("select has_table_privilege(%s, 'raw_erp.customers', 'select')", [role]) == [(True,)]
        log_replays(erp)
    finally:
        erp.target(f"drop owned by {role}")
        erp.target(f"drop role {role}")


GUARDS = {
    "unique index": ("create unique index city_names on raw_erp.customers (city, name)", "index raw_erp.city_names"),
    "unique constraint": ("alter table raw_erp.customers add constraint city_once unique (city)",
                          "constraint city_once on table raw_erp.customers"),
    "check": ("alter table raw_erp.customers add constraint city_named check (city <> '')",
              "constraint city_named on table raw_erp.customers"),
    "exclusion": ("alter table raw_erp.customers add constraint one_city exclude using btree (city with =)",
                  "constraint one_city on table raw_erp.customers"),
    "foreign key": ("create table raw_erp.cities (city text primary key); insert into raw_erp.cities values "
                    "('Bonn'), ('Essen'); alter table raw_erp.customers add constraint known foreign key (city) "
                    "references raw_erp.cities", "constraint known on table raw_erp.customers")}


@pytest.mark.parametrize("change", ["goes", "comes back as another type"])
def test_a_column_under_a_consumers_guarantee_stops_before_it_leaves_the_mirror_naming_each_once(erp, change):
    ok(erp)  # Postgres drops each with the column without a word: the guarantee would be gone without a stop
    for statement, _ in GUARDS.values():
        for part in statement.split("; "):
            erp.target(part)
    erp.target("alter table raw_erp.customers add constraint city_and_name check (city <> name)")  # named once too
    erp.source("alter table customers drop column city" if change == "goes" else
               "alter table customers alter column city type int using length(city)")
    erp.target("update _rowvioli.tables set requested_at = now()")
    before = rows(erp.target, MIRROR)
    why = "is gone from the source" if change == "goes" else "has another type in the source"
    named = ", ".join(sorted([object for _, object in GUARDS.values()]
                             + ["constraint city_and_name on table raw_erp.customers"]))
    assert failed(erp) == (f"column city {why} and would leave the mirror raw_erp.customers, but Postgres would drop "
                           f"{named} with it without a word: change or drop that, and the next run goes on")
    assert rows(erp.target, MIRROR) == before
    erp.target("drop index raw_erp.city_names; alter table raw_erp.customers drop constraint city_once, "
               "drop constraint city_named, drop constraint one_city, drop constraint known, "
               "drop constraint city_and_name")
    again(erp)
    log_replays(erp)


def test_a_primary_key_and_a_guarantee_on_another_column_do_not_stop_a_column_that_goes(erp):
    ok(erp)
    erp.target("alter table raw_erp.customers add constraint named check (name <> '')")
    erp.source("alter table customers drop column city")
    again(erp)
    assert erp.target("select conname from pg_constraint where conrelid = 'raw_erp.customers'::regclass "
                      "order by 1") == [("customers_pkey",), ("named",)]


def test_A8_a_function_that_reads_a_gone_column_breaks_at_its_next_call_and_the_record_says_since_when(erp):
    ok(erp)
    erp.target("create function cities() returns bigint language plpgsql as "
               "$$ begin return (select count(city) from raw_erp.customers); end $$")
    erp.source("alter table customers drop column city")
    loaded_at = again(erp)
    with pytest.raises(psycopg.errors.UndefinedColumn):
        erp.target("select cities()")
    assert erp.target("select _loaded_at from _rowvioli.columns__log where \"column\" = 'city' and _op = 'U'") == [
        (loaded_at,)]
    log_replays(erp)


def test_A10_a_gone_key_column_stops_the_run_as_before(erp):
    ok(erp)
    erp.source("alter table customers drop column customer_no")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ("table public.customers has no column customer_no, which the key names: give the table a key of "
                           "the columns it has: name, city")
    assert columns(erp) == ["customer_no", "name", "city"]


@pytest.mark.parametrize("key", ["customer_no", "name"])  # name: an old key column, in the run that changes the key
@pytest.mark.parametrize("record", [True, False])
def test_a_key_column_a_person_dropped_from_the_mirror_stops_and_another_target_table_leads_out(erp, record, key):
    ok(erp)  # ticket 18: the run failed with SQLSTATE 42703, withheld; under a new key with a null in the change log
    erp.target("alter table raw_erp.customers drop column customer_no")
    if not record:  # a table last loaded by a program that kept none (before version 4)
        erp.target("delete from _rowvioli.columns where target_table = 'customers'")
    apply(erp, definition(erp, f'"public.customers" = {{ key = ["{key}"] }}\n'))
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason == ("key column customer_no is missing in the mirror raw_erp.customers, dropped by hand, so its rows "
                      "cannot be told apart: give the table another target_table, which begins a new mirror"), reason
    apply(erp, definition(erp, f'"public.customers" = {{ key = ["{key}"], target_table = "clients" }}\n'))
    ok(erp)
    assert rows(erp.target, "select * from raw_erp.clients") == rows(erp.source, "select * from customers")


def test_A11_A15_a_column_back_with_its_type_continues_its_log_column_and_the_record_shows_the_gap(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    attnum = "select attnum from pg_attribute where attrelid = 'raw_erp.customers__log'::regclass and attname = 'city'"
    before = erp.target(attnum)
    erp.source("alter table customers drop column city")
    second = again(erp)
    erp.source("alter table customers add column city text")
    erp.source("update customers set city = 'Bonn' where customer_no = 1")
    third = again(erp)
    assert columns(erp) == ["customer_no", "name", "city"]
    assert erp.target(attnum) == before
    assert erp.target(LOG) == [("U", 1, "Bonn")]
    assert erp.target(CITY) == [("Bonn", first, second), (None, second, third), ("Bonn", third, None)]
    # A15: nothing tells another meaning under the same name and type; the gap in the record is the only sign
    assert erp.target("select mirror, _valid_from from _rowvioli.columns__history where \"column\" = 'city' "
                      "order by _valid_from") == [(True, first), (False, second), (True, third)]
    log_replays(erp)


def test_A16_a_column_dropped_and_added_again_between_two_runs_is_a_U_for_each_row_whose_value_differs(erp):
    ok(erp)
    erp.source("alter table customers drop column city")
    erp.source("alter table customers add column city text")
    erp.source("update customers set city = 'Bonn' where customer_no = 1")
    again(erp)
    assert erp.target(LOG) == [("U", 2, None)]
    assert erp.target(LAST) == []
    log_replays(erp)


def test_A13_a_column_back_in_another_family_begins_anew_and_the_log_keeps_the_old_values_under_its_run(erp):
    ok(erp)
    first = erp.target(LOADED_AT)[0][0]
    erp.source("alter table customers drop column city")
    again(erp)
    erp.source("alter table customers add column city integer")
    erp.source("update customers set city = 53111 where customer_no = 1")
    third = again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    assert columns(erp, "raw_erp.customers__log")[-2:] == [f"city__{run}", "city"]
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'city' "
                      "and attrelid in ('raw_erp.customers'::regclass, 'raw_erp.customers__log'::regclass)") == [
        ("integer",), ("integer",)]
    assert erp.target(f"select city__{run}, city, _valid_from from raw_erp.customers__history where customer_no = 1 "
                      "order by _valid_from")[::2] == [("Bonn", None, first), (None, 53111, third)]
    assert erp.target('select _op, "column", type, mirror, was from _rowvioli.columns__log where _run = %s '
                      'order by "column"', [run]) == [("U", "city", "integer", True, None),
                                                      ("I", f"city__{run}", "text", False, "city")]
    log_replays(erp)


def test_A14_text_then_integer_then_text_retires_two_log_columns_and_the_third_does_not_continue_the_first(erp):
    ok(erp)
    for type in ["integer", "text"]:
        erp.source("alter table customers drop column city")
        again(erp)
        erp.source(f"alter table customers add column city {type}")
        erp.source("update customers set city = 1 where customer_no = 1")
        again(erp)
    retired = [c for c in columns(erp, "raw_erp.customers__log") if c.startswith("city__")]
    assert len(retired) == 2
    assert erp.target(f"select count({retired[0]}), count({retired[1]}), count(city) "
                      "from raw_erp.customers__log") == [(2, 1, 1)]
    log_replays(erp)


def test_A12_a_column_back_in_a_wider_type_of_its_family_keeps_the_logs_type_while_the_values_fit(erp):
    erp.source("create table prices (id int primary key, amount integer)")
    erp.source("insert into prices values (1, 10), (2, null)")
    apply(erp, definition(erp, '"public.prices" = { key = ["id"] }\n'))
    ok(erp)
    erp.source("alter table prices drop column amount")
    again(erp)
    erp.source("alter table prices add column amount bigint")
    erp.source("update prices set amount = 20 where id = 1")
    again(erp)
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'amount' "
                      "and attrelid in ('raw_erp.prices'::regclass, 'raw_erp.prices__log'::regclass)") == [
        ("integer",), ("integer",)]
    assert columns(erp, "raw_erp.prices__log") == ["_run", "_op", "_loaded_at", "id", "amount"]
    assert erp.target("select type, source_type, mirror from _rowvioli.columns where \"column\" = 'amount'") == [
        ("integer", "bigint", True)]
    assert erp.target("select amount from raw_erp.prices order by id") == [(20,), (None,)]
    log_replays(erp, "raw_erp.prices")


@pytest.mark.parametrize("type, value, wide", [("timestamp", "2024-01-01 12:30", "timestamp without time zone"),
                                               ("numeric", "1.5", "numeric")])
def test_A12_a_column_back_in_its_family_with_a_value_the_logs_type_would_change_widens_the_log_column(
        erp, type, value, wide):
    erp.source("create table events (id int primary key, day date, n integer)")
    erp.source("insert into events values (1, '2024-01-01', 1)")
    apply(erp, definition(erp, '"public.events" = { key = ["id"] }\n'))
    ok(erp)
    column = "day" if type == "timestamp" else "n"
    erp.source(f"alter table events drop column {column}")
    again(erp)
    erp.source(f"alter table events add column {column} {type}")
    erp.source(f"update events set {column} = '{value}'")
    again(erp)
    # never is a value cut to the change log's type (decision 5): the log column is widened and continues
    assert erp.target(f"select format_type(atttypid, atttypmod) from pg_attribute where attname = '{column}' and "
                      "attrelid in ('raw_erp.events'::regclass, 'raw_erp.events__log'::regclass)") == [(wide,)] * 2
    assert erp.target(f"select {column}::text from raw_erp.events") == erp.source(f"select {column}::text from events")
    assert [c for c in columns(erp, "raw_erp.events__log") if c.startswith(column)] == [column]
    log_replays(erp, "raw_erp.events")


@pytest.mark.parametrize("earlier", [True, False])
def test_a_retired_name_the_source_takes_stops_once_and_the_next_run_retires_under_its_own_number(erp, earlier):
    ok(erp)  # story 10; H2 of the shakedown before the merge: renaming the change log's column cut the old values off
    erp.source("alter table customers drop column city")
    again(erp)
    [(run,)] = erp.target("select max(run) + 1 + %s::int from _rowvioli.runs", [earlier])  # the run that retires
    erp.source(f"alter table customers add column city__{run} text")
    erp.source(f"update customers set city__{run} = 'new'")
    if earlier:  # a source column that took the name a run before
        again(erp)
    erp.source("alter table customers add column city integer")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert erp.target("select max(run) from _rowvioli.runs") == [(run,)]
    assert reason == TAKEN.format(run), reason
    assert erp.target("select count(*) from raw_erp.customers__log where city = 'Bonn'") == [(1,)]
    again(erp)
    assert erp.target(f"select count(*) from raw_erp.customers__log where city__{run + 1} = 'Bonn'") == [(1,)]
    assert erp.target(f"select count(*) from raw_erp.customers where city__{run} = 'new'") == [(3,)]
    assert erp.target(f"select was from _rowvioli.columns where \"column\" = 'city__{run + 1}'") == [("city",)]
    log_replays(erp)


TAKEN = ("column city of the change log is to keep its old values under city__{}, a name that is taken: a later run "
         "keeps them under its own number, nothing is to be done")


def test_a_retired_name_taken_for_the_next_run_too_stops_until_a_run_whose_name_is_free(erp):
    ok(erp)  # H2: the source has amt__2 and amt__3
    erp.source("alter table customers drop column city")
    again(erp)
    [(run,)] = erp.target("select max(run) + 1 from _rowvioli.runs")
    erp.source(f"alter table customers add column city__{run} text, add column city__{run + 1} text, "
               "add column city integer")
    for number in (run, run + 1):
        erp.target("update _rowvioli.tables set requested_at = now()")
        assert failed(erp) == TAKEN.format(number)
    again(erp)
    assert erp.target(f"select count(*) from raw_erp.customers__log where city__{run + 2} = 'Bonn'") == [(1,)]
    log_replays(erp)


def test_A19_a_new_source_column_named_like_a_retired_one_stops_until_a_person_renames_the_log_column(erp):
    ok(erp)
    erp.source("alter table customers drop column city")
    again(erp)
    erp.source("alter table customers add column city integer")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    erp.source(f"alter table customers add column city__{run} text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith(f"column city__{run} of the source has the name under which the change log keeps the "
                             "old values of city: rename that column of the change log"), reason
    erp.target(f"alter table raw_erp.customers__log rename column city__{run} to city_text")  # the way out
    erp.target("drop view raw_erp.customers__history")
    again(erp)
    assert columns(erp) == ["customer_no", "name", "city", f"city__{run}"]
    log_replays(erp)


def test_a_source_column_named_like_a_retired_one_that_goes_and_comes_back_continues_its_log_column(erp):
    erp.source("alter table customers add column city__2024 text")  # a column of the source, retired by no run
    erp.source("update customers set city__2024 = 'old' where customer_no = 1")
    ok(erp)
    erp.source("alter table customers drop column city__2024")
    again(erp)
    erp.source("alter table customers add column city__2024 text")
    erp.source("update customers set city__2024 = 'new' where customer_no = 2")
    again(erp)
    assert columns(erp) == ["customer_no", "name", "city", "city__2024"]
    assert [c for c in columns(erp, "raw_erp.customers__log") if c.startswith("city")] == ["city", "city__2024"]
    assert erp.target("select customer_no, city__2024 from raw_erp.customers__history where _valid_to is null "
                      "order by 1") == [(1, None), (2, "new"), (3, None)]
    log_replays(erp)


@pytest.mark.parametrize("text", ['{"retired": 5}', '{"retired": null}'])
def test_a_comment_on_a_change_log_column_that_names_no_column_is_not_read_as_a_retired_one(erp, text):
    ok(erp)  # a retired column's comment names the column it keeps: this one is a person's, and city may come back
    erp.source("alter table customers drop column city")
    again(erp)
    erp.target(f"comment on column raw_erp.customers__log.city is '{text}'")
    erp.source("alter table customers add column city text")
    again(erp)
    assert columns(erp) == ["customer_no", "name", "city"]
    log_replays(erp)


@pytest.mark.parametrize("meanwhile", [None, "a type changed by hand", "a new target name"])
def test_a_retired_column_whose_comment_a_person_removed_stops_with_the_text_to_put_back(erp, meanwhile):
    ok(erp)
    erp.source("alter table customers drop column city")
    again(erp)
    erp.source("alter table customers add column city integer")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    name = "customers"
    if meanwhile == "a type changed by hand":  # a run records it, and the note with the text goes on
        erp.target("drop view raw_erp.customers__history")  # a run creates it again
        erp.target(f"alter table raw_erp.customers__log alter column city__{run} type varchar(100)")
        again(erp)
    elif meanwhile == "a new target name":
        name = "clients"
        for old, new in [("customers", "clients"), ("customers__log", "clients__log"),
                         ("customers__history", "clients__history")]:
            erp.target(f"alter table raw_erp.{old} rename to {new}")
        apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], target_table = "clients" }\n'))
        again(erp)
    erp.target(f"comment on column raw_erp.{name}__log.city__{run} is null")
    erp.target("update _rowvioli.tables set requested_at = now()")
    put_back = f"""COMMENT ON COLUMN "raw_erp"."{name}__log"."city__{run}" IS '{{"retired": "city"}}'"""
    reason = failed(erp)
    assert reason == (f"the comment on column city__{run} of the change log raw_erp.{name}__log, which says that it "
                      f"keeps the old values of city, is missing or unreadable: put it back, {put_back}"), reason
    if meanwhile:
        return
    erp.target(put_back)
    again(erp)
    erp.source(f"alter table customers add column city__{run} text")  # and the comment keeps the retired name taken
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp).startswith(f"column city__{run} of the source has the name under which the change log keeps "
                                  "the old values of city")


def test_a_source_column_under_a_new_target_name_named_like_an_old_target_names_retired_one_is_no_retired_column(erp):
    ok(erp)  # ticket 18, item 4: the check read the note of the old target name's retired column
    erp.source("alter table customers drop column city")
    again(erp)
    erp.source("alter table customers add column city integer")
    again(erp)
    [(run,)] = erp.target("select max(run) from _rowvioli.runs")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], target_table = "clients" }\n'))
    erp.source(f"alter table customers add column city__{run} text")
    again(erp)
    erp.source(f"update customers set city__{run} = 'x' where customer_no = 1")
    again(erp)
    log_replays(erp, "raw_erp.clients")


@pytest.mark.parametrize("catalog", [None, "data", "definition"])
def test_a_connector_of_ones_own_that_says_it_has_no_catalog_leaves_a_column_it_stops_delivering_empty(erp, catalog):
    env = {"ROWVIOLI_TEST_CATALOG": catalog} if catalog else {}
    lab(erp, 'records = [{ n = 1, city = "Bonn" }, { n = 2, city = "Ulm" }]')
    assert erp.run("run", env=env).returncode == 0
    lab(erp, "records = [{ n = 1 }, { n = 2 }]")  # one run of the source leaves the column out
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert erp.run("run", env=env).returncode == 0
    # without a word the connector has a catalog, as a database source: the column went; with "definition" it was
    # taken out of the definition's columns, which the connector delivers
    assert ("city" in columns(erp, "raw_lab.numbers")) == (catalog == "data")
    assert erp.target("select n, city from raw_lab.numbers__history where _valid_to is null order by n") == [
        (1, None), (2, None)]
    if catalog != "data":
        assert erp.target('select "by" from _rowvioli.columns__log where "column" = \'city\' and target_table = '
                          "'numbers' order by _run desc limit 1") == [(catalog or "source",)]
    log_replays(erp, "raw_lab.numbers")


def test_a_connector_of_ones_own_that_says_another_catalog_fails_naming_it(erp):
    lab(erp, 'records = [{ n = 1, city = "Bonn" }]')
    assert erp.run("run", env={"ROWVIOLI_TEST_CATALOG": "none"}).returncode == 1
    assert erp.target("select reason from _rowvioli.runs where status = 'failed'") == [(
        'connector "testing" says catalog = \'none\', which is neither "data" nor "definition"; without the entry '
        "the source has a catalog of its own",)]
    assert erp.target("select to_regclass('raw_lab.numbers')") == [(None,)]


def follow(rv, reason):
    """Runs the statements a reason about retired names longer than 63 bytes gives, each column under its first
    letter and _old, the same name in mirror and change log."""
    statements = reason.split(" in one step: ", 1)[1]
    rv.target(re.sub(r'"(\w)(\w*)" TO <a shorter name>', r'"\1\2" TO "\1_old"', statements))


def test_a_retired_name_longer_than_postgres_takes_stops_and_says_what_to_rename(erp):  # story 10
    long = "y" * 62
    erp.source(f"alter table customers add column {long} text")
    ok(erp)
    erp.source(f"alter table customers drop column {long}")
    again(erp)
    erp.source(f"alter table customers add column {long} integer")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith(f"the change log is to keep the old values of {long} under {long}__"), reason
    follow(erp, reason)  # the change log alone has it
    again(erp)
    assert columns(erp, "raw_erp.customers__log")[-2:] == ["y_old", long]
    log_replays(erp)


@pytest.mark.parametrize("size, stops", [(63, False), (64, True)])
def test_a_retired_name_is_measured_in_bytes_63_pass_and_64_stop(erp, size, stops):
    ok(erp)
    retired = erp.target("select max(run) + 3 from _rowvioli.runs")[0][0]  # the run after: add, drop, add again
    room = size - len(f"__{retired}")  # in bytes: é takes two, so a count of characters is another
    long = "é" * (room // 2) + "y" * (room % 2)
    erp.source(f'alter table customers add column "{long}" text')
    again(erp)
    erp.source(f'alter table customers drop column "{long}"')
    again(erp)
    erp.source(f'alter table customers add column "{long}" integer')
    erp.target("update _rowvioli.tables set requested_at = now()")
    if stops:
        assert "names longer than 63 bytes" in failed(erp)
    else:
        again(erp)
        assert f"{long}__{retired}" in columns(erp, "raw_erp.customers__log")


def test_retired_names_longer_than_postgres_takes_are_named_together_and_one_round_of_the_way_out_leads_out(erp):
    one, two = "y" * 62, "z" * 62  # P18 followed one column at a time into a second and a third stop
    erp.source(f"alter table customers add column {one} text, add column {two} text")
    erp.source(f"update customers set {one} = name, {two} = city")
    ok(erp)
    erp.source(f"alter table customers drop column {one}, drop column {two}")
    erp.source(f"alter table customers add column {one} integer, add column {two} integer")
    erp.target("update _rowvioli.tables set requested_at = now()")
    reason = failed(erp)
    assert reason.startswith(f"the change log is to keep the old values of {one} and {two} under {one}__"), reason
    follow(erp, reason)  # mirror and change log have them
    again(erp)
    assert columns(erp) == ["customer_no", "name", "city", one, two]
    assert erp.target("select y_old, z_old from raw_erp.customers__log where customer_no = 1 order by _loaded_at") == [
        ("Anna", "Bonn"), (None, None)]  # the I of the first run, the U of the run they went in
    log_replays(erp)


def test_A23_a_column_that_finds_postgres_1600_used_up_by_dropped_ones_stops_and_names_the_way_out(erp):
    ok(erp)
    erp.target("do $$ begin for i in 1..1597 loop alter table raw_erp.customers add column c int; "
               "alter table raw_erp.customers drop column c; end loop; end $$")
    erp.source("alter table customers add column phone text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == ('column phone cannot be added to "raw_erp"."customers": Postgres counts the columns once '
                           "dropped from a table towards its 1600; rewrite the table to free them, by dump and "
                           "restore")


def test_a_run_never_waits_for_a_lock_while_holding_one_and_gives_up_after_10s(erp):  # stories 43, 44
    ok(erp)
    erp.source("alter table customers drop column city")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as consumer:  # a consumer joining history and mirror, history first
        consumer.execute("select * from raw_erp.customers__history")
        started = time.monotonic()
        assert failed(erp).startswith("raw_erp.customers, its change log or its history view stayed in use for 10 s, "
                                      "so its columns could not change")
        assert time.monotonic() - started >= 10
        consumer.rollback()
        erp.target("update _rowvioli.tables set requested_at = now()")
        consumer.execute("select * from raw_erp.customers__history")
        p = erp.start("run")
        # the run tries its lock: between two tries it has just rolled back
        until(lambda: erp.target("select 1 from pg_stat_activity where datname = current_database() "
                                 "and (query like 'LOCK TABLE%' or query = 'ROLLBACK')"))
        consumer.execute("set local lock_timeout = '2s'")
        consumer.execute("select * from raw_erp.customers")  # the run holds nothing it would wait on
        consumer.commit()
    assert p.wait(timeout=30) == 0, p.stdout.read()
    assert columns(erp) == ["customer_no", "name"]
    log_replays(erp)


def slow_autovacuum(erp, table):
    """Starts an autovacuum of the table that takes minutes; returns the query for its pid."""
    erp.target(f"alter table {table} set (autovacuum_vacuum_threshold = 0, autovacuum_vacuum_scale_factor = 0, "
               "autovacuum_vacuum_cost_delay = 100, autovacuum_vacuum_cost_limit = 1)")
    erp.target(f"update {table} set name = name")
    vacuums = f"select pid from pg_stat_progress_vacuum where datname = current_database() and relid = '{table}'::regclass"
    erp.target("alter system set autovacuum_naptime = '1s'")
    try:
        erp.target("select pg_reload_conf()")
        until(lambda: erp.target(vacuums), timeout=60)
    finally:
        erp.target("alter system reset autovacuum_naptime")
        erp.target("select pg_reload_conf()")
    return vacuums


@pytest.mark.parametrize("table", ["raw_erp.customers", "raw_erp.customers__log"])
def test_a_long_autovacuum_gives_way_to_a_change_of_columns_and_no_reader_waits_for_it(erp, table):
    erp.source("insert into customers select i, repeat('n', 100), 'c' from generate_series(1000, 30000) i")
    ok(erp)
    slow_autovacuum(erp, table)
    erp.source("alter table customers add column phone text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    p = erp.start("run")
    assert reads_meanwhile(erp)
    assert p.wait(timeout=40) == 0, p.stdout.read()
    assert columns(erp) == ["customer_no", "name", "city", "phone"]


def test_an_autovacuum_goes_on_while_a_reader_holds_off_the_change_of_columns_anyway(erp):
    erp.source("insert into customers select i, repeat('n', 100), 'c' from generate_series(1000, 30000) i")
    ok(erp)
    vacuums = slow_autovacuum(erp, "raw_erp.customers")
    [(pid,)] = erp.target(vacuums)
    erp.source("alter table customers add column phone text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as reader:
        reader.execute("select 1 from raw_erp.customers limit 1")
        assert "stayed in use for 10 s" in failed(erp)
        assert erp.target(vacuums) == [(pid,)]  # cancelled at every try, it would never end


def test_an_autovacuum_gets_ever_longer_between_the_runs_of_a_table_that_keeps_failing(erp):
    erp.source("insert into customers select i, repeat('n', 100), 'c' from generate_series(1000, 30000) i")
    ok(erp)
    vacuums = slow_autovacuum(erp, "raw_erp.customers")
    [(pid,)] = erp.target(vacuums)
    erp.source("alter table customers add column phone text")
    # a run that gets its lock and fails after it, for example at a consumer's constraint, would cancel it every time
    erp.target("update _rowvioli.tables set requested_at = now(), attempts = 2")
    assert "stayed in use for 10 s" in failed(erp)
    assert erp.target(vacuums) == [(pid,)]
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)  # the fourth try
    assert columns(erp) == ["customer_no", "name", "city", "phone"]


def test_a_run_without_a_change_log_waits_for_its_mirror_to_change_its_columns(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log = false }\n'))
    ok(erp)
    erp.source("alter table customers add column phone text")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as reader:
        reader.execute("select * from raw_erp.customers")
        p = erp.start("run")
        until(lambda: erp.target("select 1 from pg_stat_activity where datname = current_database() "
                                 "and (query like 'LOCK TABLE%' or query = 'ROLLBACK')"))
        time.sleep(0.5)
    assert p.wait(timeout=30) == 0, p.stdout.read()
    assert columns(erp) == ["customer_no", "name", "city", "phone"]


def test_a_lock_timeout_before_the_run_holds_the_locks_is_no_wait_of_10s_but_the_runs_failure(erp):
    ok(erp)  # only a run that holds the locks is let go and tried again: this one has none, its role's lock_timeout ends it
    erp.target(f"alter role postgres in database {erp.target('select current_database()')[0][0]} "
               "set lock_timeout = '300ms'")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as consumer:  # reads go on, an update waits
        consumer.execute("lock table raw_erp.customers in share mode")
        started = time.monotonic()
        assert failed(erp).startswith("canceling statement due to lock timeout")
        assert time.monotonic() - started < 8
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select * from customers")


IN_USE = ("raw_erp.customers, its change log and its history view were held by this run when an object it needed was "
          "in use (such as a table with a foreign key to it, or its row in _rowvioli.tables while apply ran), and it "
          "stayed in use for 10 s of tries, so the run did not wait for it: nothing was published, the next run tries "
          "again")


def reads_meanwhile(rv):
    """A reader of the mirror is never held up for a second while the run tries: it lets go between its tries."""
    with psycopg.connect(rv.target_url) as reader:
        reader.execute("set lock_timeout = '1s'")
        for _ in range(5):
            reader.execute("select count(*) from raw_erp.customers")
            reader.rollback()
            time.sleep(0.3)
    return True


def test_a_run_that_holds_the_mirror_waits_for_no_consumers_table_with_a_foreign_key_to_it(erp):  # ticket 15, B4
    ok(erp)  # one rule for every wait after the lock, so readers of the mirror never wait long
    erp.target("create schema reporting; create table reporting.orders (id int, customer_no int references "
               "raw_erp.customers)")
    erp.source("alter table customers drop column city; delete from customers where customer_no = 3")
    erp.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(erp.target_url) as consumer:  # the row the run deletes is checked against orders
        consumer.execute("lock table reporting.orders in exclusive mode")
        started = time.monotonic()
        failing = erp.start("run")
        assert reads_meanwhile(erp)
        assert failing.wait(timeout=30) == 1
        assert erp.target("select reason from _rowvioli.runs order by run desc limit 1")[0][0] == IN_USE
        assert time.monotonic() - started < 15
    ok(erp)
    log_replays(erp)


def test_a_run_that_adds_a_column_lets_go_of_the_mirror_while_an_apply_holds_its_row_and_then_publishes(erp):
    erp.source("create table pause (seconds float); insert into pause values (0);"  # ticket 15, S5
               "create function slow(g int) returns int language plpgsql as $$ begin perform pg_sleep(seconds) "
               "from pause; return g; end $$;"
               "create view slow_customers as select slow(customer_no) as customer_no, name from customers")
    apply(erp, definition(erp, '"public.slow_customers" = { key = ["customer_no"], target_table = "customers" }\n'))
    ok(erp)
    erp.source("create or replace view slow_customers as select slow(customer_no) as customer_no, name, city "
               "from customers; update pause set seconds = 0.5")
    erp.target("update _rowvioli.tables set requested_at = now()")
    loading = erp.start("run")
    until(lambda: erp.target("select status from _rowvioli.status") == [("loading",)])
    with psycopg.connect(erp.target_url) as applying:  # the table's row, as an apply holds it until it commits
        applying.execute("select from _rowvioli.tables for update")
        # the run has read the rows (1.5 s) and met the row: it lets go of the mirror and tries again
        until(lambda: erp.target("select 1 from pg_stat_activity where query like 'UPDATE _rowvioli.tables SET "
                                 "loaded_at%'"), timeout=5)
        assert reads_meanwhile(erp)
    assert loading.wait(timeout=30) == 0, loading.stdout.read()
    assert columns(erp) == ["customer_no", "name", "city"]


def test_a_unique_constraint_a_consumers_foreign_key_references_is_named_once_with_the_key_in_one_stop(erp):
    ok(erp)  # the foreign key depends on the column and on the constraint's index: one object, one name
    erp.target("alter table raw_erp.customers add constraint city_once unique (city)")
    erp.target("create table raw_erp.orders (id int, city text constraint known references raw_erp.customers (city))")
    erp.source("alter table customers drop column city")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == (
        "column city is gone from the source and would leave the mirror raw_erp.customers, but Postgres would drop "
        "constraint city_once on table raw_erp.customers with it without a word; constraint known on table "
        "raw_erp.orders depends on column city of table raw_erp.customers: change or drop that, and the next run "
        "goes on")
