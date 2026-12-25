"""A table without a key: the whole row is the key, and a row may occur more than once. A run changes the mirror by
its difference (spec .scratch/keyless-bloat/spec.md); the rows that stayed keep their place."""
import threading

import psycopg
import pytest

from conftest import until
from test_checks import failed
from test_crashes import waiting_on
from test_run import apply, definition, erp, ok, rows, run  # noqa: F401  (erp is a fixture)

BAG = '"public.bag" = {}\n'


@pytest.fixture
def bag(erp):  # noqa: F811
    """A table without a key of 100 rows, loaded once."""
    erp.source("create table bag (a int, b text)")
    erp.source("insert into bag select i, 'v' || i from generate_series(1, 100) i")
    apply(erp, definition(erp, BAG))
    ok(erp)
    return erp


def rerun(rv):
    rv.target("update _rowvioli.tables set requested_at = now()")
    return run(rv, "erp")[1]["tables"]["raw_erp.bag"]


def places(rv, where="true"):
    """The place of every row in the mirror: what a run that wrote nothing to it leaves as it was."""
    return rv.target(f"select ctid::text, a, b from raw_erp.bag where {where} order by 1")


def same(rv):
    return rows(rv.target, "select * from raw_erp.bag") == rows(rv.source, "select * from bag")


def test_a_run_that_finds_the_table_unchanged_writes_nothing_to_its_mirror(bag):
    before = places(bag)
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
    assert places(bag) == before


def test_a_run_changes_the_mirror_by_its_difference_and_the_rows_that_stayed_stay(bag):
    before = places(bag, "a > 3")
    bag.source("delete from bag where a <= 3")
    bag.source("insert into bag values (101, 'new'), (102, 'new')")
    assert rerun(bag) == {"status": "ok", "inserted": 2, "updated": 0, "deleted": 3}
    assert same(bag)
    assert places(bag, "a > 3 and a <= 100") == before


def test_the_mirror_holds_each_row_as_often_as_the_source_does(bag):
    bag.source("delete from bag where a <= 20")
    bag.source("""insert into bag values (1, 'x'), (1, 'x'), (1, 'x'), (2, 'y'), (3, 'z'), (3, 'z'),
                  (null, null), (null, null)""")
    assert rerun(bag) == {"status": "ok", "inserted": 8, "updated": 0, "deleted": 20}
    bag.source("delete from bag where a = 1")  # three copies become one, one becomes three, two stay two
    bag.source("insert into bag values (1, 'x'), (2, 'y'), (2, 'y')")
    kept = places(bag, "a = 3 or a is null")
    assert rerun(bag) == {"status": "ok", "inserted": 2, "updated": 0, "deleted": 2}
    assert same(bag) and places(bag, "a = 3 or a is null") == kept
    bag.source("update bag set b = 'w' where a is null")  # rows of NULLs only are equal: both go, both come
    assert rerun(bag) == {"status": "ok", "inserted": 2, "updated": 0, "deleted": 2}
    assert same(bag)


def test_a_table_of_which_more_than_half_of_the_rows_change_is_replaced_as_a_whole(bag):
    bag.source("update bag set b = 'w' where a > 40")
    assert rerun(bag) == {"status": "ok", "inserted": 100, "updated": 0, "deleted": 100}
    assert same(bag)


def test_a_consumers_row_trigger_fires_for_the_rows_that_changed(bag):
    bag.target("create table calls (op text)")
    bag.target("create function note() returns trigger language plpgsql as "
               "$$ begin insert into public.calls values (tg_op); return null; end $$")
    bag.target("create trigger note after insert or delete on raw_erp.bag for each row execute function note()")
    rerun(bag)
    assert bag.target("select * from calls") == []
    bag.source("delete from bag where a <= 3; insert into bag values (101, 'new'), (102, 'new')")
    assert rerun(bag) == {"status": "ok", "inserted": 2, "updated": 0, "deleted": 3}
    assert bag.target("select op, count(*) from calls group by 1 order by 1") == [("DELETE", 3), ("INSERT", 2)]


def test_a_run_switches_jit_off_for_its_session_although_the_database_says_on(bag):
    # Postgres 18 with jit on ran the hash comparison of a table without a key in quadratic time (measurements 19)
    bag.target(f"alter database {bag.target('select current_database()')[0][0]} set jit = on")
    bag.target("create table seen (jit text)")
    bag.target("create function note() returns trigger language plpgsql as "
               "$$ begin insert into public.seen values (current_setting('jit')); return null; end $$")
    bag.target("create trigger note after insert on raw_erp.bag for each row execute function note()")
    bag.source("insert into bag values (101, 'new')")
    rerun(bag)
    assert bag.target("select * from seen") == [("off",)]


def test_a_consumers_statement_trigger_fires_only_for_the_statements_a_run_sends(bag):
    bag.target("create table calls (op text)")
    bag.target("create function note() returns trigger language plpgsql as "
               "$$ begin insert into public.calls values (tg_op); return null; end $$")
    bag.target("create trigger note after insert or delete on raw_erp.bag for each statement execute function note()")
    rerun(bag)
    assert bag.target("select * from calls") == []
    bag.source("delete from bag where a <= 3")
    assert rerun(bag)["deleted"] == 3
    assert bag.target("select op from calls") == [("DELETE",)]


def test_a_foreign_key_onto_the_mirror_refused_by_a_run_gets_a_reason_that_names_the_rows_changed_and_a_key(bag):
    bag.target("alter table raw_erp.bag add unique (a)")
    bag.target("create table orders (a int references raw_erp.bag (a)); insert into orders values (50)")
    bag.source("update bag set b = 'w' where a = 50")
    bag.target("update _rowvioli.tables set requested_at = now()")
    assert failed(bag) == (
        'update or delete on table "bag" violates foreign key constraint "orders_a_fkey" on table "orders": the '
        "source deleted a row that table \"orders\" refers to, or changed a column of it, which deletes and inserts "
        "a row of a table without a key; delete the rows there that refer to it, or name a key for the table, which "
        "updates the row in place")


def test_a_foreign_key_onto_the_mirror_lets_a_run_pass_that_leaves_its_row_alone(bag):
    bag.target("alter table raw_erp.bag add unique (a)")
    bag.target("create table orders (a int references raw_erp.bag (a)); insert into orders values (50)")
    bag.source("delete from bag where a = 7")
    assert rerun(bag)["deleted"] == 1
    assert bag.target("select * from orders") == [(50,)]


def test_the_delete_of_a_few_rows_of_a_large_mirror_does_not_read_the_whole_mirror(bag):
    bag.source("insert into bag select i, 'v' || i from generate_series(101, 200000) i")
    rerun(bag)
    read = "select seq_tup_read from pg_stat_user_tables where relid = 'raw_erp.bag'::regclass"
    before = bag.target(read)[0][0]
    bag.source("delete from bag where a <= 10000")
    assert rerun(bag)["deleted"] == 10000
    # the count for max_delete_share and the comparison read the mirror once each; a delete that joins reads it again
    assert until(lambda: bag.target(read)[0][0] > before and bag.target(read)[0][0]) - before < 2.5 * 200000


# what an autovacuum's ANALYZE leaves that runs while a small mirror gets many rows: their pages, without the rows of a
# transaction still open. The planner then took a large mirror for one of no rows and compared each row with each
ANALYZED_DURING_A_LOAD = "update pg_class set relpages = 500, reltuples = 1 where oid = '{}'::regclass"


def test_a_mirror_whose_statistics_know_no_rows_is_compared_and_changed_as_fast_as_ever(bag):
    bag.source("insert into bag select i, 'v' || i from generate_series(101, 100000) i")
    rerun(bag)
    bag.target("alter table raw_erp.bag set (autovacuum_enabled = off)")
    bag.target(ANALYZED_DURING_A_LOAD.format("raw_erp.bag"))
    bag.source("delete from bag where a <= 10000")
    assert rerun(bag)["deleted"] == 10000
    assert same(bag)


def test_a_mirror_with_a_key_whose_statistics_know_no_rows_is_compared_as_fast_as_ever(erp):  # noqa: F811
    erp.source("create table keyed (a int primary key, b text)")
    erp.source("insert into keyed select i, 'v' || i from generate_series(1, 100000) i")
    apply(erp, definition(erp, '"public.keyed" = { key = ["a"] }\n'))
    ok(erp)
    erp.target("alter table raw_erp.keyed set (autovacuum_enabled = off)")
    erp.target(ANALYZED_DURING_A_LOAD.format("raw_erp.keyed"))
    erp.source("delete from keyed where a <= 10000")
    erp.source("update keyed set b = 'new' where a % 10 = 0")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.keyed"] == {
        "status": "ok", "inserted": 0, "updated": 9000, "deleted": 10000}


def test_a_table_that_changes_entirely_loads_and_one_that_shrinks_by_more_than_the_share_stops(bag):
    bag.source("update bag set b = 'w'")
    assert rerun(bag) == {"status": "ok", "inserted": 100, "updated": 0, "deleted": 100}
    bag.source("delete from bag where a > 40")
    bag.target("update _rowvioli.tables set requested_at = now()")
    assert "60 % of the rows would be deleted" in failed(bag)
    assert len(bag.target("select * from raw_erp.bag")) == 100


def test_a_column_that_comes_changes_every_row_once(bag):
    bag.source("alter table bag add c int default 5")
    assert rerun(bag) == {"status": "ok", "inserted": 100, "updated": 0, "deleted": 100}
    assert same(bag)
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}


def test_a_key_given_to_the_table_replaces_the_mirror_as_a_whole_and_one_taken_away_stops_as_before(bag):
    apply(bag, definition(bag, '"public.bag" = { key = ["a"] }\n'))
    assert rerun(bag)["inserted"] == 100
    apply(bag, definition(bag, BAG))
    bag.target("update _rowvioli.tables set requested_at = now()")
    assert "the change log raw_erp.bag__log exists" in failed(bag, "erp")


def test_a_table_whose_columns_have_the_names_of_the_diff_loads_and_changes(erp):  # noqa: F811
    names = ["_n", "_n_", "_n__", "_ctids", "_side", "_ctid", "_g", "_i", "generate_series"]
    erp.source(f"create table odd ({', '.join(f'{n} int' for n in names)})")
    erp.source(f"insert into odd select {', '.join('i' for _ in names)} from generate_series(1, 10) i")
    apply(erp, definition(erp, '"public.odd" = {}\n'))
    ok(erp)
    erp.source(f"delete from odd where _n <= 2; insert into odd values ({', '.join('11' for _ in names)})")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp, "erp")[1]["tables"]["raw_erp.odd"] == {"status": "ok", "inserted": 1, "updated": 0, "deleted": 2}
    assert rows(erp.target, "select * from raw_erp.odd") == rows(erp.source, "select * from odd")


def test_a_column_that_goes_stops_the_table_as_before_and_leaves_the_mirror(bag):
    bag.source("alter table bag drop column b")
    bag.target("update _rowvioli.tables set requested_at = now()")
    assert "column b is missing in the source, and no change log keeps its values" in failed(bag, "erp")
    assert len(bag.target("select * from raw_erp.bag")) == 100


def test_a_widened_column_keeps_the_mirrors_rows_unless_that_run_deletes_one_and_the_next_run_finds_nothing(bag):
    # an upgrade host's: every row was written anew, which fired a consumer's row triggers for each
    before = places(bag)
    bag.source("alter table bag alter column a type bigint")
    bag.source("insert into bag values (5000000000, 'big')")
    assert rerun(bag) == {"status": "ok", "inserted": 1, "updated": 0, "deleted": 0}
    assert same(bag)
    assert places(bag, "a < 5000000000") == before
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
    # the rewrite moves the copies the comparison found by their place: a run that also deletes writes them all
    bag.source("alter table bag alter column a type numeric")
    bag.source("delete from bag where a = 1; insert into bag values (1.5, 'half')")
    assert rerun(bag) == {"status": "ok", "inserted": 101, "updated": 0, "deleted": 101}
    assert same(bag)
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}


def test_a_table_of_which_exactly_half_of_the_rows_go_is_changed_by_its_difference(bag):
    before = places(bag, "a > 50")
    bag.source("delete from bag where a <= 50")
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 50}
    assert places(bag) == before
    bag.source("insert into bag select i, 'v' || i from generate_series(1, 50) i")
    assert rerun(bag)["inserted"] == 50
    bag.source("update bag set b = 'w' where a <= 51")  # one row more than half
    assert rerun(bag) == {"status": "ok", "inserted": 100, "updated": 0, "deleted": 100}
    assert same(bag)


def test_a_key_taken_away_from_a_table_without_a_change_log_replaces_the_mirror_as_a_whole(bag):
    apply(bag, definition(bag, '"public.bag" = { key = ["a"], log = false }\n'))
    assert rerun(bag)["inserted"] == 100
    apply(bag, definition(bag, BAG))
    assert rerun(bag) == {"status": "ok", "inserted": 100, "updated": 0, "deleted": 100}
    assert same(bag)


def test_a_reader_sees_the_old_or_the_new_state_and_one_in_repeatable_read_the_state_it_began_with(bag):
    bag.source("insert into bag select i, 'v' || i from generate_series(101, 1000) i")
    rerun(bag)
    seen, stop = set(), threading.Event()

    def read():
        with psycopg.connect(bag.target_url, autocommit=True) as c:
            while not stop.is_set():
                seen.add(c.execute("select count(*) from raw_erp.bag").fetchone()[0])

    reader = threading.Thread(target=read)
    reader.start()
    try:
        with psycopg.connect(bag.target_url) as held:
            held.execute("set transaction isolation level repeatable read")
            assert held.execute("select count(*) from raw_erp.bag").fetchone() == (1000,)
            for _ in range(3):
                bag.source("delete from bag where a <= 30")
                assert rerun(bag)["deleted"] == 30
                bag.source("insert into bag select i, 'v' || i from generate_series(1, 30) i")
                assert rerun(bag)["inserted"] == 30
            assert held.execute("select count(*) from raw_erp.bag").fetchone() == (1000,)
    finally:
        stop.set()
        reader.join()
    assert seen == {970, 1000}


def hold(rv, change, gone="a = 100"):
    """A run on the changed source that waits for its delete while a person holds the mirror; `change` is run on the
    mirror then, before the person lets go."""
    rv.source(f"delete from bag where {gone}")
    rv.target("update _rowvioli.tables set requested_at = now()")
    with psycopg.connect(rv.target_url) as person:
        person.execute("lock table raw_erp.bag in share row exclusive mode")
        worker = rv.start("run")
        until(lambda: waiting_on(rv, "raw_erp.bag", "RowExclusiveLock"))
        person.execute(change)
        person.commit()
    out, _ = worker.communicate(timeout=20)
    return out


def test_a_run_whose_mirror_was_rewritten_between_comparison_and_publishing_fails_and_the_next_run_succeeds(bag):
    bag.source("delete from bag where a <= 3")
    rerun(bag)  # the dead rows of this delete make the rewrite move the rest
    before = places(bag)
    out = hold(bag, "alter table raw_erp.bag alter column a type bigint")
    assert "was changed or rewritten while this run compared; nothing was published" in out
    assert sorted((a, b) for _, a, b in places(bag)) == sorted((a, b) for _, a, b in before)
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 1}
    assert same(bag)


def test_a_run_whose_mirror_holds_another_live_row_at_the_place_of_the_row_to_delete_deletes_nothing(bag):
    out = hold(bag, "delete from raw_erp.bag where a = 2; alter table raw_erp.bag alter column a type bigint",
               gone="a = 50")  # the rewrite moves the row after a = 50 into its place
    assert "was changed or rewritten while this run compared; nothing was published" in out
    assert sorted((a, b) for _, a, b in places(bag)) == [(i, f"v{i}") for i in range(1, 101) if i != 2]
    assert places(bag, "a = 51")[0][0] == "(0,50)"
    assert rerun(bag) == {"status": "ok", "inserted": 1, "updated": 0, "deleted": 1}


def test_a_run_whose_mirror_lost_a_row_by_hand_between_comparison_and_publishing_fails_and_the_next_run_succeeds(bag):
    before = places(bag)
    out = hold(bag, "delete from raw_erp.bag where a = 100")
    assert "was changed or rewritten while this run compared; nothing was published" in out
    assert places(bag) == [r for r in before if r[1] != 100]
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
    assert same(bag)


def test_a_table_that_inherits_from_the_mirror_does_not_change_what_a_run_finds(bag):
    bag.target("create table raw_erp.child (extra int) inherits (raw_erp.bag); insert into raw_erp.child values (1, 'x', 1)")
    assert rerun(bag) == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}


def test_a_consumers_row_trigger_on_insert_sees_the_planner_settings_the_session_began_with(bag):
    bag.target("create table seen (hash text, merge text)")
    bag.target("create function note() returns trigger language plpgsql as $$ begin insert into public.seen values "
               "(current_setting('enable_hashjoin'), current_setting('enable_mergejoin')); return null; end $$")
    bag.target("create trigger note after insert on raw_erp.bag for each row execute function note()")
    bag.source("delete from bag where a <= 3; insert into bag values (101, 'new')")
    assert rerun(bag)["deleted"] == 3
    assert bag.target("select * from seen") == [("on", "on")]
