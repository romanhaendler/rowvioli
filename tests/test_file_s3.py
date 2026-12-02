"""The `file` connector with `path = "s3://..."` against an S3-compatible store in a container (spec test 15). The
store's image is not pulled by the tests: without it they are skipped. DuckDB fetches its `httpfs` extension at the
first read, so the first session needs internet access."""
import json
import subprocess
import urllib.request
import uuid

import duckdb
import pytest

from conftest import HOST, until
from test_file import files, load  # noqa: F401 (files is a fixture)

STORE = "pgsty/minio:RELEASE.2026-08-04T00-00-00Z"
KEY, SECRET = "harness-key", "harness-secret-9"


def ready(endpoint):
    try:
        return urllib.request.urlopen(endpoint + "/minio/health/live", timeout=1).status == 200
    except OSError:
        return False


@pytest.fixture(scope="session")
def store(request):
    """A store with one bucket per test; returns the endpoint and a function that writes an object."""
    if subprocess.run(["docker", "image", "inspect", STORE], capture_output=True).returncode:
        pytest.skip(f"docker pull {STORE} to run it")
    name = f"rowvioli-test-store-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--name", name, "--label", "rowvioli-test", "-e", f"MINIO_ROOT_USER={KEY}",
                    "-e", f"MINIO_ROOT_PASSWORD={SECRET}", "-p", "127.0.0.1::9000", STORE, "server", "/data"],
                   check=True, capture_output=True)
    request.addfinalizer(lambda: subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True))
    port = subprocess.run(["docker", "port", name, "9000/tcp"], check=True, capture_output=True,
                          text=True).stdout.split()[0].rsplit(":", 1)[1]
    endpoint = f"http://{HOST}:{port}"
    until(lambda: ready(endpoint), 30)
    db = duckdb.connect()
    db.execute("CREATE SECRET (TYPE s3, KEY_ID ?, SECRET ?, ENDPOINT ?, URL_STYLE 'path')", [KEY, SECRET, endpoint])

    def put(bucket, key, query):
        """An object holding the query's rows, as DuckDB writes it: a file put into the data directory is no object."""
        form = "parquet" if key.endswith(".parquet") else "csv, HEADER " + ("false" if "WHERE false" in query else "true")
        db.execute(f"COPY ({query}) TO 's3://{bucket}/{key}' (FORMAT {form})")
    return type("Store", (), {"endpoint": endpoint, "put": staticmethod(put), "name": name})


@pytest.fixture
def bucket(store, files):
    name = "b" + uuid.uuid4().hex[:10]
    subprocess.run(["docker", "exec", store.name, "mkdir", "-p", f"/data/{name}"], check=True, capture_output=True)
    files.store, files.bucket = store, name
    return name


def source(rv, tables, connection=None, prefix="daily"):
    values = {"path": f"s3://{rv.bucket}/{prefix}", "key_id": "$S3_KEY_ID", "secret": "$S3_SECRET",
              "endpoint": rv.store.endpoint, **(connection or {})}
    rv.definition({"files.toml": "[files]\ntype = \"file\"\nmax_age = \"1h\"\n[files.connection]\n"
                   + "".join(f'{k} = "{v}"\n' for k, v in values.items()) + f"[files.tables]\n{tables}"})
    return {"S3_KEY_ID": KEY, "S3_SECRET": SECRET}


def go(rv, tables, connection=None):
    env = source(rv, tables, connection)
    assert rv.run("apply", "sources", env=env).returncode == 0
    r = rv.run("run", "files", env=env)
    return r.returncode, json.loads(r.stdout)["tables"]


def test_a_csv_and_a_parquet_object_and_a_pattern_are_mirrored(files, bucket):
    put = files.store.put
    put(bucket, "daily/c.csv", "SELECT * FROM (VALUES (1, 'Anna'), (2, 'Ben')) t(id, name)")
    put(bucket, "daily/orders_1.csv", "SELECT * FROM (VALUES (1), (2)) t(n)")
    put(bucket, "daily/orders_2.csv", "SELECT 3 AS n")
    put(bucket, "daily/p.parquet", "SELECT 3 AS id, 'c' AS name")
    put(bucket, "daily2/leak.csv", "SELECT 9 AS n")
    code, answer = go(files, '"c.csv" = { key = ["id"] }\n"p.parquet" = {}\n'
                             '"orders_*.csv" = { sep = ",", target_table = "orders" }\n"orders_?.csv" = { sep = ",", target_table = "o2" }\n')
    assert code == 0, answer
    assert files.target("select * from raw_files.c order by 1") == [("1", "Anna"), ("2", "Ben")]
    assert files.target("select * from raw_files.p") == [(3, "c")]
    assert files.target("select n from raw_files.orders order by 1") == [("1",), ("2",), ("3",)]
    assert files.target("select count(*) from raw_files.o2") == [(3,)]


def test_list_shows_the_readable_objects_of_the_prefix(files, bucket):
    put = files.store.put
    put(bucket, "daily/a.csv", "SELECT 1 AS n")
    put(bucket, "daily/note.txt", "SELECT 1 AS x")
    put(bucket, "daily/sub/deep.csv", "SELECT 1 AS n")
    env = source(files, "")
    r = files.run("list", "files", env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == '"a.csv" = {}\n'


@pytest.mark.parametrize("name, reason", [
    ("../daily2/leak.csv", "a table must be a file inside"), ("/a.csv", "a table must be a file inside"),
    ("./a.csv", "a table must be a file inside"), ("missing.csv", "no such file in"),
    ("empty.csv", "the file is empty"), ("note.txt", "the file connector reads"),
    ("nothing_*.csv", "no file in"), ("*", "the file is empty"), ("a.csv", "ok")])
def test_the_reasons_are_those_of_a_directory(files, bucket, name, reason):
    put = files.store.put
    put(bucket, "daily/a.csv", "SELECT 1 AS n, 2 AS m")
    put(bucket, "daily/empty.csv", "SELECT 1 WHERE false")
    put(bucket, "daily/note.txt", "SELECT 1 AS x")
    put(bucket, "daily2/leak.csv", "SELECT 9 AS n")
    code, answer = go(files, f'"{name}" = {{ target_table = "x" }}\n')
    if reason == "ok":
        return assert_ok(code, answer)
    assert code == 1 and reason in answer["raw_files.x"]["reason"], answer


def assert_ok(code, answer):
    assert code == 0, answer


def test_files_of_two_kinds_fail(files, bucket):
    files.store.put(bucket, "daily/a.csv", "SELECT 1 AS n")
    files.store.put(bucket, "daily/a.parquet", "SELECT 1 AS n")
    code, answer = go(files, '"a.*" = { target_table = "x" }\n')
    assert code == 1 and "a table reads files of one kind" in answer["raw_files.x"]["reason"]


@pytest.mark.parametrize("connection", [{"secret": "wrong-secret-77"}, {"key_id": "wrong-key-id-77"},
                                        {"endpoint": "http://127.0.0.1:1"}, {"path": "s3://nobucket/daily"}])
def test_a_refused_or_unreachable_store_is_one_line_with_no_secret(files, bucket, connection):
    files.store.put(bucket, "daily/a.csv", "SELECT 1 AS n")
    code, answer = go(files, '"a.csv" = { target_table = "x" }\n', {k: v for k, v in connection.items()})
    reason = answer["raw_files.x"]["reason"]
    assert code == 1 and "\n" not in reason and not {"wrong-secret-77", "wrong-key-id-77", SECRET, KEY} & set(
        reason.replace("'", " ").split()), reason
    assert "s3://" in reason or "127.0.0.1:1" in reason
