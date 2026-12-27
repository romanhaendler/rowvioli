"""The two connectors the documents show, a cursor in the skill and a page number in docs/connectors.md, are run as written
against an API that misbehaves (decision 65): what the reader copies must stop where the source is wrong."""
import datetime
import json
import re
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse

import pytest

from rowvioli import contract

ROOT = Path(__file__).parent.parent


def shown(page, first):
    """The code block of `page` whose first line is the comment `first`."""
    [code] = [b for b in re.findall(r"```\w+\n(.*?)```", page.read_text(), re.S) if b.startswith(f"# {first}\n")]
    names = {}
    exec(compile(code, first, "exec"), names)
    return names["read"]


@pytest.fixture
def api():
    """An API whose answers a test sets: api.answers(path, query) -> (status, body, headers)."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            status, body, headers = server.answers(url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


ORDERS = [{"id": n, "customer": {"id": n + 10, "name": "Anna"}, "total": "12.50", "created_at": "2026-01-01T10:00:00+02:00"}
          for n in range(1, 6)]


def by_cursor(rows, size=2):
    def answers(path, query):
        at = int(query.get("cursor", 0))
        return 200, {"data": rows[at:at + size], "next_cursor": str(at + size) if at + size < len(rows) else None}, {}
    return answers


def orders(api):
    read = shown(contract.SKILL, "connector/src/rowvioli_shop/__init__.py")
    return [r for b in read({"url": api.url, "key": "k"}, "orders", {}) for r in b.to_pylist()]


def test_the_skills_connector_reads_every_page_whole(api):
    api.answers = by_cursor(ORDERS)
    rows = orders(api)
    assert [r["id"] for r in rows] == [1, 2, 3, 4, 5]
    assert rows[0] == {"id": 1, "customer_id": 11, "total": Decimal("12.50"), "cancelled_at": None, "created_at":
                       datetime.datetime(2026, 1, 1, 8, tzinfo=datetime.timezone.utc)}


def test_the_skills_connector_goes_on_after_an_empty_page_and_waits_when_asked_to(api):
    waited, whole = [], by_cursor(ORDERS)

    def answers(path, query):
        if query.get("cursor") == "2" and not waited:
            waited.append(1)
            return 429, {}, {"Retry-After": "0"}
        if query.get("cursor") == "4":
            return 200, {"data": [], "next_cursor": "04"}, {}
        return whole(path, query)
    api.answers = answers
    assert [r["id"] for r in orders(api)] == [1, 2, 3, 4, 5] and waited


@pytest.mark.parametrize("status, body, said", [
    (500, {"data": [], "next_cursor": None}, "/v2/orders answered 500"),
    (401, [], "/v2/orders answered 401"),
    (200, {"data": [{**ORDERS[0], "total": "n/a"}], "next_cursor": None}, "column total, row 1 of the batch: a str that"),
    (200, {"data": [ORDERS[0], {"id": 2, "customer": {"id": 1}, "sum": "1", "created_at": "2026-01-01"}],
           "next_cursor": None}, "column total: row 2 of the batch has no such field")])
def test_the_skills_connector_stops_where_the_source_is_wrong(api, status, body, said):
    first = by_cursor(ORDERS)
    api.answers = lambda path, query: (status, body, {}) if "cursor" in query else first(path, query)
    with pytest.raises(Exception, match=said):
        orders(api)


def readings(api):
    read = shown(ROOT / "docs/connectors.md", "rowvioli_weather.py")
    return [r for b in read({"url": api.url, "token": "t"}, "readings", {"path": "/v1/readings"}) for r in b.to_pylist()]


def test_the_connector_of_the_documents_reads_every_page_and_an_empty_table(api):
    pages = [[{"station": "a", "time": 1767225600, "temp": 1.5}], [{"station": "b", "time": 1767225600, "temp": None}]]
    api.answers = lambda path, query: (200, (pages + [[]])[int(query["page"]) - 1], {})
    assert [(r["station"], r["temp"], r["time"].isoformat()) for r in readings(api)] == [
        ("a", 1.5, "2026-01-01T00:00:00+00:00"), ("b", None, "2026-01-01T00:00:00+00:00")]
    api.answers = lambda path, query: (200, [], {})
    assert readings(api) == []


@pytest.mark.parametrize("status, body, said", [
    (500, {}, "readings: page 2 answered 500"), (401, [], "readings: page 2 answered 401"),
    (200, [{"station": "a", "time": 1767225600, "temperature": 1.5}], "column temp: row 1 of the batch has no such field")])
def test_the_connector_of_the_documents_stops_where_the_source_is_wrong(api, status, body, said):
    page = [{"station": "a", "time": 1767225600, "temp": 1.5}]
    api.answers = lambda path, query: (200, page, {}) if query["page"] == "1" else (status, body, {}) if \
        query["page"] == "2" else (200, [], {})
    with pytest.raises(Exception, match=said):
        readings(api)


def test_the_skill_is_in_the_form_agents_find_and_names_no_file_the_package_lacks():
    head = re.match(r"---\nname: ([a-z-]+)\ndescription: ([^\n]+)\n---\n", contract.SKILL.read_text())
    assert head and head[1] == contract.SKILL.parent.name and len(head[2]) <= 1024
