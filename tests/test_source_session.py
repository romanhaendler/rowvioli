"""The Postgres source's session does not depend on the settings its server, database or role carry."""
import json

import psycopg
import pytest

from test_run import apply, definition


@pytest.fixture
def erp(rv):
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    return rv


def run(rv):
    r = rv.run("run", "erp", "public.t")  # named, so that it is due again
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)["tables"]


def alter_source(rv, setting):
    # on the test's own database: a role's setting would reach the tests that run beside this one
    rv.source(f'alter database "{rv.source_url.rsplit("/", 1)[1]}" set {setting}')


def test_quote_all_identifiers_on_the_source_leaves_the_column_types_right(erp):
    erp.source("create table t (id int primary key, d date, ts timestamptz, n numeric(5,2))")
    erp.source("insert into t values (1, '2020-01-02', '2020-01-02 03:04:05+00', 1.50)")
    alter_source(erp, "quote_all_identifiers = on")
    apply(erp, definition(erp, '"public.t" = { key = ["id"] }\n'))
    run(erp)
    assert erp.target("select attname, format_type(atttypid, atttypmod) from pg_attribute "
                      "where attrelid = 'raw_erp.t'::regclass and attnum > 0 order by attnum") == [
        ("id", "integer"), ("d", "date"), ("ts", "timestamp with time zone"), ("n", "numeric(5,2)")]


def test_a_changed_datestyle_of_the_source_does_not_rewrite_range_columns(erp):
    erp.source("create table t (id int primary key, r tstzrange, dr daterange)")
    erp.source("insert into t values (1, tstzrange('2024-07-01 12:00+00', '2030-08-01 00:00+00'), "
               "daterange('2024-07-01', '2030-08-01'))")
    apply(erp, definition(erp, '"public.t" = { key = ["id"] }\n'))
    run(erp)
    alter_source(erp, "datestyle = 'German'")
    alter_source(erp, "extra_float_digits = -3")
    assert run(erp)["raw_erp.t"]["updated"] == 0


def test_list_sees_a_schema_with_a_backslash_pattern_name_when_strings_are_not_conforming(erp):
    erp.source("create schema pgx; create table pgx.t (id int primary key)")
    try:
        alter_source(erp, "standard_conforming_strings = off")
    except psycopg.errors.FeatureNotSupported:
        pytest.skip("Postgres 19 knows only on")
    apply(erp, definition(erp))
    assert '"pgx.t"' in erp.run("list", "erp").stdout
