"""A table rowvioli has not published, taken over as it is (decision 54, item 11): its rows change only where a change
log keeps them."""
import pytest

from test_checks import MIRROR, failed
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
