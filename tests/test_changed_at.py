"""`changed_at`: a table that got old reads what changed, a table somebody asked for is read whole."""
import json

import psycopg
import pytest

from conftest import until
from test_run import apply, definition, ok, run

# due at once again: its max_age is shorter than the lead of the due rule
TABLE = '"public.orders" = { key = ["id"], changed_at = "updated_at", max_age = "1s", at = [] }\n'


@pytest.fixture
def erp(rv):
    """300 orders, one changed per minute, the newest a minute ago, loaded once."""
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    rv.source("create table orders (id int primary key, state text, updated_at timestamptz)")
    rv.source("insert into orders select g, 'new', now() - g * interval '1 minute' from generate_series(1, 300) g")
    apply(rv, definition(rv, TABLE))
    ok(rv)
    return rv


def last(erp):
    """The last run: the rows it read, wrote, and whether it read the whole table."""
    [row] = erp.target("select rows_read, inserted, updated, deleted, read_from is null from _rowvioli.runs "
                       "order by run desc limit 1")
    return row


def same(erp):
    return erp.target("select o::text from raw_erp.orders o order by id") == \
        erp.source("select o::text from orders o order by id")  # as text: Python has no infinity


def test_a_table_that_got_old_reads_what_changed_and_one_asked_for_is_read_whole(erp):
    assert last(erp) == (300, 300, 0, 0, True)
    erp.source("update orders set state = 'paid', updated_at = now() where id = 200")
    erp.source("insert into orders values (301, 'new', now())")
    erp.source("delete from orders where id = 7")
    ok(erp)
    read, *wrote, whole = last(erp)
    assert (wrote, whole) == ([1, 1, 0], False) and read < 70  # the last hour, and the two
    assert erp.target("select state from raw_erp.orders where id = 200") == [("paid",)]
    assert erp.target("select count(*) from raw_erp.orders where id = 7") == [(1,)]  # a read of changes sees no deletion
    ok(erp, "erp", "public.orders")
    assert last(erp) == (300, 0, 0, 1, True)
    assert same(erp)
    ok(erp)
    assert last(erp)[1:] == (0, 0, 0, False)
    assert erp.target("select _op, id from raw_erp.orders__log order by _loaded_at desc, id limit 3") == [
        ("D", 7), ("U", 200), ("I", 301)]


def test_a_row_dated_in_the_future_does_not_end_the_reading_of_changes_and_one_without_a_moment_is_read_each_time(erp):
    erp.source("insert into orders values (301, 'new', '2099-01-01'), (302, 'new', null), (303, 'new', 'infinity')")
    erp.source("update orders set updated_at = now() where id = 300")
    ok(erp)
    assert last(erp)[1:] == (3, 1, 0, False)
    erp.source("update orders set state = 'paid', updated_at = now() where id = 299")
    erp.source("update orders set state = 'lost' where id in (301, 302, 303)")
    ok(erp)
    assert last(erp)[1:] == (0, 4, 0, False)
    assert same(erp)


def test_a_load_time_since_the_last_whole_read_makes_the_next_one_whole(erp):
    # the last load time was today's or yesterday's, whatever the hour of the test
    apply(erp, definition(erp, TABLE.replace("at = [] }", 'at = ["00:00", "12:00"], timezone = "Asia/Tokyo" }')))
    erp.source("delete from orders where id = 7")
    erp.target("update _rowvioli.tables set whole_at = now() - interval '13 hours'")
    ok(erp)
    assert last(erp) == (299, 0, 0, 1, True)
    ok(erp)
    assert last(erp)[3:] == (0, False)


def test_a_whole_read_that_fails_is_tried_again_as_one(erp):
    erp.source("delete from orders where id > 100")
    code, answer = run(erp, "erp", "public.orders")
    assert code == 1 and "67 % of the rows would be deleted" in answer["tables"]["raw_erp.orders"]["reason"]
    erp.target("update _rowvioli.tables set attempted_at = attempted_at - interval '1 hour', "
               "requested_at = requested_at - interval '1 hour', whole_at = whole_at - interval '2 hours'")
    assert run(erp)[0] == 1 and last(erp)[4] is True
    apply(erp, definition(erp, TABLE.replace(" }", ", max_delete_share = 1.0 }")))
    ok(erp, "erp", "public.orders")
    assert same(erp)


@pytest.mark.parametrize("change", ["alter table orders add note text default 'x'", "alter table orders drop state",
                                    "alter table orders alter id type bigint; insert into orders values (3000000000)"])
def test_a_change_of_the_columns_is_read_whole(erp, change):
    erp.source(change)
    ok(erp)
    assert last(erp)[4] is True
    assert same(erp)
    ok(erp)
    assert last(erp)[1:] == (0, 0, 0, False)


@pytest.mark.parametrize("table", [
    TABLE.replace('["id"]', '["id", "state"]'), TABLE.replace('"updated_at"', '"created_at"'),
    TABLE.replace(" }", ', target_table = "o" }')])
def test_a_table_that_apply_changes_is_read_whole_once(erp, table):
    erp.source("alter table orders add created_at timestamptz default now()")
    ok(erp)
    apply(erp, definition(erp, table))
    ok(erp)
    assert last(erp)[4] is True
    ok(erp)
    assert last(erp)[1:] == (0, 0, 0, False)


@pytest.mark.parametrize("type", ["timestamp", "timestamp(0)", "date"])
def test_a_moment_without_a_zone_and_a_day_say_what_changed_too(erp, type):
    erp.source(f"alter table orders alter updated_at type {type} using updated_at at time zone 'Pacific/Kiritimati'")
    ok(erp, "erp", "public.orders")
    erp.source("update orders set state = 'paid', updated_at = now() at time zone 'Pacific/Kiritimati' where id = 250")
    ok(erp)
    assert last(erp)[1:] == (0, 1, 0, False)
    assert erp.target("select state from raw_erp.orders where id = 250") == [("paid",)]


@pytest.mark.parametrize("before, after, ahead", [
    ("UTC", "UTC", "13 hours"), ("America/New_York", "America/New_York", "9 hours"), ("Asia/Kolkata", "UTC", "0 hours"),
    ("Pacific/Kiritimati", "Etc/GMT+12", "0 hours")])  # the furthest east, then the furthest west
def test_a_moment_without_a_zone_loses_no_change_whatever_the_zone_and_a_row_some_hours_ahead(erp, before, after, ahead):
    """The mirror took the row ahead, or the old zone's time, for the newest, and every later change was missed."""
    local = "updated_at = now() at time zone"
    erp.source(f"alter table orders alter updated_at type timestamp using updated_at at time zone '{before}'")
    erp.source(f"update orders set {local} '{before}' + interval '{ahead}' where id = 1")
    ok(erp, "erp", "public.orders")
    erp.source(f"update orders set state = 'paid', {local} '{after}' where id = 250")
    ok(erp)
    assert last(erp)[1:] == (0, 1, 0, False)


def test_an_emptied_or_a_missing_mirror_is_read_whole(erp):
    apply(erp, definition(erp, TABLE.replace(" }", ", log = false }")))
    erp.target("drop view raw_erp.orders__history; drop table raw_erp.orders__log; truncate raw_erp.orders")
    ok(erp)
    assert last(erp) == (300, 300, 0, 0, True)
    ok(erp)
    erp.target("drop table raw_erp.orders")
    ok(erp)
    assert last(erp) == (300, 300, 0, 0, True)


def test_a_whole_read_is_not_the_usual_run_of_a_table_that_reads_what_changed(erp):
    ok(erp)
    erp.target("update _rowvioli.tables set usual_run = '7 s'")
    ok(erp, "erp", "public.orders")
    assert erp.target("select extract(epoch from usual_run)::int from _rowvioli.tables") == [(7,)]
    ok(erp)
    assert erp.target("select usual_run < '5 s' from _rowvioli.tables") == [(True,)]


@pytest.mark.parametrize("names, said", [
    ("changed", "changed_at names changed, which table public.orders has not: name one of its columns: id, state, "
                "updated_at"),
    ("state", "changed_at names state, which has the type text: name a column of type date, timestamp or timestamptz")])
def test_a_changed_at_that_names_no_moment_fails_the_run_and_says_so(erp, names, said):
    apply(erp, definition(erp, TABLE.replace("updated_at", names)))
    assert run(erp)[1]["tables"]["raw_erp.orders"]["reason"] == said


def test_the_line_and_the_answer_of_a_run_say_that_it_read_what_changed(erp):
    r = erp.run("run")
    assert " what changed since 20" in r.stderr and json.loads(r.stdout)["tables"]["raw_erp.orders"][
        "read_from"] == erp.target("select max(read_from) from _rowvioli.runs")[0][0]
    r = erp.run("run", "erp")
    assert "what changed" not in r.stderr and "read_from" not in r.stdout


def test_a_connector_that_cannot_read_what_changed_fails_the_run_and_says_so(erp):
    apply(erp, """[erp]
type = "testing"
max_age = "1h"
connection = {}
[erp.tables]
numbers = { key = ["n"], changed_at = "n", at = [] }
""")
    assert run(erp)[1]["tables"]["raw_erp.numbers"]["reason"].startswith(
        'connector "testing" cannot read what changed: take changed_at from the table')


@pytest.mark.parametrize("type", ["file", "rest"])
def test_apply_refuses_changed_at_for_a_shipped_connector_that_cannot_read_what_changed(erp, type):
    erp.definition({"erp.toml": f"""[erp]
type = "{type}"
max_age = "1h"
connection = {{ path = "in", url = "http://localhost" }}
[erp.tables]
"t.csv" = {{ key = ["id"], changed_at = "at" }}
"""})
    r = erp.run("apply", "sources")
    assert r.returncode == 1 and f"t.csv: changed_at has no effect: the {type} connector reads every row" in r.stderr


@pytest.mark.parametrize("table, said", [
    ('"public.orders" = { changed_at = "updated_at" }', "public.orders: changed_at needs a key"),
    ('"public.orders" = { key = ["id"], changed_at = "updated_at" }',
     'public.orders: changed_at needs at, since a row the source deleted leaves the mirror only when the whole table is '
     'read: at = ["02:00"] with a timezone reads it whole every night; at = [] says that the source deletes none, or '
     'that somebody asks for the whole read (rowvioli run erp public.orders)'),
    ('"public.orders" = { key = ["id"], changed_at = "" }', "public.orders: changed_at must name a column"),
    ('"public.orders" = { key = ["id"], changed_at = true }', "public.orders: changed_at must be a string"),
    ('"public.orders" = { key = ["id"], change_at = "updated_at" }', "did you mean changed_at?")])
def test_apply_refuses_a_changed_at_that_cannot_work(erp, table, said):
    erp.definition({"erp.toml": definition(erp, table + "\n")})
    r = erp.run("apply", "sources")
    assert r.returncode == 1 and said in r.stderr, r.stderr


def test_a_changed_at_that_an_apply_of_before_0_11_stored_as_an_option_says_to_apply_again(erp):
    erp.target("""update _rowvioli.tables set changed_at = null, options = '{"changed_at": "updated_at"}'""")
    assert run(erp, "erp")[1]["tables"]["raw_erp.orders"]["reason"] == (
        "public.orders: changed_at is a setting of rowvioli, which the apply of an older version stored as an option of "
        "the connector: run rowvioli apply with this version")


def test_the_at_of_the_source_is_one_for_its_tables_with_changed_at(erp):
    text = definition(erp, TABLE.replace(", at = []", ""))
    erp.definition({"erp.toml": text.replace('max_age = "1h"', 'max_age = "1h"\nat = ["02:00"]\ntimezone = "UTC"')})
    assert erp.run("apply", "--check", "sources").returncode == 0


def test_changed_at_belongs_to_a_table(erp):
    erp.definition({"erp.toml": definition(erp, TABLE).replace('max_age = "1h"', 'max_age = "1h"\nchanged_at = "a"')})
    r = erp.run("apply", "sources")
    assert r.returncode == 1 and "changed_at belongs to a table, not to the source" in r.stderr, r.stderr


def test_a_value_that_moved_from_a_deleted_row_to_a_new_one_under_a_consumers_unique_index_is_read_whole(erp):
    """A read of what changed leaves the deleted row, so the new one collided with it at every run."""
    erp.source("update orders set state = 's' || id, updated_at = now()")
    ok(erp, "erp", "public.orders")
    erp.target("create unique index on raw_erp.orders (state)")
    erp.source("delete from orders where id = 5; insert into orders values (900, 's5', now())")
    ok(erp)
    assert last(erp) == (300, 1, 0, 1, True)
    assert same(erp)
    ok(erp)
    assert last(erp)[1:] == (0, 0, 0, False)


def test_a_read_that_took_longer_than_an_hour_is_followed_by_one_from_before_it_began(erp):
    """A source without one snapshot for a read, SQL Server's default, gives a row as it was hours before the last."""
    erp.source("alter table orders alter updated_at type timestamp using updated_at at time zone 'UTC'")
    ok(erp, "erp", "public.orders")
    erp.source("update orders set state = 'paid' where id = 170")  # changed 170 minutes ago, after it was read
    erp.target("update _rowvioli.tables set read_at = loaded_at - interval '3 hours'")
    ok(erp)
    assert last(erp)[1:] == (0, 1, 0, False)


def test_a_definition_applied_while_the_whole_table_is_read_is_read_whole_by_the_next_run_too(erp):
    with psycopg.connect(erp.source_url) as held:
        held.execute("lock table orders")
        erp.target("update _rowvioli.tables set requested_at = now()")
        started = erp.start("run")
        until(lambda: erp.target("select 1 from _rowvioli.runs where status = 'running'"))
        apply(erp, definition(erp, TABLE.replace(" }", ", renamed = { a = \"b\" } }")))
        held.commit()
    assert started.wait(30) == 0
    ok(erp)
    assert last(erp)[4] is True
    ok(erp)
    assert last(erp)[4] is False


@pytest.mark.parametrize("change, said", [
    ("rename updated_at to touched_at", "public.orders has no column updated_at, which changed_at names"),
    ("alter updated_at type int using 1", "public.orders: changed_at names updated_at, which is no date, timestamp or "
                                          "timestamptz")])
def test_a_changed_at_the_source_took_away_says_so_when_what_changed_is_read(erp, change, said):
    erp.source(f"alter table orders {change}")
    assert run(erp)[1]["tables"]["raw_erp.orders"]["reason"] == said
