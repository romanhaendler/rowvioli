"""`rowvioli run`: one table from the source to its mirror (spec tests 4 rest, 5, 6, 7, 8, 21)."""
import importlib.metadata
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
import pytest

from conftest import until

SOURCE = """
create table customers (customer_no int primary key, name text, city text);
insert into customers values (1, 'Anna', 'Bonn'), (2, 'Ben', 'Essen'), (3, 'Cleo', null);
create table notes (txt text, n int);
insert into notes values ('a', 1), ('a', 1), ('b', null);
"""


def definition(rv, tables='"public.customers" = { key = ["customer_no"] }\n'):
    return f"""
[erp]
type = "postgres"
max_age = "1h"
[erp.connection]
url = "{rv.source_url}"
[erp.tables]
{tables}"""


@pytest.fixture
def erp(rv):
    """init, key, a source database with tables, and a definition with customers applied."""
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    for statement in SOURCE.strip().split(";\n"):
        rv.source(statement)
    apply(rv, definition(rv))
    return rv


def apply(rv, text):
    rv.definition({"erp.toml": text})
    r = rv.run("apply", "sources")
    assert r.returncode == 0, r.stderr


def run(rv, *args):
    """`rowvioli run`, returns (exit code, parsed JSON answer) once the tables it ran are no longer `loading`."""
    r = rv.run("run", *args)
    assert r.stdout, r.stderr
    answer = json.loads(r.stdout)
    if answer.get("tables"):
        let_go(rv, list(answer["tables"]))
    return r.returncode, answer


def let_go(rv, tables=None):
    """Waits until none of `tables` (target names, every one for None) shows `loading`: Postgres lets go of a run's
    table lock once it has processed the disconnect of the run's process, which on a loaded machine comes after the
    answer."""
    until(lambda: not rv.target("select 1 from _rowvioli.status where status = 'loading' and target_table = "
                                "any(coalesce(%s, array[target_table]))", [tables]))


def ok(rv, *args):
    code, answer = run(rv, *args)
    assert code == 0, answer


def rows(query, sql):
    return sorted(query(sql), key=repr)


def test_a_new_table_is_loaded_and_the_mirror_equals_the_source(erp):
    assert erp.target("select status, due_at <= now() from _rowvioli.status") == [("new", True)]
    code, answer = run(erp)
    assert code == 0
    assert answer["tables"] == {"raw_erp.customers": {"status": "ok", "inserted": 3, "updated": 0, "deleted": 0}}
    assert rows(erp.target, "select * from raw_erp.customers") == rows(erp.source, "select * from customers")
    assert erp.target("select status, attempts, reason from _rowvioli.status") == [("ok", 0, None)]


def test_a_second_run_reports_the_changes_and_the_change_log_holds_exactly_them(erp):
    ok(erp)
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.source("delete from customers where customer_no = 2")
    erp.source("insert into customers values (4, 'Dora', 'Bonn'), (5, 'Emil', null)")
    code, answer = run(erp, "erp")
    assert code == 0
    assert answer["tables"] == {"raw_erp.customers": {"status": "ok", "inserted": 2, "updated": 1, "deleted": 1}}
    assert rows(erp.target, "select * from raw_erp.customers") == rows(erp.source, "select * from customers")
    second = erp.target("select max(run) from _rowvioli.runs")[0][0]
    assert erp.target("select _op, customer_no, name, city from raw_erp.customers__log where _run = %s "
                      "order by customer_no", [second]) == [
        ("U", 1, "Anna", "Köln"), ("D", 2, "Ben", "Essen"), ("I", 4, "Dora", "Bonn"), ("I", 5, "Emil", None)]
    assert erp.target("select count(*) from raw_erp.customers__log") == [(3 + 4,)]


def test_runs_has_one_row_per_run_with_worker_times_status_and_counts(erp):
    ok(erp)
    erp.source("delete from customers where customer_no = 3")
    ok(erp, "erp", "public.customers")
    log = erp.target("""select worker, started_at <= finished_at, status, rows_read, inserted, updated, deleted, reason
                          from _rowvioli.runs order by run""")
    assert [r[1:] for r in log] == [(True, "ok", 3, 3, 0, 0, None), (True, "ok", 2, 0, 0, 1, None)]
    assert all(":" in worker for worker, *_ in log)
    assert erp.target("select status, attempts from _rowvioli.status") == [("ok", 0)]


def test_runs_record_the_version_of_the_program_and_of_the_driver_the_connector_reads_with(erp):  # story 38
    ok(erp)
    version = erp.run("--version").stdout.split()[-1]
    assert erp.target("select program_version, driver_version from _rowvioli.runs") == [
        (version, f"adbc-driver-postgresql {importlib.metadata.version('adbc-driver-postgresql')}")]


def test_a_driver_installed_without_its_metadata_loads_and_its_version_is_none(erp):
    (erp.dir / "site").mkdir()  # Python runs a sitecustomize it finds on the path at its start
    (erp.dir / "site" / "sitecustomize.py").write_text(
        "import importlib.metadata\nfound = importlib.metadata.version\n\n\ndef version(name):\n"
        "    if name == 'adbc-driver-postgresql':\n        raise importlib.metadata.PackageNotFoundError(name)\n"
        "    return found(name)\n\n\nimportlib.metadata.version = version\n")
    r = erp.run("run", env={"PYTHONPATH": str(erp.dir / "site")})
    assert r.returncode == 0, r.stdout + r.stderr
    assert erp.target("select driver_version from _rowvioli.runs") == [(None,)]


def test_a_run_process_that_may_start_no_thread_says_the_limit(erp):
    (erp.dir / "site").mkdir()  # the run process's watch of its worker, the first thread it starts, is refused
    (erp.dir / "site" / "sitecustomize.py").write_text(
        "import threading\nstart = threading.Thread.start\n\n\ndef refused(self):\n"
        "    if getattr(self._target, '__name__', '') == 'orphaned':\n"
        "        raise RuntimeError(\"can't start new thread\")\n    return start(self)\n\n\n"
        "threading.Thread.start = refused\n")
    r = erp.run("run", env={"PYTHONPATH": str(erp.dir / "site")})
    assert r.returncode == 1 and "can't start new thread: a limit of processes or threads" in r.stdout, r.stdout


def test_a_newer_program_s_init_between_the_run_process_s_connect_and_its_claim_is_named(erp):
    (erp.dir / "site").mkdir()  # in the run process only (`-m rowvioli.load`): an init of a newer program after connect
    (erp.dir / "site" / "sitecustomize.py").write_text(
        "import sys\nif sys.argv[0] == '-m':\n    from rowvioli import target\n    connect = target.connect\n\n"
        "    def newer(**options):\n        conn = connect(**options)\n"
        "        target.sql(conn, 'UPDATE _rowvioli.meta SET schema_version = schema_version + 1')\n"
        "        return conn\n\n    target.connect = newer\n")
    r = erp.run("run", env={"PYTHONPATH": str(erp.dir / "site")})
    assert r.returncode == 1 and "a newer rowvioli brought it there: install it here too" in r.stdout, r.stdout


def test_a_postgres_source_cuts_a_name_longer_than_63_bytes_itself_and_a_key_naming_the_long_name_fails(erp):
    long = "c" * 70  # cases A20: the source keeps 63 bytes of it, so a run never sees the long name (tests/test_file.py)
    erp.source(f'create table wide (k int primary key, "{long}" int)')
    erp.source("insert into wide values (1, 2)")
    apply(erp, definition(erp, '"public.wide" = { key = ["k"] }\n'))
    ok(erp, "erp", "public.wide")
    assert erp.target("select column_name from information_schema.columns where table_name = 'wide' order by 1") == [
        ("c" * 63,), ("k",)]
    apply(erp, definition(erp, f'"public.wide" = {{ key = ["{long}"] }}\n'))
    code, answer = run(erp, "erp", "public.wide")
    assert code == 1 and f"has no column {long}" in answer["tables"]["raw_erp.wide"]["reason"]


def test_an_enum_and_a_domain_arrive_as_text_and_as_their_base_type(erp):  # cases B14, as it is today
    erp.source("create type mood as enum ('a', 'b')")
    erp.source("create domain pos as int check (value > 0)")
    erp.source("create table moods (k int primary key, m mood, p pos)")
    erp.source("insert into moods values (1, 'a', 3)")
    apply(erp, definition(erp, '"public.moods" = { key = ["k"] }\n'))
    ok(erp, "erp", "public.moods")
    assert erp.target("select column_name, data_type from information_schema.columns where table_name = 'moods' "
                      "order by 1") == [("k", "integer"), ("m", "text"), ("p", "integer")]
    erp.source("alter type mood add value 'c'")
    erp.source("update moods set m = 'c'")
    ok(erp, "erp", "public.moods")
    assert erp.target("select m from raw_erp.moods") == [("c",)]


@pytest.mark.parametrize("key", ['{ key = ["id"] }', "{}"])
def test_a_domain_arrives_as_its_base_type_with_its_modifier_single_and_as_an_array(erp, key):
    # ticket arrays/03: an array of a domain over numeric arrived as text[], two dimensions flattened, in a run that
    # ended ok, one over inet as one text value; a single one over numeric without its modifier, over inet as text; a
    # domain over an array flattened. An array of a domain over an array holds arrays' texts, which no type holds as
    # arrays: it arrives as text[] of them (the driver failed on it)
    erp.source("create domain amount as numeric(10,2); create domain price as amount check (value > 0); "
               "create domain address as inet; create domain whole as int; create domain grid as int[]")
    domains = {"n": ("amount", "numeric(10,2)"), "p": ("price", "numeric(10,2)"), "ip": ("address", "inet"),
               "w": ("whole", "integer")}
    erp.source("create table doms (id int, " + ", ".join(f"{c} {d}, {c}s {d}[]" for c, (d, _) in domains.items())
               + ", g grid, gs grid[])")
    erp.source("insert into doms values (1, 1.5, '{{1.5,2},{3,4}}', 2, '[0:1]={1,2}', '10.0.0.1/8', "
               "'{{10.0.0.1},{::1}}', 7, '{{1,2},{3,4}}', '{{5,6},{7,8}}', '{\"{1,2}\",\"{{3,4},{5,6}}\"}'), "
               "(2, null, '{}', null, '{null}', null, '{}', null, '{}', null, '{NULL}')")
    apply(erp, definition(erp, f'"public.doms" = {key}\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.doms") == [("id", "integer")] + [
        (c + s, b + "[]" * bool(s)) for c, (_, b) in domains.items() for s in ("", "s")] + [
        ("g", "integer[]"), ("gs", "text[]")]
    cols = ", ".join(f"{c}::text, {c}s::text" for c in domains) + ", g::text, gs::text"
    assert rows(erp.target, f"select id, {cols} from raw_erp.doms") == rows(erp.source, f"select id, {cols} from doms")
    assert run(erp, "erp")[1]["tables"]["raw_erp.doms"] == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}


def test_an_array_of_a_domain_whose_name_holds_a_double_quote_or_a_backslash_arrives_with_its_type(erp):
    # the driver wrote the domain's name unescaped into JSON, and its schema failed with UNCLOSED_STRING
    erp.source('create domain "add""r" as inet; create domain "add\\r" as macaddr; '
               'create table doms (id int primary key, a "add""r"[], b "add\\r"[], c int)')
    erp.source("insert into doms values (1, '{10.0.0.1}', '{08:00:2b:01:02:03}', 7)")
    apply(erp, definition(erp, '"public.doms" = { key = ["id"] }\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.doms") == [("id", "integer"), ("a", "inet[]"), ("b", "macaddr[]"),
                                                 ("c", "integer")]
    assert erp.target("select a::text, b::text, c from raw_erp.doms") == [("{10.0.0.1}", "{08:00:2b:01:02:03}", 7)]


NOTES = '"public.notes" = {}\n'


def test_a_table_without_a_key_is_replaced_as_a_whole_and_has_no_change_log(erp):
    apply(erp, definition(erp, NOTES))
    assert run(erp)[1]["tables"] == {"raw_erp.notes": {"status": "ok", "inserted": 3, "updated": 0, "deleted": 0}}
    erp.source("delete from notes where txt = 'a'")
    erp.source("insert into notes values ('c', 3)")
    assert run(erp, "erp")[1]["tables"] == {
        "raw_erp.notes": {"status": "ok", "inserted": 2, "updated": 0, "deleted": 3}}
    assert rows(erp.target, "select * from raw_erp.notes") == rows(erp.source, "select * from notes")
    assert erp.target("select to_regclass('raw_erp.notes__log')") == [(None,)]


def column_types(rv, table):
    return rv.target("""select attname, format_type(atttypid, atttypmod) from pg_attribute
                         where attrelid = %s::regclass and attnum > 0 and not attisdropped order by attnum""", [table])


FAITHFUL = {"b": "bytea", "u": "uuid", "ts": "timestamp without time zone", "tz": "timestamp with time zone",
            "d": "date", "t": "time without time zone", "i": "interval", "f": "double precision",
            "ints": "integer[]", "texts": "text[]", "uuids": "uuid[]", "tzs": "timestamp with time zone[]"}


def test_types_the_driver_carries_arrive_unchanged(erp):
    erp.source("create table plain (id int primary key, "
               + ", ".join(f"{c} {t}" for c, t in FAITHFUL.items()) + ")")
    erp.source(r"""insert into plain values (1, '\x00ff', gen_random_uuid(), '0001-01-01 12:00',
                   '2020-01-01 12:00+14', '2020-02-29', '23:59:59.999999', '1 mon 2 days 03:04:05', '-Infinity',
                   '{1,null}', '{a,"b c"}', array[gen_random_uuid()], '{2020-01-01 00:00+00}'),
                   (2, null, null, null, null, null, null, null, null, null, null, null, null)""")
    apply(erp, definition(erp, '"public.plain" = { key = ["id"] }\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.plain") == [("id", "integer"), *FAITHFUL.items()]
    assert rows(erp.target, "select * from raw_erp.plain") == rows(erp.source, "select * from plain")
    assert run(erp, "erp")[1]["tables"]["raw_erp.plain"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                             "deleted": 0}


def test_json_and_jsonb_arrive_as_jsonb_and_load_on_every_run(erp):
    erp.source("create table docs (id int primary key, j json, b jsonb, bs jsonb[])")
    erp.source("""insert into docs values (1, '{"a": 1}', '{"b": [1, 2]}', array['{}'::jsonb]), (2, null, null, null)""")
    apply(erp, definition(erp, '"public.docs" = { key = ["id"] }\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.docs") == [("id", "integer"), ("j", "jsonb"), ("b", "jsonb"),
                                                ("bs", "jsonb[]")]
    erp.source("""update docs set b = '{"b": 3}' where id = 1""")
    assert run(erp, "erp")[1]["tables"]["raw_erp.docs"] == {"status": "ok", "inserted": 0, "updated": 1,
                                                            "deleted": 0}
    assert rows(erp.target, "select id, j::text, b::text, bs::text from raw_erp.docs") == rows(
        erp.source, "select id, j::jsonb::text, b::text, bs::text from docs")


# the types Postgres brings that the driver cannot name and whose equality is identity, with two values each: they
# arrive with their type, single and as an array; bit and varbit as bit varying, timetz without its precision
NAMED = {"ip": ("inet", "10.0.0.1/8", "::1"), "cd": ("cidr", "10.0.0.0/8", "::/0"),
         "mc": ("macaddr", "08:00:2b:01:02:03", "00:00:00:00:00:00"),
         "m8": ("macaddr8", "08:00:2b:01:02:03:04:05", "ff:ff:ff:ff:ff:ff:ff:ff"), "bt": ("bit(3)", "101", "010"),
         "vb": ("varbit(5)", "10111", ""), "tt": ("timetz(2)", "10:00:00.12+02", "24:00:00-07"),
         "tv": ("tsvector", "'a':1A 'b':2", "a fat cat"), "tq": ("tsquery", "'a' & !'b' <-> 'c'", "x"),
         "ls": ("pg_lsn", "16/B374D848", "0/0"), "x8": ("xid8", "123", "0"), "r4": ("int4range", "[1,5)", "empty"),
         "r8": ("int8range", "[1,)", "(,)"), "rn": ("numrange", "[1.5,2.50]", "(-1,0)"),
         "rs": ("tsrange", "[2024-01-01 00:00,infinity)", "(,2024-01-01 10:00:00.5]"),
         "rz": ("tstzrange", "[2024-01-01 00:00+02,infinity)", "empty"),
         "rd": ("daterange", "[2024-01-01,2024-02-01)", "(,)"),
         "n4": ("int4multirange", "{[1,3),[5,8)}", "{}"), "n8": ("int8multirange", "{[1,)}", "{}"),
         "nn": ("nummultirange", "{[1.5,2)}", "{}"), "ns": ("tsmultirange", "{[2024-01-01,2024-01-02)}", "{}"),
         "nz": ("tstzmultirange", '{["2024-01-01 00:00+00","2024-01-02 00:00+00")}', "{}"),
         "nd": ("datemultirange", "{[2024-01-01,2024-01-05)}", "{}")}


@pytest.mark.parametrize("key", ['{ key = ["id"] }', "{}"])
def test_types_the_driver_cannot_name_whose_equality_is_identity_arrive_with_their_type_single_and_as_arrays(erp, key):
    erp.source("create table odd (id int, " + ", ".join(f"{c} {t}, {c}_a {t}[]" for c, (t, _, _) in NAMED.items())
               + ")")
    for at in (1, 2):
        erp.source(f"insert into odd values ({at}, " + ", ".join(f"%s::{t}, array[%s::{t}, null]"
                                                                 for t, _, _ in NAMED.values()) + ")",
                   [v for _, *two in NAMED.values() for v in (two[at - 1], two[at - 1])])
    erp.source("insert into odd (id) values (3)")
    erp.source("insert into odd (id, ip_a, r4_a) values (4, '{}', '{{\"[1,2)\"},{empty}}')")  # empty, two dimensions
    apply(erp, definition(erp, f'"public.odd" = {key}\n'))
    ok(erp)
    named = {"bit(3)": "bit varying", "varbit(5)": "bit varying", "timetz(2)": "time with time zone"}
    assert column_types(erp, "raw_erp.odd") == [("id", "integer")] + [
        (c + a, erp.source(f"select format_type('{named.get(t, t)}'::regtype, null)")[0][0] + "[]" * bool(a))
        for c, (t, _, _) in NAMED.items() for a in ("", "_a")]
    cols = ", ".join(f"{c}::text, {c}_a::text" for c in NAMED)
    assert rows(erp.target, f"select id, {cols} from raw_erp.odd") == rows(erp.source, f"select id, {cols} from odd")
    assert run(erp, "erp")[1]["tables"]["raw_erp.odd"] == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}


def test_types_without_an_equality_that_is_identity_or_that_the_target_may_lack_stay_text(erp):
    # xml has no equality, box compares areas, citext ignores case; an enum, a domain over one and a composite are a
    # person's (the driver reads a composite as a struct, which it cannot write: the run failed with its words)
    citext = bool(erp.source("select 1 from pg_available_extensions where name = 'citext'"))
    erp.source("create type mood as enum ('sad', 'ok'); create domain feeling as mood; "
               "create type pair as (a int, b text)" +
               ("; create extension citext" if citext else ""))
    stay = {"x": "xml", "bx": "box", "e": "mood", "a": "feeling", "xs": "xml[]", "bxs": "box[]", "p": "pair",
            "ps": "pair[]",
            **({"ci": "citext"} if citext else {})}
    erp.source(f"create table odd (id int primary key, {', '.join(f'{c} {t}' for c, t in stay.items())})")
    values = {"x": "<a>b</a>", "bx": "(1,1),(0,0)", "e": "sad", "a": "ok", "xs": "{<a/>}", "bxs": "{(1,1),(0,0)}",
              "ci": "Anna", "p": '(1,"x, y")', "ps": '{"(2,z)"}'}
    erp.source(f"insert into odd values (1, {', '.join(['%s'] * len(stay))}), (2{', null' * len(stay)})",
               [values[c] for c in stay])
    apply(erp, definition(erp, '"public.odd" = { key = ["id"] }\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.odd") == [("id", "integer")] + [(c, "text") for c in stay]
    cols = ", ".join(f"{c}::text" for c in stay)
    assert rows(erp.target, f"select id, {cols} from raw_erp.odd") == rows(erp.source, f"select id, {cols} from odd")
    erp.source("update odd set bx = '(2,1),(0,0)' where id = 1")
    assert run(erp, "erp")[1]["tables"]["raw_erp.odd"] == {"status": "ok", "inserted": 0, "updated": 1, "deleted": 0}


def test_money_arrives_as_numeric_with_its_amount_and_loads_on_every_run(erp):
    erp.source("create table fees (id int primary key, m money, ms money[])")
    erp.source("insert into fees values (1, '12.50', '{1.05,-3}'), (2, null, null)")
    apply(erp, definition(erp, '"public.fees" = { key = ["id"] }\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.fees") == [("id", "integer"), ("m", "numeric"), ("ms", "numeric[]")]
    assert rows(erp.target, "select id, m, ms from raw_erp.fees") == [
        (1, Decimal("12.50"), [Decimal("1.05"), Decimal("-3.00")]), (2, None, None)]
    assert run(erp, "erp")[1]["tables"]["raw_erp.fees"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                            "deleted": 0}


def test_an_oid_above_2_31_arrives_as_bigint_single_and_in_an_array(erp):
    erp.source("create table objects (id int primary key, o oid, os oid[])")
    erp.source("insert into objects values (1, 4000000000, '{4000000000,1}'), (2, null, null)")
    apply(erp, definition(erp, '"public.objects" = { key = ["id"] }\n'))
    ok(erp)  # the driver read it as a signed 32-bit integer: -294967296
    assert column_types(erp, "raw_erp.objects") == [("id", "integer"), ("o", "bigint"), ("os", "bigint[]")]
    assert rows(erp.target, "select * from raw_erp.objects") == [(1, 4000000000, [4000000000, 1]), (2, None, None)]


def test_a_regproc_single_and_in_an_array_arrives_as_the_bigint_of_its_oid_also_above_2_31(erp):
    erp.source("create table procs (id int primary key, p regproc, ps regproc[])")  # names, read as their oids
    erp.source("insert into procs values (1, 'now', '{now,pg_backend_pid}'), (2, null, null), "
               "(3, 4000000000::oid::regproc, array[4000000000::oid::regproc])")
    apply(erp, definition(erp, '"public.procs" = { key = ["id"] }\n'))
    ok(erp)  # the driver read them as signed 32-bit integers: -294967296
    assert column_types(erp, "raw_erp.procs") == [("id", "integer"), ("p", "bigint"), ("ps", "bigint[]")]
    assert rows(erp.target, "select * from raw_erp.procs") == rows(
        erp.source, "select id, p::oid::bigint, ps::oid[]::bigint[] from procs")
    assert erp.target("select p, ps from raw_erp.procs where id = 3") == [(4000000000, [4000000000])]


# arrays of the types the driver reads as lists, with two values each, and the type the mirror has: the one the list
# made, so that a mirror of before keeps its column, but for numeric and money, oid and json
ARRAYS = {"i": ("int[]", "1", "-2147483648", "integer[]"), "si": ("smallint[]", "1", "-32768", "smallint[]"),
          "bi": ("bigint[]", "9223372036854775807", "-1", "bigint[]"), "r": ("real[]", "1.5", "3.4028235e38", "real[]"),
          "f": ("float8[]", "NaN", "-0", "double precision[]"), "b": ("bool[]", "t", "f", "boolean[]"),
          "d": ("date[]", "infinity", "4713-01-01 BC", "date[]"),
          "tm": ("time(3)[]", "24:00:00", "10:00:00.5", "time without time zone[]"),
          "ts": ("timestamp(3)[]", "infinity", "0044-03-15 12:00 BC", "timestamp without time zone[]"),
          "tz": ("timestamptz[]", "infinity", "1800-01-01 00:00:00+00", "timestamp with time zone[]"),
          "iv": ("interval[]", "-1 mons +2 days -03:04:05", "1 year -2 days", "interval[]"),
          "u": ("uuid[]", "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "00000000-0000-0000-0000-000000000000", "uuid[]"),
          "by": ("bytea[]", r"\xdead00", r"\x", "bytea[]"), "j": ("jsonb[]", '{"a": [1, "x"]}', "null", "jsonb[]"),
          "js": ("json[]", '{"a":  1, "a": 2}', "[]", "jsonb[]"), "t": ("text[]", r'x,y "q" \ {b}', "NULL", "text[]"),
          "vc": ("varchar(5)[]", "abc", "", "text[]"), "ch": ("char(3)[]", "ab", "c", "text[]"),
          "nm": ("name[]", "pg_class", "x y", "text[]"), "en": ("mood[]", "sad", "ok", "text[]"),
          "n": ("numeric(10,2)[]", "1.50", "-0.01", "numeric(10,2)[]"),
          "nu": ("numeric[]", "NaN", "-Infinity", "numeric[]"),
          "m": ("money[]", "1.50", "-2", "numeric[]"), "o": ("oid[]", "4000000000", "1", "bigint[]"),
          "dm": ("whole[]", "7", "-1", "integer[]")}


@pytest.mark.parametrize("key", ['{ key = ["id"] }', "{}"])
def test_arrays_arrive_with_their_type_dimensions_lower_bounds_nulls_and_values(erp, key):
    erp.source("create type mood as enum ('sad', 'ok'); create domain whole as int")
    erp.source("create table arrays (id int, " + ", ".join(f"{c} {t}" for c, (t, *_) in ARRAYS.items()) + ")")
    erp.source("insert into arrays (id) select generate_series(1, 5)")
    for c, (t, one, two, _) in ARRAYS.items():  # a null in it, empty, two dimensions, a lower bound of 0, null
        erp.source(f"""update arrays set {c} = case id when 1 then array[%s, null]::{t} when 2 then '{{}}'
                         when 3 then array[[%s, %s], [%s, %s]]::{t}
                         when 4 then ('[0:1]=' || array[%s, %s]::{t}::text)::{t} end""", [one, one, two, two, one, one, two])
    apply(erp, definition(erp, f'"public.arrays" = {key}\n'))
    ok(erp)
    assert column_types(erp, "raw_erp.arrays") == [("id", "integer")] + [(c, m) for c, (*_, m) in ARRAYS.items()]
    cast = {"js": "::jsonb[]", "m": "::numeric[]", "o": "::bigint[]"}
    text = "select id, {} from {}"
    assert rows(erp.target, text.format(", ".join(f"{c}::text, array_dims({c})" for c in ARRAYS), "raw_erp.arrays")) \
        == rows(erp.source, text.format(", ".join(f"{c}{cast.get(c, '')}::text, array_dims({c})" for c in ARRAYS),
                                        "arrays"))
    assert erp.target("select array_dims(i), i[0] from raw_erp.arrays where i[0] is not null") == [("[0:1]", 1)]
    assert run(erp, "erp")[1]["tables"]["raw_erp.arrays"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                              "deleted": 0}


def test_a_mirror_with_a_json_column_from_before_fails_naming_the_column_and_stays(erp):
    erp.source("""create table docs (id int primary key, j json); insert into docs values (1, '{"a": 1}')""")
    apply(erp, definition(erp, '"public.docs" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("alter table raw_erp.docs alter j type json")  # as an earlier build left it
    assert run(erp, "erp")[0] == 1
    assert erp.target("select reason from _rowvioli.status") == [
        ("column j of the mirror has the type json, of another family than the jsonb it has in the change log, and a "
         'run does not change it back; drop it from the mirror and the next run brings it again: ALTER TABLE "raw_erp".'
         '"docs" DROP COLUMN "j"',)]
    assert erp.target("select j::text from raw_erp.docs") == [('{"a": 1}',)]
    erp.target('ALTER TABLE "raw_erp"."docs" DROP COLUMN "j"')  # the way out
    ok(erp, "erp")
    assert erp.target("select pg_typeof(j)::text, j::text from raw_erp.docs") == [("jsonb", '{"a": 1}')]


def test_a_json_column_from_before_in_mirror_and_change_log_goes_and_comes_back_as_jsonb(erp):  # ticket 15, P2
    erp.source("""create table docs (id int primary key, j json, js json[]);
                  insert into docs values (1, '{"a": 1}', array['{"b": 2}'::json]), (2, null, null)""")
    apply(erp, definition(erp, '"public.docs" = { key = ["id"] }\n'))
    ok(erp)
    erp.target("drop view raw_erp.docs__history")  # as an earlier build left them; the run creates the view again
    for table in ("raw_erp.docs", "raw_erp.docs__log"):
        erp.target(f"alter table {table} alter j type json, alter js type json[]")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert column_types(erp, "raw_erp.docs") == [("id", "integer"), ("j", "jsonb"), ("js", "jsonb[]")]
    assert rows(erp.target, "select id, j::text, js::text from raw_erp.docs") == [
        (1, '{"a": 1}', '{"{\\"b\\": 2}"}'), (2, None, None)]
    [(run_,)] = erp.target("select max(run) from _rowvioli.runs")  # the change log keeps the old values as they were
    assert erp.target(f"select _run = {run_}, pg_typeof(j__{run_})::text, j__{run_}::text, j::text from "
                      "raw_erp.docs__log where id = 1 order by _run") == [
        (False, "json", '{"a": 1}', None), (True, "json", None, '{"a": 1}')]
    assert run(erp, "erp")[1]["tables"]["raw_erp.docs"] == {"status": "ok", "inserted": 0, "updated": 0,
                                                            "deleted": 0}


def test_run_exits_1_when_a_table_fails_and_names_every_table_it_touched(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"] }\n' + NOTES
                          + '"public.missing" = { key = ["id"] }\n'))
    code, answer = run(erp)
    assert code == 1
    assert set(answer["tables"]) == {"raw_erp.customers", "raw_erp.notes", "raw_erp.missing"}
    assert answer["tables"]["raw_erp.customers"]["status"] == "ok"
    failed = answer["tables"]["raw_erp.missing"]
    assert failed["status"] == "failed" and "missing" in failed["reason"]
    assert isinstance(answer["seconds"], float)
    assert erp.target("select status, reason is not null from _rowvioli.status where source_table = 'public.missing'"
                      ) == [("failed", True)]
    assert erp.target("select r.status, r.reason is not null from _rowvioli.runs r join _rowvioli.tables t "
                      "on t.id = r.table where t.source_table = 'public.missing'") == [("failed", True)]
    assert erp.target("select to_regclass('raw_erp.missing')") == [(None,)]


def test_run_ends_with_0_and_does_nothing_when_nothing_is_due(erp):
    ok(erp)
    code, answer = run(erp)
    assert (code, answer["tables"]) == (0, {})
    assert erp.target("select count(*) from _rowvioli.runs") == [(1,)]


def test_a_fresh_table_with_a_load_time_after_its_last_run_is_loaded_once(erp):
    ok(erp)
    erp.target("update _rowvioli.tables set loaded_at = now() - interval '30 minutes',"
               " attempted_at = now() - interval '30 minutes'")
    assert run(erp)[1]["tables"] == {}  # fresh by its maximum age
    passed = datetime.now(timezone.utc) - timedelta(minutes=10)
    apply(erp, definition(erp, f'"public.customers" = {{ key = ["customer_no"], at = ["{passed:%H:%M}"], '
                               'timezone = "UTC" }\n'))
    erp.source("insert into customers values (9, 'Ida', 'Ulm')")
    code, answer = run(erp)
    assert code == 0
    assert answer["tables"] == {"raw_erp.customers": {"status": "ok", "inserted": 1, "updated": 0, "deleted": 0}}
    assert run(erp)[1]["tables"] == {}
    assert erp.target("select count(*) from _rowvioli.runs") == [(2,)]


def test_run_source_table_loads_a_table_that_is_not_due(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"] }\n' + NOTES))
    ok(erp)
    erp.source("insert into customers values (9, 'Ida', 'Ulm')")
    code, answer = run(erp, "erp", "public.customers")
    assert code == 0 and list(answer["tables"]) == ["raw_erp.customers"]
    assert answer["tables"]["raw_erp.customers"]["inserted"] == 1
    assert erp.target("select source_table, count(*) from _rowvioli.runs r join _rowvioli.tables t "
                      "on t.id = r.table group by 1 order by 1") == [("public.customers", 2), ("public.notes", 1)]


def test_a_disabled_table_is_not_loaded_again_and_its_mirror_stays(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"] }\n' + NOTES))
    ok(erp)
    apply(erp, definition(erp, NOTES))
    erp.target("update _rowvioli.tables set requested_at = now()")  # even a request does not load it
    code, answer = run(erp)
    assert code == 0 and list(answer["tables"]) == ["raw_erp.notes"]
    r = erp.run("run", "erp", "public.customers")
    assert r.returncode == 1 and "public.customers" in r.stderr
    assert erp.target("select count(*) from _rowvioli.runs r join _rowvioli.tables t on t.id = r.table "
                      "where t.source_table = 'public.customers'") == [(1,)]
    assert rows(erp.target, "select * from raw_erp.customers") == rows(erp.source, "select * from customers")


def applied_while_notes_loads(erp, tables):
    """Loads raw_erp.notes, then holds its next run at reading the source while `tables` is applied and the
    memos (same columns, other rows) are loaded. Returns that run's answer once the source lets it read on."""
    erp.source("create table memos (txt text, n int)")
    erp.source("insert into memos values ('m', 7), ('n', 8), ('o', 9)")
    apply(erp, definition(erp, NOTES))
    ok(erp)
    erp.source("insert into notes values ('c', 3)")  # read by the held run, so that it would change the mirror
    with psycopg.connect(erp.source_url) as holder:
        holder.execute("lock table notes in access exclusive mode")
        held = erp.start("run", "erp", "public.notes")
        until(lambda: erp.source("select 1 from pg_locks where not granted and relation = 'notes'::regclass"))
        apply(erp, definition(erp, tables))
        if "public.memos" in tables:
            ok(erp, "erp", "public.memos")
        holder.rollback()
    out, _ = held.communicate(timeout=30)
    return json.loads(out)["tables"]


@pytest.mark.parametrize("tables, notes_now", [
    ('"public.memos" = { target_table = "notes" }\n', None),  # notes leaves the definition, memos takes its name
    ('"public.notes" = { target_table = "memos" }\n"public.memos" = { target_table = "notes" }\n', "raw_erp.memos"),
])
def test_a_run_whose_target_name_apply_gave_to_another_table_publishes_nothing(erp, tables, notes_now):
    answer = applied_while_notes_loads(erp, tables)
    assert rows(erp.target, "select * from raw_erp.notes") == rows(erp.source, "select * from memos")
    if notes_now:  # the next run of notes loads its new name
        assert answer["raw_erp.notes"] == {"status": "failed", "reason": (
            f"the target name changed to {notes_now} while this run loaded raw_erp.notes; nothing was published, "
            f"the next run loads {notes_now}")}
        assert answer[notes_now]["status"] == "ok"
        assert rows(erp.target, f"select * from {notes_now}") == rows(erp.source, "select * from notes")
    else:
        assert answer == {"raw_erp.notes": {"status": "failed", "reason": "the table left the definition while this "
                                            "run loaded raw_erp.notes; nothing was published"}}


@pytest.mark.parametrize("setting, now", [('target_table = "clients"', "raw_erp.clients"),
                                          ('target_schema = "crm"', "crm.notes")])
def test_a_run_whose_target_name_changes_while_it_loads_publishes_nothing_and_the_next_run_loads_the_new_name(
        erp, setting, now):
    before = rows(erp.source, "select * from notes")
    answer = applied_while_notes_loads(erp, f'"public.notes" = {{ {setting} }}\n')
    assert answer == {"raw_erp.notes": {"status": "failed", "reason": (
                          f"the target name changed to {now} while this run loaded raw_erp.notes; nothing was "
                          f"published, the next run loads {now}")},
                      now: {"status": "ok", "inserted": 4, "updated": 0, "deleted": 0}}
    assert rows(erp.target, "select * from raw_erp.notes") == before
    assert erp.target("select status, reason from _rowvioli.status") == [("ok", None)]


def test_a_source_with_reordered_columns_still_gives_a_correct_mirror_and_change_log(erp):
    ok(erp)
    # same names and types, the two text columns swapped
    erp.source("create table c2 (customer_no int primary key, city text, name text)")
    erp.source("insert into c2 select customer_no, city, name from customers")
    erp.source("drop table customers")
    erp.source("alter table c2 rename to customers")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.source("insert into customers values (4, 'Bonn', 'Dora')")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert rows(erp.target, "select customer_no, name, city from raw_erp.customers") == rows(
        erp.source, "select customer_no, name, city from customers")
    second = erp.target("select max(run) from _rowvioli.runs")[0][0]
    assert erp.target("select _op, customer_no, name, city from raw_erp.customers__log where _run = %s "
                      "order by customer_no", [second]) == [("U", 1, "Anna", "Köln"), ("I", 4, "Dora", "Bonn")]


@pytest.mark.parametrize("command", ["run", "work"])
def test_run_and_work_name_a_missing_target_url_at_start(rv, command):
    r = rv.run(command, env={"ROWVIOLI_TARGET_URL": ""}, timeout=10)
    assert r.returncode != 0 and "ROWVIOLI_TARGET_URL" in r.stderr


@pytest.mark.parametrize("command", ["init", "status", "run", "work"])
def test_an_unreachable_target_gives_the_drivers_message_without_password_or_traceback(rv, command):
    assert rv.run("key", "new").returncode == 0  # `run` and `work` check the key file before they connect
    r = rv.run(command, env={"ROWVIOLI_TARGET_URL": "postgresql://u:pass%25word@127.0.0.1:1/db"}, timeout=10)
    assert r.returncode == 1 and "Failed to connect" in r.stderr and "Traceback" not in r.stderr, r.stderr
    # libpq quotes a password that is not valid percent-encoding in its message
    r = rv.run(command, env={"ROWVIOLI_TARGET_URL": "postgresql://u:geheim%zz@127.0.0.1:1/db"}, timeout=10)
    assert r.returncode == 1 and "invalid percent-encoded token" in r.stderr and "geheim" not in r.stderr, r.stderr


@pytest.mark.parametrize("char, encoded", [("/", "%2F"), ("?", "%3F")])
def test_a_password_with_an_unencoded_slash_or_question_mark_is_refused_without_printing_it(rv, char, encoded):
    url = f"postgresql://u:Xk3Zq9{char}tR2mWv@127.0.0.1:1/db"
    r = rv.run("status", env={"ROWVIOLI_TARGET_URL": url}, timeout=10)
    assert r.returncode == 1 and encoded in r.stderr and "percent-encoded" in r.stderr, r.stderr
    assert "Xk3Zq9" not in r.stdout + r.stderr and "tR2mWv" not in r.stdout + r.stderr, r.stderr


@pytest.mark.parametrize("url", ["postgresql://127.0.0.1:1/db", "postgresql://u:p%2Fq@[::1]:1/db",
                                 "postgresql://127.0.0.1:1/db?options=-c%20x=a@b",
                                 "postgresql://[::1]/db?application_name=a@b",
                                 "postgresql://u:ab#cd@127.0.0.1:1/db",  # the driver takes a # as it is
                                 "postgresql://127.0.0.1:1,localhost/db?application_name=a@b",
                                 "postgresql://127.0.0.1:/db?port=1&application_name=a@b"])
def test_a_valid_address_still_gets_to_a_connection_attempt(rv, url):
    r = rv.run("status", env={"ROWVIOLI_TARGET_URL": url}, timeout=10)
    assert r.returncode == 1 and "Failed to connect" in r.stderr, r.stderr


@pytest.mark.parametrize("command", ["run", "work"])
def test_run_and_work_refuse_fewer_than_one_slot(rv, command):
    # with no slot nothing can start, so `run` would wait forever for what is due
    r = rv.run(command, "--slots", "0", timeout=10)
    assert r.returncode == 2 and "--slots must be at least 1" in r.stderr
    assert "--slots SLOTS  how many tables it loads at a time (default 4)" in rv.run(command, "--help").stdout


def test_the_help_names_the_variables_of_the_target_and_the_key_file(rv):
    text = " ".join(rv.run("--help").stdout.split())
    assert "ROWVIOLI_TARGET_URL: the target, a postgresql:// URL" in text, text
    assert "ROWVIOLI_KEY_FILE: the private key of run, work and list, without it worker.key here" in text, text


@pytest.mark.parametrize("name", [("erp", "public.nosuch"), ("nosuch", "public.customers"), ("erp", "public.notes"),
                                  ("nosuch",)])
def test_run_with_an_unknown_or_disabled_name_exits_1_and_loads_nothing(erp, name):
    apply(erp, definition(erp, NOTES))
    apply(erp, definition(erp))  # notes disabled, customers due
    r = erp.run("run", *name)
    assert r.returncode == 1 and " ".join(name) in r.stderr
    assert erp.target("select count(*) from _rowvioli.runs") == [(0,)]


def test_log_false_gives_no_change_log(erp):
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], log = false }\n'))
    ok(erp)
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    assert run(erp, "erp")[1]["tables"] == {
        "raw_erp.customers": {"status": "ok", "inserted": 0, "updated": 1, "deleted": 0}}
    assert rows(erp.target, "select * from raw_erp.customers") == rows(erp.source, "select * from customers")
    assert erp.target("select to_regclass('raw_erp.customers__log')") == [(None,)]


def test_a_composite_key_mirrors_and_logs_correctly(erp):
    erp.source("create table lines (order_no int, line_no int, item text, primary key (order_no, line_no))")
    erp.source("insert into lines values (1, 1, 'a'), (1, 2, 'b'), (2, 1, 'c')")
    apply(erp, definition(erp, '"public.lines" = { key = ["order_no", "line_no"] }\n'))
    ok(erp)
    erp.source("update lines set item = 'B' where order_no = 1 and line_no = 2")
    erp.source("delete from lines where order_no = 2 and line_no = 1")
    # each new row shares one key column with a row that is there or was there
    erp.source("insert into lines values (2, 2, 'd'), (3, 1, 'a')")
    assert run(erp, "erp")[1]["tables"] == {
        "raw_erp.lines": {"status": "ok", "inserted": 2, "updated": 1, "deleted": 1}}
    assert rows(erp.target, "select * from raw_erp.lines") == rows(erp.source, "select * from lines")
    second = erp.target("select max(run) from _rowvioli.runs")[0][0]
    assert erp.target("select _op, order_no, line_no, item from raw_erp.lines__log where _run = %s "
                      "order by order_no, line_no", [second]) == [
        ("U", 1, 2, "B"), ("D", 2, 1, "c"), ("I", 2, 2, "d"), ("I", 3, 1, "a")]


def test_every_run_carries_the_hash_of_the_definition_applied_before_it(erp):
    ok(erp)
    first = erp.target("select definition from _rowvioli.meta")[0][0]
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"], max_age = "2h" }\n'))
    second = erp.target("select definition from _rowvioli.meta")[0][0]
    ok(erp, "erp")
    assert erp.target("select definition from _rowvioli.runs order by run") == [(first,), (second,)]
    assert first and second and first != second


def test_run_says_start_and_end_on_stderr_and_stdout_stays_one_answer(erp):
    r = erp.run("run")
    assert json.loads(r.stdout)["tables"]["raw_erp.customers"]["status"] == "ok"
    assert re.search(r"▶ raw_erp\.customers +started +run 1\b", r.stderr)
    assert re.search(r"✔ raw_erp\.customers +ok ", r.stderr) and "started with" not in r.stderr


def test_a_publish_notifies_rowvioli_published_with_its_counts_also_when_nothing_changed_and_a_failed_run_does_not(erp):
    listener = psycopg.connect(erp.target_url, autocommit=True)
    listener.execute("listen rowvioli_published")

    def heard():
        return [json.loads(n.payload) for n in listener.notifies(timeout=1, stop_after=1)]

    def last_run():
        return erp.target("select max(run) from _rowvioli.runs")[0][0]

    ok(erp)
    assert heard() == [{"schema": "raw_erp", "table": "customers", "run": last_run(),
                        "inserted": 3, "updated": 0, "deleted": 0}]
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert heard() == [{"schema": "raw_erp", "table": "customers", "run": last_run(),
                        "inserted": 0, "updated": 0, "deleted": 0}]
    erp.source("drop table customers")
    erp.target("update _rowvioli.tables set requested_at = now()")
    assert run(erp)[0] == 1
    assert heard() == []


def test_a_consumers_statement_triggers_on_mirror_and_change_log_fire_only_in_a_run_that_changes_a_row(erp):
    ok(erp)  # as without a key (test_keyless): a statement only with rows
    erp.target("create table calls (tbl text, op text)")
    erp.target("create function note() returns trigger language plpgsql as "
               "$$ begin insert into public.calls values (tg_table_name, tg_op); return null; end $$")
    for table in ("customers", "customers__log"):
        erp.target(f"create trigger note after insert or update or delete on raw_erp.{table} "
                   "for each statement execute function note()")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert erp.target("select * from calls") == []
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now()")
    ok(erp)
    assert erp.target("select * from calls order by 1") == [("customers", "UPDATE"), ("customers__log", "INSERT")]


def test_a_clock_set_back_between_claim_and_publish_gives_no_negative_usual_run_time(erp):
    ok(erp)  # a consumer's trigger sets the claim's moment an hour ahead, as a clock set back by an hour would
    erp.target("create function ahead() returns trigger language plpgsql as $$ begin update _rowvioli.tables "
               "set attempted_at = now() + interval '1 hour'; return null; end $$")
    erp.target("create trigger ahead after update on raw_erp.customers for each statement execute function ahead()")
    erp.source("update customers set city = 'Köln' where customer_no = 1")
    erp.target("update _rowvioli.tables set requested_at = now(), usual_run = interval '1 second'")
    ok(erp)
    assert erp.target("select usual_run from _rowvioli.tables") == [(timedelta(seconds=0.5),)]


def test_a_run_tries_each_table_once_also_one_that_is_always_due(erp):  # decision 20
    # the three seconds a worker needs exceed its max_age: due again the moment it publishes
    apply(erp, definition(erp, '"public.customers" = { key = ["customer_no"] }\n"public.notes" = {}\n')
          .replace('max_age = "1h"', 'max_age = "1s"'))
    ok(erp)
    assert erp.target('select count(*) from _rowvioli.runs group by "table"') == [(1,), (1,)]
    assert erp.target("select count(*) from _rowvioli.status where due_at <= now()") == [(2,)]
    ok(erp)  # the next run tries them again
    assert erp.target('select count(*) from _rowvioli.runs group by "table"') == [(2,), (2,)]


def test_a_run_beside_a_work_does_not_wait_for_a_table_the_work_took_after_the_run_began(erp):
    erp.source("create function slowly(i int) returns int language sql as 'select pg_sleep(4); select i';"
               "create view slow as select slowly(1) as id")
    apply(erp, definition(erp, '"public.slow" = { key = ["id"] }\n"public.customers" = { key = ["customer_no"] }\n')
          .replace('"1h"', '"1s"'))  # always due
    ok(erp)
    erp.target("update _rowvioli.tables set read_at = read_at - interval '1 hour' where source_table = 'public.slow'")
    loading = "select status = 'loading' from _rowvioli.status where source_table = %s"
    with psycopg.connect(erp.source_url) as holder:
        holder.execute("lock table customers in access exclusive mode")
        run = erp.start("run", "--slots", "1")  # takes the more overdue slow, for four seconds
        until(lambda: erp.target(loading, ["public.slow"])[0][0])
        erp.start("work", "--slots", "1")  # takes customers after the run began, and waits for the lock
        until(lambda: erp.target(loading, ["public.customers"])[0][0])
        assert run.wait(timeout=15) == 0
