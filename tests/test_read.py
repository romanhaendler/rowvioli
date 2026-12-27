"""`rowvioli read` (decision 65): a source read as a run reads it, without a target. And `batch`, which makes the batches of
a connector whose source gives dicts."""
import datetime
import os
import subprocess
from decimal import Decimal
from zoneinfo import ZoneInfo

import pyarrow as pa
import pytest

from conftest import ROWVIOLI

from rowvioli import stage
from rowvioli.contract import batch

UTC = pa.timestamp("us", tz="UTC")


def read(rv, options, *args, key='key = ["n"]', env=None):
    rv.definition({"erp.toml": '[erp]\ntype = "testing"\nmax_age = "1h"\n[erp.connection]\n'
                               'url = "testing://reader:$PW@nowhere/x"\ntoken = "Marke-0815-geheim"\n[erp.tables]\n'
                               f'numbers = {{ {", ".join(filter(None, [key, options]))} }}\n'})
    # no target and no key file: neither is needed
    return rv.run("read", "erp", *args, env={"PW": "Kennwort-9", "ROWVIOLI_TARGET_URL": "", "ROWVIOLI_KEY_FILE": "",
                                             **(env or {})})


def test_read_says_what_would_arrive(rv):
    r = read(rv, 'records = [{ n = 1, city = "Köln" }, { n = 2, city = "Bonn" }]')
    assert (r.returncode, r.stderr) == (0, "")
    assert r.stdout == "numbers: 2 rows in 1 batch; the key (n) is unique\n  n     int64\n  city  string\n"


def test_read_counts_nulls_and_names_a_column_without_a_value_and_the_type_the_target_casts_to(rv):
    r = read(rv, "rows = []", key="")
    assert r.stdout.startswith("numbers: 0 rows in 1 batch; no key\n")
    r = read(rv, 'rows = ["10.0.0.1"], meta = { "rowvioli:type" = "inet" }', key="")
    assert r.stdout == "numbers: 1 row in 1 batch; no key\n  n  inet\n", r.stdout


@pytest.mark.parametrize("options, key, said", [
    ("rows = [1, 1]", 'key = ["n"]', 'a key combination of ("n") occurs twice in the source'),
    ("rows = [1]", 'key = ["id"]', "table numbers has no column id, which the key names: give the table a key of the "
                                   "columns it has: n"),
    ('odd = "list"', 'key = ["n"]', 'connector "testing" delivered a list, not an Arrow record batch'),
    ('odd = "again"', 'key = ["n"]', 'connector "testing" delivered 3 rows with the same keys twice in a row'),
    ("nothing = true", 'key = ["n"]', "the connector delivered nothing, not even the columns")])
def test_read_fails_where_a_run_would(rv, options, key, said):
    r = read(rv, options, key=key)
    assert r.returncode == 1 and r.stdout.startswith("numbers: failed: ") and said in r.stdout, r.stdout + r.stderr


def test_read_into_a_pipe_nobody_reads_ends_without_a_word(rv):
    read(rv, "records = [{ n = 1 }]")  # writes the definition
    reader, writer = os.pipe()
    os.close(reader)
    p = subprocess.run([ROWVIOLI, "read", "erp"], cwd=rv.dir, stdout=writer, stderr=subprocess.PIPE, text=True, timeout=60,
                       env={**os.environ, "PW": "x", "ROWVIOLI_TARGET_URL": "", "ROWVIOLI_KEY_FILE": ""})
    os.close(writer)
    assert (p.returncode, p.stderr) == (1, "")


def test_read_keeps_the_connections_values_out_of_a_failure(rv):
    for when in ("at_once", "deep"):
        r = read(rv, f'fail = "{when}"')
        assert r.returncode == 1 and "cannot connect with" in r.stdout
        assert "Kennwort-9" not in r.stdout + r.stderr and "Marke-0815" not in r.stdout + r.stderr


def test_read_of_a_table_or_source_that_is_not_there_says_so(rv):
    assert read(rv, "", "other").stderr == "sources: source erp has no table other\n"
    assert rv.run("read", "crm", env={"PW": "x"}).stderr == "sources has no source crm\n"


def test_an_unknown_type_leads_to_the_skill(rv):
    rv.definition({"erp.toml": '[erp]\ntype = "weather"\nmax_age = "1h"\n[erp.connection]\nurl = "x"\n[erp.tables]\na = {}\n'})
    r = rv.run("read", "erp")
    assert r.returncode == 1 and "/.agents/skills/rowvioli-connector/SKILL.md shows how to write one" in r.stderr
    assert any(line.endswith("/skills/rowvioli-connector/SKILL.md") for line in rv.run("--help", env={"COLUMNS": "60"}).stdout.split("\n"))


def test_a_run_ends_when_the_source_gives_the_same_page_again(rv):
    """A source that ignores the page number: with a key it can only be wrong, and it would not end by itself."""
    rv.run("init"), rv.run("key", "new")
    rv.definition({"erp.toml": '[erp]\ntype = "testing"\nmax_age = "1h"\n[erp.connection]\nurl = "x://a:b@c/d"\n[erp.tables]\n'
                               'keyed = { key = ["n"], odd = "again" }\nkeyless = { odd = "again" }\n'})
    assert rv.run("apply", "sources").returncode == 0
    assert "delivered 3 rows with the same keys twice in a row" in rv.run("run", "erp", "keyed").stdout
    assert rv.run("run", "erp", "keyless").returncode == 0  # rows may occur more than once there
    assert rv.target("select count(*) from raw_erp.keyless") == [(6,)]


@pytest.mark.parametrize("value, type, arrives", [
    (5, pa.int64(), 5), (5, pa.float64(), 5.0), (True, pa.bool_(), True), ("Köln", pa.string(), "Köln"),
    ("1.2", pa.decimal128(10, 2), Decimal("1.20")), (12.5, pa.decimal128(10, 2), Decimal("12.50")),
    ("2026-01-02", pa.date32(), datetime.date(2026, 1, 2)), (None, pa.int64(), None), ([1, 2], pa.list_(pa.int64()), [1, 2]),
    ("2026-01-01T02:00:00+02:00", UTC, datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)),
    ("2026-01-01T00:00:00", UTC, datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)),
    (1767225600, pa.timestamp("s", tz="UTC"), datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)),
    # in the hour that comes twice in autumn Python takes no two zones for equal
    (datetime.datetime(2025, 10, 26, 2, 30, tzinfo=ZoneInfo("Europe/Berlin"), fold=1), UTC,
     datetime.datetime(2025, 10, 26, 1, 30, tzinfo=datetime.timezone.utc)),
    ("2026-01-01T00:00:00.1234567Z", UTC, datetime.datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=datetime.timezone.utc)),
    (datetime.time(10, 0, 0, 5), pa.time64("us"), datetime.time(10, 0, 0, 5)), (float("inf"), pa.float32(), float("inf")),
    ((1, 2), pa.list_(pa.int64()), [1, 2]), (datetime.timedelta(seconds=1), pa.duration("s"), datetime.timedelta(seconds=1))])
def test_batch_takes_what_fits(value, type, arrives):
    assert batch([{"c": value, "left out": 1}], pa.schema([("c", type)])).to_pylist() == [{"c": arrives}]


@pytest.mark.parametrize("value, type", [
    (12.5, pa.int64()), (True, pa.int64()), ("5", pa.int64()), (2**70, pa.int64()), (True, pa.float64()), (2**60 + 1, pa.float64()),
    (17, pa.bool_()), (5, pa.string()), (b"x", pa.string()), ({"a": 1}, pa.string()), ("x", pa.binary()),
    ("n/a", pa.decimal128(10, 2)), ("1.234", pa.decimal128(10, 2)), (True, pa.decimal128(10, 2)),
    (datetime.datetime(2026, 1, 1, 5), pa.date32()), ("2026-01-01T10:00:00Z", pa.timestamp("us")),
    (datetime.datetime(2026, 1, 1, 0, 0, 0, 500000), pa.timestamp("s")), (1767225600, UTC), (True, pa.timestamp("s")),
    (1767225600000, pa.timestamp("s", tz="UTC")),  # milliseconds: the year 57,000
    (datetime.time(10, 0, 0, 5), pa.time32("ms")), (datetime.time(10, tzinfo=datetime.timezone.utc), pa.time64("us")),
    (datetime.timedelta(seconds=1, microseconds=5), pa.duration("s")), (1e40, pa.float32()), (1e6, pa.float16()),
    (12.5, pa.dictionary(pa.int32(), pa.int64())), (b"x", pa.string_view()),
    ([1, 2.5], pa.list_(pa.int64())), ({"a": 1, "b": 2}, pa.struct([("a", pa.int64())]))])
def test_batch_refuses_what_arrow_would_bend_and_does_not_say_the_value(value, type):
    with pytest.raises(Exception, match="column c") as e:
        batch([{"c": value}], pa.schema([("c", type)]))
    assert e.type is Exception and repr(value) not in str(e.value) and str(value) not in str(e.value)


def test_batch_takes_the_ends_of_the_calendar_in_any_zone():
    """.NET's date for none, written with a local offset; Python cannot show it in UTC."""
    ends = [{"at": "0001-01-01T00:00:00+01:00"}, {"at": "9999-12-31T23:59:59-01:00"}]
    assert batch(ends, pa.schema([("at", UTC)])).column(0).cast(pa.int64()).to_pylist() == [
        -62135600400000000, 253402304399000000]


def test_batch_checks_each_value_and_names_the_row():
    at = pa.schema([("at", pa.timestamp("s"))])
    with pytest.raises(Exception, match="column at, row 2 of the batch"):
        batch([{"at": 5}, {"at": datetime.datetime(2026, 1, 1, 0, 0, 0, 900000)}], at)
    with pytest.raises(Exception, match="column n, row 3 of the batch: a value that does not fit int64"):
        batch(({"n": n, "m": 1} for n in (1, None, 2**70)), pa.schema([("n", pa.int64()), ("m", pa.int64())]))
    [row] = batch([{"n": [1.5, float("nan")]}], pa.schema([("n", pa.list_(pa.float64()))])).to_pylist()
    assert row["n"][0] == 1.5 and row["n"][1] != row["n"][1]
    for row, said in ((5, "an int"), ((1, 2), "a tuple"), (None, "a NoneType")):
        with pytest.raises(Exception, match=f"row 2 of the batch is {said}, not a dict"):
            batch([{"at": 5}, row], at)
    with pytest.raises(Exception, match="left_out is a list of names"):
        batch([{}], at, left_out="attached")


def test_read_agrees_with_a_run_on_an_empty_table_and_on_keys_arrow_cannot_group(rv):
    rv.source("create table empty(id int primary key, v text); create table u(id uuid primary key); "
              "insert into u values (gen_random_uuid()), (gen_random_uuid()); create table l(id int[] primary key); insert into l values ('{1}')")
    rv.definition({"pg.toml": f'[pg]\ntype = "postgres"\nmax_age = "1h"\n[pg.connection]\nurl = "{rv.source_url}"\n[pg.tables]\n'
                   + "".join(f'"public.{t}" = {{ key = ["id"] }}\n' for t in ("empty", "u", "l"))})
    r = rv.run("read", "pg")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "public.empty: 0 rows in 0 batches" in r.stdout and "public.u: 2 rows in 1 batch; the key (id) is unique" in r.stdout
    assert "public.l: 1 row in 1 batch; the key (id) is " in r.stdout


def test_a_page_that_repeats_is_found_by_its_keys_also_with_a_nan_in_it():
    page = pa.record_batch({"n": [1, 2], "temp": [1.5, float("nan")]})
    with pytest.raises(Exception, match="2 rows with the same keys twice in a row"):
        list(stage.stream(iter([page, page]), "x", ["n"]))
    assert len(list(stage.stream(iter([page, page]), "x"))) == 2


def test_pages_that_lack_the_key_are_not_taken_for_a_page_that_repeats():
    page = pa.record_batch({"id": pa.nulls(2, pa.int64()), "n": [1, 2]})
    with pytest.raises(Exception, match="the key column id is null in rows of the source or missing from its data"):
        stage.stream([page, page], "mine", ["id"]).read_all()
    pages = [pa.record_batch({"id": [1, 2], "hour": [hour] * 2}) for hour in (1, 2)]
    with pytest.raises(Exception, match=r"or the key \(\"id\"\) does not identify a row"):
        stage.stream(pages, "mine", ["id"]).read_all()


def test_batch_refuses_a_missing_field_unless_it_is_named_as_left_out():
    schema = pa.schema([("id", pa.int64()), ("city", pa.string())])
    with pytest.raises(Exception, match="column city: row 2 of the batch has no such field; .* name it in left_out"):
        batch([{"id": 1, "city": None}, {"id": 2, "town": "Bonn"}], schema)
    assert batch([{"id": 2}], schema, left_out=["city"]).to_pylist() == [{"id": 2, "city": None}]
    assert batch([], schema).schema == schema
