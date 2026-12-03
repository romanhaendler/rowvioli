# Question: what does a run process do when it gets SIGINT or SIGTERM, or loses its worker, at each place where it
# waits: reading a postgres source through ADBC, an ODBC source through arrow-odbc, an API through httpx, a file through
# DuckDB, a statement in the target (the diff), inside COMMIT before and after the commit point?
#
# The script plays the worker: it starts `python -m rowvioli.load` as the worker does (own process group, a pipe on
# stdin and stdout), holds it at the step, signals it, and watches for 15 s: when the process ends, when the source's
# query leaves pg_stat_activity, when the table lock goes, what the run said and what its row says.
#
#   docker run -d --name rowvioli-exp10 -e POSTGRES_PASSWORD=x -p 54410:5432 postgres:16-alpine
#   uv run python experiments/10_interrupt.py [host]      # host of the container, 127.0.0.1 by default
import json, os, shutil, signal, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import psycopg

HOST = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
SERVER = f"postgresql://postgres:x@{HOST}:54410"
TARGET, SOURCE = f"{SERVER}/exp_t", f"{SERVER}/exp_s"
ROWVIOLI = shutil.which("rowvioli", path=os.path.dirname(sys.executable))
DIR = tempfile.mkdtemp(prefix="rowvioli-exp10-")
ENV = {**os.environ, "ROWVIOLI_TARGET_URL": TARGET, "ROWVIOLI_KEY_FILE": f"{DIR}/worker.key"}
WATCH = 15  # seconds after the signal; what is still there then is killed
HAS_ODBC = shutil.which("odbcinst") and "[PostgreSQL Unicode]" in subprocess.run(
    ["odbcinst", "-q", "-d"], capture_output=True, text=True).stdout

# today's orphaned(), and one that asks the run to end first: SIGINT to itself, 5 s grace, then the exit of today
ASKS_ITSELF = """import os, signal, sys, time
import rowvioli.load as load
def orphaned():
    while os.read(0, 4096):
        pass
    os.kill(os.getpid(), signal.SIGINT)
    time.sleep(5)
    os._exit(1)
load.orphaned = orphaned
load.main(*sys.argv[1:])"""


def q(url, sql, params=None):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(sql, params)
        return cur.fetchall() if cur.description else None


def one(url, sql, params=None):
    return q(url, sql, params)[0][0]


def until(check, timeout=60):
    end = time.monotonic() + timeout
    while not (v := check()):
        if time.monotonic() > end:
            raise TimeoutError(check)
        time.sleep(0.05)
    return v


def rv(*args):
    r = subprocess.run([ROWVIOLI, *args], cwd=DIR, env=ENV, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r


def fresh(source_type, connection, tables):
    """New databases exp_t and exp_s, init, a key, one source applied."""
    for db in ("exp_t", "exp_s"):
        q(f"{SERVER}/postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        q(f"{SERVER}/postgres", f"CREATE DATABASE {db}")
    rv("init")
    if not os.path.exists(f"{DIR}/worker.key"):
        rv("key", "new")
    os.makedirs(f"{DIR}/sources", exist_ok=True)
    with open(f"{DIR}/sources/erp.toml", "w") as f:
        f.write(f'[erp]\ntype = "{source_type}"\nmax_age = "1h"\n[erp.connection]\n{connection}\n[erp.tables]\n{tables}\n')
    rv("apply", "sources")


PG = (f'url = "{SOURCE}"', '"public.slow" = { key = ["customer_no"] }')
SLOW_VIEW = """
create table customers (customer_no int primary key, name text);
insert into customers select i, 'c' || i from generate_series(1, 5) i;
create table delay (seconds float, after int);
insert into delay values (0, 0);
create function slowly(i int) returns int volatile language sql as 'select pg_sleep((select seconds from delay where i > after)); select i';
create view slow as select slowly(customer_no) as customer_no, name from customers"""


def source_query():
    return one(f"{SERVER}/postgres", "select count(*) from pg_stat_activity where datname = 'exp_s' and state = 'active'")


def table_lock():
    return one(f"{SERVER}/postgres", """select count(*) from pg_locks l join pg_database d on d.oid = l.database
                                         where locktype = 'advisory' and objsubid = 2 and classid <> 0 and datname = 'exp_t'""")


def staged():
    """Rows in the run's staging table: it is inside the ingest, its target's COPY open."""
    return one(TARGET, "select count(*) from pg_class where relpersistence = 't' and relkind = 'r'"
                       " and pg_relation_size(oid) > 0")


def target_waits(event=None, query=None):
    return one(f"{SERVER}/postgres", "select count(*) from pg_stat_activity where datname = 'exp_t' and state = 'active'"
               " and (%s::text is null or wait_event = %s) and (%s::text is null or query = %s)", [event, event, query, query])


CODE = None  # the run process's code: None for rowvioli.load as it is, else ASKS_ITSELF


def start():
    cmd = [sys.executable, "-c", CODE] if CODE else [sys.executable, "-m", "rowvioli.load"]
    p = subprocess.Popen(cmd + ["exp:1", "", ""], env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, process_group=0)
    p.claimed = json.loads(p.stdout.readline())
    return p


def watch(p, how):
    """Sends `how` (SIGINT, SIGTERM or "orphan") and watches; returns the observations as one line."""
    had_query = source_query()
    t0 = time.monotonic()
    if how == "orphan":
        p.stdin.close()
        p.stdout.close()  # the worker is gone: nobody reads what the run says
    else:
        p.send_signal(how)
    ended = query_gone = lock_gone = None
    while time.monotonic() - t0 < WATCH and None in (ended, query_gone if had_query else 0, lock_gone):
        now = round(time.monotonic() - t0, 1)
        if ended is None and p.poll() is not None:
            ended = now
        if had_query and query_gone is None and not source_query():
            query_gone = now
        if lock_gone is None and not table_lock():
            lock_gone = now
        time.sleep(0.05)
    if p.poll() is None:
        p.kill()
    said = "" if how == "orphan" else p.stdout.read().strip()
    code = p.wait()
    row = q(TARGET, "select status, reason from _rowvioli.runs where run = %s", [p.claimed["run"]])[0]
    seen = lambda t: f"{t:.1f} s" if t is not None else f">{WATCH} s"
    name = how if how == "orphan" else signal.Signals(how).name
    return (f"    {name:7} exit {seen(ended)} (code {code}); source query gone "
            f"{seen(query_gone) if had_query else '-'}; table lock gone {seen(lock_gone)}\n"
            f"            said: {said[:300] or '-'}\n            row:  {row[0]}, {(row[1] or '-')[:300]}")


# --- the cases: each makes the databases, starts a run, holds it at its step and returns it

def postgres_first_row():
    fresh("postgres", *PG)
    for s in SLOW_VIEW.strip().split(";\n"):
        q(SOURCE, s)
    q(SOURCE, "update delay set seconds = 60")
    p = start()
    until(source_query)
    return p


def postgres_streaming():
    """~25 MB delivered, so the driver hands over batches and the run is inside the target's COPY, then a sleep."""
    fresh("postgres", *PG)
    for s in SLOW_VIEW.strip().split(";\n"):
        q(SOURCE, s)
    q(SOURCE, "insert into customers select i, repeat('x', 10000) from generate_series(1000, 3500) i")
    q(SOURCE, "update delay set seconds = 60, after = 3400")
    p = start()
    until(staged)
    return p


def odbc_first_row():
    u = urlsplit(SOURCE)
    fresh("odbc", f'string = "Driver={{PostgreSQL Unicode}};Server={u.hostname};Port={u.port};Database=exp_s;UID=postgres;PWD=x"',
          '"public.slow" = { key = ["customer_no"] }')
    for s in SLOW_VIEW.strip().split(";\n"):
        q(SOURCE, s)
    q(SOURCE, "update delay set seconds = 60")
    p = start()
    until(source_query)
    return p


REQUESTS = []  # the pages asked for


class Api(BaseHTTPRequestHandler):
    slow_page = 1

    def do_GET(self):
        page = int(parse_qs(urlsplit(self.path).query)["page"][0])
        REQUESTS.append(page)
        if page == Api.slow_page:
            time.sleep(60)
        try:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps([{"id": 2 * page - 1}, {"id": 2 * page}] if page < 3 else []).encode())
        except OSError:
            pass

    def log_message(self, *_):
        pass


API = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=API.serve_forever, daemon=True).start()


def rest(page):
    def case():
        Api.slow_page = page
        REQUESTS.clear()
        fresh("rest", f'url = "http://127.0.0.1:{API.server_port}"',
              '"items" = { key = ["id"], path = "/items", page = "page", columns = { id = "int8" } }')
        p = start()
        until(lambda: page in REQUESTS)
        time.sleep(0.5)
        return p
    case.__name__ = f"rest_page_{page}_slow"
    return case


def file_big():
    os.makedirs(f"{DIR}/files", exist_ok=True)
    if not os.path.exists(f"{DIR}/files/big.csv"):
        import duckdb
        duckdb.sql(f"COPY (SELECT range AS id, 'name ' || range AS name FROM range(20000000)) TO '{DIR}/files/big.csv'")
    fresh("file", f'path = "{DIR}/files"', '"big.csv" = { key = ["id"] }')
    p = start()
    until(staged)
    return p


def plain_and_loaded(trigger=None):
    """A source table, loaded once; `trigger`, a body of plpgsql, runs at the COMMIT that publishes."""
    fresh("postgres", f'url = "{SOURCE}"', '"public.customers" = { key = ["customer_no"] }')
    q(SOURCE, "create table customers (customer_no int primary key, name text)")
    q(SOURCE, "insert into customers select i, 'c' || i from generate_series(1, 5) i")
    rv("run")
    q(SOURCE, "update customers set name = 'changed' where customer_no = 1")
    q(TARGET, "update _rowvioli.tables set requested_at = now()")
    if trigger:
        q(TARGET, f"create function exp_at_commit() returns trigger language plpgsql as $$ begin {trigger}; return null; end $$")
        q(TARGET, "create constraint trigger exp after update on _rowvioli.runs deferrable initially deferred"
                  " for each row when (new.status = 'ok') execute function exp_at_commit()")


HOLDER = []


def diff_waits():
    plain_and_loaded()
    h = psycopg.connect(TARGET)
    h.execute("lock table raw_erp.customers in access exclusive mode")
    HOLDER.append(h)
    p = start()
    until(lambda: target_waits(event="relation"))
    return p


def commit_before_its_point():
    plain_and_loaded("perform pg_sleep(60)")
    p = start()
    until(lambda: target_waits(query="COMMIT"))
    return p


def commit_after_its_point():
    """The commit record is written, COMMIT waits for a synchronous standby that never comes: only this transaction,
    since the trigger turns synchronous_commit on for it alone."""
    plain_and_loaded("perform set_config('synchronous_commit', 'on', true)")
    p = start()
    until(lambda: target_waits(event="SyncRep"))
    return p


CASES = [postgres_first_row, postgres_streaming] + ([odbc_first_row] if HAS_ODBC else []) + [
    rest(1), rest(2), file_big, diff_waits, commit_before_its_point, commit_after_its_point]

if __name__ == "__main__":
    q(f"{SERVER}/postgres", "alter system set synchronous_standby_names = 'nobody'")
    q(f"{SERVER}/postgres", "alter system set synchronous_commit = 'local'")
    q(f"{SERVER}/postgres", "select pg_reload_conf()")
    if not HAS_ODBC:
        print("no ODBC driver PostgreSQL Unicode: the odbc case is left out (tests/odbc's image has it)")
    try:
        for case in CASES:
            print(f"== {case.__name__}")
            for how in (signal.SIGINT, signal.SIGTERM):
                p = case()
                print(watch(p, how))
                while HOLDER:
                    HOLDER.pop().close()
        for case in (postgres_first_row, diff_waits):
            for name, CODE in (("today", None), ("asks itself", ASKS_ITSELF)):
                print(f"== {case.__name__}, the worker dies; orphaned() {name}")
                print(watch(case(), "orphan"))
                while HOLDER:
                    HOLDER.pop().close()
    finally:
        q(f"{SERVER}/postgres", "alter system reset synchronous_standby_names")
        q(f"{SERVER}/postgres", "alter system reset synchronous_commit")
        q(f"{SERVER}/postgres", "select pg_reload_conf()")
        for db in ("exp_t", "exp_s"):
            q(f"{SERVER}/postgres", f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        shutil.rmtree(DIR)
