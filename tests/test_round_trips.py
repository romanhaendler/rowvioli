"""How often a run waits for its target and its source: each wait costs the distance between them."""
import json
import socket
import threading
from urllib.parse import urlsplit

import pytest

from rowvioli import target
from rowvioli.reason import reason_line
from test_run import apply, definition


class Proxy:
    """Passes a server's connections on and counts the round trips: how often the client speaks after the server did."""
    def __init__(self, url):
        at = urlsplit(url)
        self.trips, self.to = 0, (at.hostname, at.port)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = url.replace(f"{at.hostname}:{at.port}", "127.0.0.1:%d" % self.server.getsockname()[1])
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:  # closed at the test's end
                return
            server, spoke = socket.create_connection(self.to), ["server"]
            for who, a, b in (("client", client, server), ("server", server, client)):
                threading.Thread(target=self.pipe, args=(who, a, b, spoke), daemon=True).start()

    def pipe(self, who, a, b, spoke):
        try:
            while data := a.recv(1 << 16):
                if (who, spoke[0]) == ("client", "server"):
                    self.trips += 1
                spoke[0] = who
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@pytest.fixture
def erp(rv):
    assert rv.run("init").returncode == 0
    assert rv.run("key", "new").returncode == 0
    return rv


def test_a_run_of_a_small_table_waits_for_target_and_source_a_few_dozen_times(erp):
    """0.10.1 waited 192 times for the target and 38 times for the source, worker and run process together: 100 rows
    took 2.7 s at 10 ms, 0.5 s beside the target. Now 111 and 23."""
    erp.source("create table t (id int primary key, a text, b timestamptz default now())")
    erp.source("insert into t select g, 'x' || g from generate_series(1, 100) g")
    source, target = Proxy(erp.source_url), Proxy(erp.target_url)
    erp.source_url = source.url
    apply(erp, definition(erp, '"public.t" = { key = ["id"] }\n'))
    assert erp.run("run").returncode == 0
    source.trips = target.trips = 0
    r = erp.run("run", "erp", "public.t", env={"ROWVIOLI_TARGET_URL": target.url})
    assert json.loads(r.stdout)["tables"]["raw_erp.t"] == {"status": "ok", "inserted": 0, "updated": 0, "deleted": 0}
    assert 0 < target.trips <= 120 and 0 < source.trips <= 26


def test_a_name_that_looks_like_a_parameter_a_string_or_a_comment_is_only_a_name(erp):
    erp.source("""create table t (id int primary key, "$1" text, "it's $2" text, "a--$1" text, "q""$3" text)""")
    erp.source("insert into t values (1, '$1', 'it''s', '--', '\\'), (2, null, '$2', E'a\\nb', '\"')")
    apply(erp, definition(erp, '"public.t" = { key = ["id"] }\n'))
    assert erp.run("run", "erp").returncode == 0
    erp.source("""update t set "$1" = 'new' where id = 2""")
    assert json.loads(erp.run("run", "erp").stdout)["tables"]["raw_erp.t"]["updated"] == 1
    assert erp.target("select * from raw_erp.t order by id") == erp.source("select * from t order by id")
    assert erp.target("select _op, id, \"$1\" from raw_erp.t__log order by _loaded_at, id") == [
        ("I", 1, "$1"), ("I", 2, None), ("U", 2, "new")]


def test_a_failed_statement_says_no_value_it_was_sent_with(erp, monkeypatch):
    """The driver quotes the whole statement in its message, and the values are part of it now."""
    monkeypatch.setenv("ROWVIOLI_TARGET_URL", erp.target_url)
    with target.connect(pooler=False) as conn, pytest.raises(Exception) as failed:
        target.sql(conn, "SELECT $1 FROM raw_erp.gone", ["it's a 'secret': ERROR:  and more"])
    assert "secret" not in str(failed.value) and failed.value.sqlstate == "42P01"
    assert reason_line([], failed.value, "publishing") == 'relation "raw_erp.gone" does not exist'
