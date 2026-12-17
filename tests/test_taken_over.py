"""A table rowvioli has not published, taken over as it is (decision 54, item 11): its rows change only where a change
log keeps them."""
import pytest

from test_checks import KEPT, MIRROR, NULL, UNPUBLISHED, failed
from test_columns_go_and_come import log_replays
from test_history import LOADED_AT, again, at
from test_run import apply, definition, erp, ok, rows, run  # noqa: F401 (erp is a fixture)

# a colleague's table under the mirror's name: one row as the source has it, one of its own values, one the source lacks
FOUND = [(1, "Anna", "Bonn"), (2, "Mine", "Essen"), (7, "Mine too", "Ulm")]
NOTE = ("taken over: the rows this run found in the table begin the change log, before the rows of this run that "
        "deleted or changed them")
STOP = ("raw_erp.customers exists and rowvioli has not published it, and without a change log its first run would lose "
        "rows it changes: {} of its rows the source lacks and {} differ from the source's; max_delete_share = 1.0 on "
        "the table lets one run through, or give the table another target_table")


def found(rv, values):
    rv.target("create schema raw_erp; create table raw_erp.customers (customer_no int primary key, name text, "
              "city text)")
    for row in values:
        rv.target("insert into raw_erp.customers values (%s, %s, %s)", list(row))


def notes(rv):
    return rv.target('select note from _rowvioli.columns where target_table = \'customers\' order by "column"')


def test_the_change_log_begins_with_the_table_as_the_run_found_it(erp):
    found(erp, FOUND)
    code, answer = run(erp)
    assert answer["tables"]["raw_erp.customers"] == {"status": "ok", "inserted": 1, "updated": 1, "deleted": 1}
    log_replays(erp)
    [(loaded_at, read_at)] = erp.target("select loaded_at, read_at from _rowvioli.tables")
    # the found rows at the claim's moment, this run's after them at its publish
    assert erp.target("select _op, customer_no, name, _loaded_at from raw_erp.customers__log order by _loaded_at, "
                      "customer_no, _op") == [("I", 1, "Anna", read_at), ("I", 2, "Mine", read_at),
                                              ("I", 7, "Mine too", read_at), ("U", 2, "Ben", loaded_at),
                                              ("I", 3, "Cleo", loaded_at), ("D", 7, "Mine too", loaded_at)]
    assert read_at < loaded_at
    # between the two the history view gives the table as found, from the publish on the mirror
    assert at(erp, read_at) == at(erp, read_at + (loaded_at - read_at) / 2) == FOUND
    assert at(erp, loaded_at) == rows(erp.target, MIRROR) != FOUND
    assert notes(erp) == [(None,), (NOTE,), (None,)]  # on the first column's record


@pytest.mark.parametrize("values", [[(1, "Anna", "Bonn"), (2, "Ben", "Essen"), (3, "Cleo", None)], []])
def test_a_found_table_as_the_source_has_it_or_empty_gives_the_change_log_of_a_first_run(erp, values):
    found(erp, values)
    code, answer = run(erp)
    assert answer["tables"]["raw_erp.customers"] == {"status": "ok", "inserted": 3 - len(values), "updated": 0,
                                                     "deleted": 0}
    assert erp.target("select _op, count(*), min(_loaded_at) = max(_loaded_at) and min(_loaded_at) = "
                      f"({LOADED_AT}) from raw_erp.customers__log group by 1") == [("I", 3, True)]
    assert notes(erp) == [(None,)] * 3


@pytest.mark.parametrize("tables, values, counts", [
    ('"public.customers" = { key = ["customer_no"], log = false }', FOUND, (1, 1)),
    ('"public.customers" = { key = ["customer_no"], log = false }', [(1, "Anna", "Bonn"), (7, "Mine too", "Ulm")],
     (1, 0)),
    ('"public.customers" = {}', FOUND, (2, 0))])  # without a key a row that differs is one the source lacks
def test_without_a_change_log_the_first_run_stops_before_it_deletes_or_overwrites_a_row(erp, tables, values, counts):
    apply(erp, definition(erp, tables + "\n"))
    found(erp, values)
    if "key" not in tables:
        erp.target("alter table raw_erp.customers drop constraint customers_pkey")
    before = rows(erp.target, MIRROR)
    assert failed(erp) == STOP.format(*counts)
    assert rows(erp.target, MIRROR) == before
    apply(erp, definition(erp, tables.replace("}", ", max_delete_share = 1.0 }").replace("{,", "{") + "\n"))
    again(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select customer_no, name, city from customers")


@pytest.mark.parametrize("values", [[(1, "Anna", "Bonn"), (2, "Ben", "Essen"), (3, "Cleo", None)],
                                    [(1, "Anna", "Bonn")]])
def test_without_a_change_log_a_found_table_the_run_only_adds_to_loads(erp, values):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log = false }\n'))
    found(erp, values)
    ok(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select customer_no, name, city from customers")


def test_the_found_rows_come_before_the_runs_also_under_a_clock_set_back(erp):
    # the claim's moment an hour ahead, as a clock set back by an hour between claim and publish would make it
    erp.target("create function ahead() returns trigger language plpgsql as $$ begin update _rowvioli.tables "
               "set attempted_at = now() + interval '1 hour'; return null; end $$")
    erp.target("create trigger ahead after insert on _rowvioli.runs for each statement execute function ahead()")
    found(erp, FOUND)
    ok(erp)
    [(loaded_at, read_at)] = erp.target("select loaded_at, read_at from _rowvioli.tables")
    [(first,)] = erp.target("select min(_loaded_at) from raw_erp.customers__log")
    assert read_at > loaded_at > first  # just before the publish
    assert erp.target("select _op from raw_erp.customers__log order by _loaded_at, customer_no, _op") == [
        ("I",), ("I",), ("I",), ("U",), ("I",), ("D",)]
    assert at(erp, first) == FOUND
    assert at(erp, loaded_at) == rows(erp.target, MIRROR)
    log_replays(erp)


@pytest.mark.parametrize("made, kind", [
    ("create view raw_erp.customers as select * from public.mine", "a view"),
    ("create materialized view raw_erp.customers as select * from public.mine", "a materialized view"),
    ("create table raw_erp.customers (customer_no int primary key, name text, city text) partition by range "
     "(customer_no); create table raw_erp.low partition of raw_erp.customers for values from (0) to (100)",
     "a partitioned table"),
    ("create sequence raw_erp.customers", "a sequence")])
def test_a_relation_at_the_mirrors_name_that_is_no_table_of_its_own_stops_every_run_saying_what_it_is(erp, made, kind):
    # a shakedown's: a partitioned table failed with a duplicate key and advice that could not apply, a view stopped
    # with "its primary key is none"
    erp.target("create table public.mine (customer_no int primary key, name text, city text); "
               "insert into public.mine values (1, 'Anna', 'Bonn'), (7, 'Mine', 'Ulm')")
    erp.target("create schema raw_erp")
    for statement in made.split("; "):
        erp.target(statement)
    assert failed(erp) == (f"raw_erp.customers is {kind}, where the mirror is to be a table of its own, which rowvioli "
                           "creates or takes over: give the table another target_table")
    if "partition" in kind:
        assert erp.target("select count(*) from raw_erp.customers") == [(0,)]


@pytest.mark.parametrize("published", [True, False])
def test_a_mirror_that_is_a_partition_of_a_consumers_table_loads_published_or_found(erp, published):
    # a review's: 0.10.1 stopped a published mirror a consumer attached as a partition, which holds its own rows
    erp.target("create table public.all_customers (customer_no int primary key, name text, city text) partition by "
               "range (customer_no)")
    if published:
        ok(erp)
        erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    else:
        found(erp, FOUND)
        erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select customer_no, name, city from customers")


def test_a_found_table_that_another_inherits_from_is_not_taken_over(erp):
    # a shakedown's: the child's rows showed in a read of the mirror and were in neither change log nor history. A
    # mirror rowvioli published keeps a consumer's child (decision 55)
    found(erp, FOUND)
    erp.target("create table raw_erp.more () inherits (raw_erp.customers); "
               "insert into raw_erp.more values (8, 'Child', 'Ulm')")
    assert failed(erp) == UNPUBLISHED.format("raw_erp.more inherits from it")


def test_a_share_stop_of_a_table_taken_over_says_first_that_rowvioli_has_not_published_it(erp):
    # a mistyped target_table onto a colleague's table: the share stop told of a source replaced or emptied
    found(erp, FOUND + [(n, "Mine", "Ulm") for n in range(8, 20)])
    assert failed(erp) == ("raw_erp.customers exists, rowvioli has not published it and it holds 15 rows, of which "
                           "87 % would be deleted, more than max_delete_share = 0.5 allows: check that target_table "
                           "names the table meant; if so, max_delete_share = 1.0 on the table lets one run through")


PARTITION = ("raw_erp.customers is a partition of public.all_customers, which gives it its columns and its key, and "
             "this run would change them: detach it, and the next run goes on: ALTER TABLE public.all_customers DETACH "
             'PARTITION "raw_erp"."customers"')


@pytest.mark.parametrize("change", ["alter table customers add column phone text",
                                    "alter table customers drop column city"])
def test_a_mirror_that_is_a_partition_stops_where_the_run_would_change_its_columns_naming_the_parent(erp, change):
    # a shakedown's: a pasted DROP COLUMN failed with "cannot drop inherited column", an added one with SQLSTATE 42809
    erp.target("create table public.all_customers (customer_no int primary key, name text, city text) partition by "
               "range (customer_no)")
    ok(erp)
    erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    erp.source(change)
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == PARTITION
    erp.target('alter table all_customers detach partition raw_erp.customers')
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)


def test_a_mirror_that_is_a_partition_whose_parent_a_consumer_widened_loads_and_its_change_log_follows(erp):
    # a review's: the change log's column alone following stopped every run as though the mirror's would change
    erp.source("alter table customers add column qty int")
    ok(erp)
    erp.target("create table public.all_customers (customer_no int primary key, name text, city text, qty int) "
               "partition by range (customer_no)")
    erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    erp.target("alter table public.all_customers alter column qty type bigint")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select customer_no, name, city, qty from customers")
    assert erp.target("select format_type(atttypid, atttypmod) from pg_attribute where attname = 'qty' and attrelid = "
                      "'raw_erp.customers__log'::regclass") == [("bigint",)]


def test_a_trigger_on_the_parent_of_a_mirror_that_is_a_partition_that_keeps_a_row_is_named(erp):
    # a review's: on Postgres 14 the parent's trigger is the partition's as an internal one, which the stop left out
    ok(erp)
    erp.target("create table public.all_customers (customer_no int primary key, name text, city text) partition by "
               "range (customer_no)")
    erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    erp.target(NULL.rstrip(";\n"))
    erp.target("create trigger keep before delete on public.all_customers for each row execute function nothing()")
    erp.source("delete from customers where customer_no = 2")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert (said := failed(erp)) == KEPT.format(table="customers", kept="1 of 1 rows from being deleted")
    erp.target(said.split("goes on: ")[1])
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert rows(erp.target, MIRROR) == rows(erp.source, "select customer_no, name, city from customers")


def test_a_mirror_that_is_a_partition_takes_another_key_where_its_parent_has_none(erp):
    # a review's: a change of key alone, which changes no column, stopped as though the run would change them
    ok(erp)
    erp.target("create table public.all_customers (customer_no int, name text, city text) partition by range "
               "(customer_no)")
    erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no", "name"] }\n'))
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert erp.target("select pg_get_constraintdef(oid) from pg_constraint where contype = 'p' and conrelid = "
                      "'raw_erp.customers'::regclass") == [("PRIMARY KEY (customer_no, name)",)]


def test_a_mirror_that_is_a_partition_stops_before_another_key_where_its_key_is_its_parents(erp):
    # a review's: Postgres refused the new key with a SQLSTATE 42P16 the reason withheld, at every run
    ok(erp)
    erp.target("create table public.all_customers (customer_no int primary key, name text, city text) partition by "
               "range (customer_no)")
    erp.target("alter table public.all_customers attach partition raw_erp.customers for values from (0) to (100)")
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no", "name"] }\n'))
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert failed(erp) == PARTITION
    erp.target("alter table all_customers detach partition raw_erp.customers")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
