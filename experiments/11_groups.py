# Question (ticket 19): what shape does a group take, in two places?
#
# A. One moment of the source: an optional `moment(connection)` in the connector contract, a context manager that
#    yields the connection to give read() in its place, so that every read with it sees the source at one moment. Tried
#    with the postgres connector's own read() in two ways: one transaction for all reads, and one exported snapshot that
#    each read imports in a transaction of its own. A writer changes orders and their lines in one transaction each,
#    as fast as it can; a group's read reads orders, waits 0.2 s, reads the lines, and checks that they fit.
# B. The claim of a group under the counting lock: claimable.sql with one row per group (a table without a group is a
#    group of one), tried with 8 concurrent claimers on two sources, `parallel` 3 and 2, `max_running` 4. Two rules for
#    a group that does not fit yet: "reserve" (the running sum of sizes in rank order, so nothing ranked after it
#    passes it) and "skip" (any group that fits now), and today's claim without groups for comparison. A probe under
#    the counting lock counts the held table locks.
#
#   docker run -d --name rowvioli-exp11 -e POSTGRES_PASSWORD=x -p 54411:5432 postgres:16-alpine
#   uv run python experiments/11_groups.py [host]      # host of the container, 127.0.0.1 by default
import contextlib, random, statistics, sys, threading, time
from importlib.resources import files
import psycopg
from rowvioli.connectors import postgres
from rowvioli.target import CLAIMABLE

HOST = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
SERVER = f"postgresql://postgres:x@{HOST}:54411"
TARGET, SOURCE = f"{SERVER}/exp_t", f"{SERVER}/exp_s"


def q(url, sql, params=None):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(sql, params)
        return cur.fetchall() if cur.description else None


def named(sql):
    """claimable.sql's $1 and $2 as psycopg's placeholders."""
    return sql.replace("$1::text", "%(source)s::text").replace("$2::text", "%(table)s::text")


def ms(seconds):
    return f"{1000 * seconds:.1f} ms"


# ---------------------------------------------------------------------------------------------------- A. the moment
connect = postgres.adbc.connect  # the driver's, before a moment replaces it during a read


@contextlib.contextmanager
def one_transaction(connection):
    """moment(): one transaction of repeatable read for every read; a read takes its cursor and must not close it."""
    conn = connect(connection["url"])
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cur.execute("SELECT 1")  # the snapshot is taken here, at the moment's start
    try:
        yield connection | {"transaction": conn}
    finally:
        conn.close()


@contextlib.contextmanager
def one_snapshot(connection):
    """moment(): a transaction that exports its snapshot and stays open, idle, until the group's reads are done; each
    read imports it in a transaction of its own, on a connection of its own as today."""
    with connect(connection["url"]) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_export_snapshot()")
        yield connection | {"snapshot": cur.fetchone()[0]}


class Kept:
    """The moment's connection as read() sees it: its close() leaves it to the moment."""
    def __init__(self, conn):
        self.conn = conn

    def cursor(self):
        return self.conn.cursor()

    def close(self):
        pass


def read(connection, table):
    """postgres.read() as it is, with what the connector would add: a connection that carries the moment's transaction
    or snapshot reads in it. The prototype swaps the driver's connect for the call; read() connects before it returns."""
    def moment_connect(url):
        if "transaction" in connection:
            return Kept(connection["transaction"])
        conn = connect(url)
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur.execute(f"SET TRANSACTION SNAPSHOT '{connection['snapshot']}'")
        return conn
    postgres.adbc.connect = moment_connect if {"transaction", "snapshot"} & connection.keys() else connect
    try:
        return postgres.read(connection, table, {}).read_all()
    finally:
        postgres.adbc.connect = connect


def source_locks():
    """The relation locks on orders and order_lines and the oldest xmin a session holds, as the source sees them."""
    return q(SOURCE, """SELECT (SELECT string_agg(l.relation::regclass || ' ' || l.mode, ', ' ORDER BY 1)
                                  FROM pg_locks l JOIN pg_stat_activity a USING (pid)
                                 WHERE l.relation IN ('orders'::regclass, 'order_lines'::regclass)
                                   AND a.application_name = '' AND l.mode = 'AccessShareLock'),
                               (SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction'
                                   AND application_name = '')""")[0]


def experiment_a():
    q(SERVER + "/postgres", "DROP DATABASE IF EXISTS exp_s")
    q(SERVER + "/postgres", "CREATE DATABASE exp_s")
    q(SOURCE, """CREATE TABLE orders (order_no int PRIMARY KEY, placed timestamptz NOT NULL DEFAULT now());
                 CREATE TABLE order_lines (order_no int, line int, amount numeric(10,2), PRIMARY KEY (order_no, line));
                 INSERT INTO orders (order_no) SELECT g FROM generate_series(1, 10000) g;
                 INSERT INTO order_lines SELECT g, l, l * 1.5 FROM generate_series(1, 10000) g, generate_series(1, 3) l""")
    stop, written = threading.Event(), [0]

    def writer():  # an order and its three lines come and go in one transaction
        with psycopg.connect(SOURCE, application_name="writer") as c:
            n = 10000
            while not stop.is_set():
                n += 1
                with c.transaction():
                    c.execute("INSERT INTO orders (order_no) VALUES (%s)", [n])
                    c.execute("INSERT INTO order_lines SELECT %s, l, l FROM generate_series(1, 3) l", [n])
                    c.execute("DELETE FROM order_lines WHERE order_no = %s", [n - 10000])
                    c.execute("DELETE FROM orders WHERE order_no = %s", [n - 10000])
                written[0] += 1
    threading.Thread(target=writer, daemon=True).start()
    time.sleep(0.5)
    connection = {"url": SOURCE}
    print("A. One moment of the source: 10 group reads of orders (10,000 rows) and order_lines (30,000), 0.2 s apart")
    for name, moment in (("without moment", contextlib.nullcontext), ("one transaction", one_transaction),
                         ("one snapshot", one_snapshot)):
        unfit, took, locks = 0, [], None
        for _ in range(10):
            start = time.monotonic()
            with moment(connection) as c:
                orders = read(c, "public.orders")
                pause = time.monotonic()
                time.sleep(0.2)  # the time a group's run stages a table; the writer commits meanwhile
                locks = source_locks()
                resumed = time.monotonic()
                lines = read(c, "public.order_lines")
            took.append(time.monotonic() - start - (resumed - pause))
            o, l = set(orders["order_no"].to_pylist()), set(lines["order_no"].to_pylist())
            unfit += o != l or len(lines) != 3 * len(orders)
        print(f"  {name:<16} reads that do not fit: {unfit} of 10; time of the two reads, median {ms(statistics.median(took))}"
              f"; between the reads the source held: {locks[0] or 'no lock on either table'},"
              f" {locks[1]} session idle in transaction")
    stop.set()
    print(f"  the writer committed {written[0]} transactions meanwhile")


# ---------------------------------------------------------------------------------------------------- B. the claim
UNITS = """
WITH held AS (
    SELECT l.classid::int AS source_id FROM pg_locks l
     WHERE l.locktype = 'advisory' AND l.objsubid = 2 AND l.granted AND l.classid <> 0
       AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())),
-- one row per group, a table without a group a group of one: claimable when one of its tables is due and none is
-- loading; never tried first when one of its due tables was never tried, else by its most overdue table
unit AS (
    SELECT st.source_id, array_agg(st.id ORDER BY st.id) AS ids, count(*) AS size,
           min(src.parallel) - (SELECT count(*) FROM held h WHERE h.source_id = st.source_id) AS free,
           CASE WHEN bool_and(st.attempted_at IS NOT NULL)
                THEN max(extract(epoch FROM now() - st.due_at) / extract(epoch FROM st.max_age))
                     FILTER (WHERE st.due_at <= now()) END AS overdue
      FROM _rowvioli.status st JOIN _rowvioli.tables t ON t.id = st.id JOIN _rowvioli.sources src ON src.id = st.source_id
     GROUP BY st.source_id, t."group", CASE WHEN t."group" IS NULL THEN st.id END
    HAVING bool_or(st.due_at <= now()) AND bool_and(st.status <> 'loading')
       -- max_running is set by hand, not by apply: a group that can never fit must not hold back the others
       AND count(*) <= (SELECT max_running FROM _rowvioli.meta)
       AND ($1::text = '' OR min(st.source) = $1::text) AND ($2::text = '' OR bool_or(st.source_table = $2::text)))"""
# today's row_number() and LIMIT, as running sums of the sizes: a group that does not fit holds back what ranks after it
RESERVE = UNITS + """,
fits AS (
    SELECT * FROM (SELECT *, sum(size) OVER (PARTITION BY source_id ORDER BY overdue DESC NULLS FIRST, ids[1]
                                             ROWS UNBOUNDED PRECEDING) AS upto FROM unit) u
     WHERE upto <= free)
SELECT ids, source_id, overdue FROM (
    SELECT *, sum(size) OVER (ORDER BY overdue DESC NULLS FIRST, ids[1] ROWS UNBOUNDED PRECEDING) AS upto_all FROM fits) f
 WHERE upto_all <= (SELECT max_running FROM _rowvioli.meta) - (SELECT count(*) FROM held)
 ORDER BY overdue DESC NULLS FIRST, ids[1]"""
# any group that fits now, whatever ranks before it
SKIP = UNITS + """
SELECT ids, source_id, overdue FROM unit
 WHERE size <= free AND size <= (SELECT max_running FROM _rowvioli.meta) - (SELECT count(*) FROM held)
 ORDER BY overdue DESC NULLS FIRST, ids[1]"""


def claim(c, claimable, worker, source="", table=""):
    """load.claim() for a group: under the counting lock, the most overdue claimable group, every one of its table
    locks, its attempt counted on every table, the runs of a dead claim closed, one run per table."""
    with c.transaction():
        c.execute("SELECT pg_advisory_xact_lock(0, 0)")
        picked = c.execute(f"SELECT ids, source_id FROM ({named(claimable)}) c ORDER BY overdue DESC NULLS FIRST, ids[1]"
                           " LIMIT 1", {"source": source, "table": table}).fetchall()
        if not picked:
            return None
        ids, source_id = picked[0]
        c.execute("SELECT pg_advisory_lock(%s, id) FROM unnest(%s::int[]) id", [source_id, ids])
        c.execute("UPDATE _rowvioli.tables SET attempted_at = now(), attempts = attempts + 1, reason = NULL"
                  " WHERE id = ANY(%s)", [ids])
        c.execute("""UPDATE _rowvioli.runs SET status = 'failed', finished_at = clock_timestamp(), reason = 'worker lost'
                      WHERE run IN (SELECT max(run) FROM _rowvioli.runs WHERE "table" = ANY(%s) GROUP BY "table")
                        AND status = 'running'""", [ids])
        return ids, [r for (r,) in c.execute(
            """INSERT INTO _rowvioli.runs ("table", worker) SELECT unnest(%s::int[]), %s RETURNING run""",
            [ids, worker]).fetchall()]


def publish(c, ids, runs):
    """The group's one publishing transaction, then its locks (record, then release)."""
    with c.transaction():
        c.execute("UPDATE _rowvioli.tables SET loaded_at = now(), attempts = 0 WHERE id = ANY(%s)", [ids])
        c.execute("UPDATE _rowvioli.runs SET status = 'ok', finished_at = clock_timestamp() WHERE run = ANY(%s)", [runs])
    c.execute("SELECT pg_advisory_unlock_all()")


def target():
    q(SERVER + "/postgres", "DROP DATABASE IF EXISTS exp_t")
    q(SERVER + "/postgres", "CREATE DATABASE exp_t")
    sql = files("rowvioli").joinpath
    q(TARGET, sql("sql/schema.sql").read_text() + sql("sql/migrate_3_4.sql").read_text())
    q(TARGET, """ALTER TABLE _rowvioli.tables ADD "group" text;
                 UPDATE _rowvioli.meta SET max_running = 4;
                 INSERT INTO _rowvioli.sources (id, name, type, parallel) VALUES (1, 'erp', 'postgres', 3), (2, 'crm', 'rest', 2);
                 INSERT INTO _rowvioli.tables (source, source_table, target_schema, target_table, max_age, "group")
                 SELECT s, t, 'raw_' || s, replace(t, 'public.', ''), '1 second', g FROM (VALUES
                     ('erp', 'public.orders', 'sales'), ('erp', 'public.order_lines', 'sales'), ('erp', 'public.payments', 'sales'),
                     ('erp', 'public.e1', NULL), ('erp', 'public.e2', NULL), ('erp', 'public.e3', NULL),
                     ('erp', 'public.e4', NULL), ('erp', 'public.e5', NULL), ('erp', 'public.e6', NULL),
                     ('crm', 'contacts', 'people'), ('crm', 'addresses', 'people'),
                     ('crm', 'c1', NULL), ('crm', 'c2', NULL), ('crm', 'c3', NULL)) v(s, t, g)""")
    return {g: [i for (i,) in q(TARGET, 'SELECT id FROM _rowvioli.tables WHERE "group" = %s ORDER BY id', [g])]
            for g in ("sales", "people")}


def experiment_b():
    groups = target()
    print("\nB. The claim of a group")
    with psycopg.connect(TARGET, autocommit=True) as a, psycopg.connect(TARGET, autocommit=True) as b:
        # a request for one table of a group claims the group: everything loaded, then orders requested
        a.execute("UPDATE _rowvioli.tables SET loaded_at = now(), attempts = 0, attempted_at = now(), max_age = '1 hour'")
        a.execute("UPDATE _rowvioli.tables SET requested_at = now() WHERE source_table = 'public.orders'")
        got = claim(a, RESERVE, "request", "erp", "public.orders")
        print(f"  run erp public.orders claims the tables {got[0]}, the group sales is {groups['sales']}: "
              + ("ok" if got[0] == groups["sales"] else "FAIL"))
        # a claim that dies (its connection goes): the next claim of the group closes every run of it as worker lost
        a.close()
        time.sleep(0.2)
        b.execute("UPDATE _rowvioli.tables SET requested_at = now() WHERE id = ANY(%s)", [groups["sales"]])
        again = claim(b, RESERVE, "next")
        lost = b.execute("SELECT count(*) FROM _rowvioli.runs WHERE run = ANY(%s) AND reason = 'worker lost'",
                         [got[1]]).fetchone()[0]
        print(f"  the group's claim died; the next claim took {again[0]} and closed {lost} of its {len(got[1])} runs "
              "as worker lost: " + ("ok" if again[0] == groups["sales"] and lost == 3 else "FAIL"))
        b.execute("SELECT pg_advisory_unlock_all()")
        # a group larger than max_running is left out and holds back nothing
        b.execute("UPDATE _rowvioli.meta SET max_running = 2")
        b.execute("UPDATE _rowvioli.tables SET requested_at = now()")
        other = claim(b, RESERVE, "small", "erp")
        print(f"  with max_running 2 the group sales (3 tables) is left out, run erp claims {other[0]}: "
              + ("ok" if other and other[0][0] not in groups["sales"] else "FAIL"))
        b.execute("SELECT pg_advisory_unlock_all()")
        b.execute("UPDATE _rowvioli.meta SET max_running = 4")

    whole = {tuple(ids): name for name, ids in groups.items()}
    today = f"SELECT ARRAY[id] AS ids, source_id, overdue FROM ({CLAIMABLE}) c"  # every table on its own, for comparison
    for name, claimable in (("reserve", RESERVE), ("skip", SKIP), ("today", today)):
        q(TARGET, """UPDATE _rowvioli.tables SET max_age = '0.1 second', loaded_at = NULL, attempted_at = NULL,
                            attempts = 0, requested_at = NULL;
                     DELETE FROM _rowvioli.runs""")
        stop, claims, waits = threading.Event(), [], []

        def claimer(w):
            with psycopg.connect(TARGET, autocommit=True) as c:
                while not stop.is_set():
                    start = time.monotonic()
                    got = claim(c, claimable, f"w{w}")
                    waits.append(time.monotonic() - start)
                    if not got:
                        time.sleep(0.05)
                        continue
                    claims.append(whole.get(tuple(got[0]), "single"))
                    time.sleep(sum(random.uniform(0.05, 0.15) for _ in got[0]))  # its tables, one after the other
                    publish(c, *got)
        probes = []

        def probe():  # under the counting lock, so that no claim is half-way
            with psycopg.connect(TARGET, autocommit=True) as c:
                while not stop.is_set():
                    with c.transaction():
                        c.execute("SELECT pg_advisory_xact_lock(0, 0)")
                        probes.append(c.execute("""SELECT classid::int, objid::int FROM pg_locks WHERE locktype = 'advisory'
                            AND objsubid = 2 AND granted AND classid <> 0 AND database = (SELECT oid FROM pg_database
                            WHERE datname = current_database())""").fetchall())
                    time.sleep(0.02)
        threads = [threading.Thread(target=claimer, args=(w,)) for w in range(8)] + [threading.Thread(target=probe)]
        for t in threads:
            t.start()
        time.sleep(20)
        stop.set()
        for t in threads:
            t.join()
        erp = max(sum(s == 1 for s, _ in p) for p in probes)
        crm = max(sum(s == 2 for s, _ in p) for p in probes)
        total = max(len(p) for p in probes)
        partial = sum(any(0 < len(set(ids) & {o for _, o in p}) < len(ids) for ids in groups.values()) for p in probes)
        mean = statistics.mean(len(p) for p in probes)
        held = dict(q(TARGET, """SELECT coalesce(t."group", 'single'),
                                        avg(extract(epoch FROM r.finished_at - r.started_at))::float8
                                   FROM _rowvioli.runs r JOIN _rowvioli.tables t ON t.id = r."table"
                                  WHERE r.status = 'ok' GROUP BY 1"""))
        print(f"  {name}: 20 s, 8 claimers; {len(probes)} probes saw at most erp {erp} (parallel 3), crm {crm} "
              f"(parallel 2), {total} in all (max_running 4), {mean:.2f} held on average; a group partly held: "
              f"{partial} times")
        print(f"    claims: sales {claims.count('sales')}, people {claims.count('people')}, single tables "
              f"{claims.count('single')}; a claim took median {ms(statistics.median(waits))}, max {ms(max(waits))}; "
              f"a table lock was held per run on average {', '.join(f'{k} {ms(v)}' for k, v in sorted(held.items()))}")

    # the claimable query at a thousand tables, today's and the group's
    q(TARGET, """INSERT INTO _rowvioli.sources (id, name, type, parallel) VALUES (3, 'big', 'postgres', 10);
                 INSERT INTO _rowvioli.tables (source, source_table, target_schema, target_table, max_age, "group")
                 SELECT 'big', 't' || g, 'raw_big', 't' || g, '1 second', CASE WHEN g % 2 = 0 THEN 'g' || g / 6 END
                   FROM generate_series(1, 1000) g""")
    with psycopg.connect(TARGET, autocommit=True) as c:
        for name, sql in (("today's claimable.sql", CLAIMABLE), ("reserve", RESERVE)):
            took = []
            for _ in range(20):
                start = time.monotonic()
                c.execute(named(sql), {"source": "", "table": ""}).fetchall()
                took.append(time.monotonic() - start)
            print(f"  {name} at 1,014 tables (big: 500 single, 500 in groups of 3): median {ms(statistics.median(took))}")


if __name__ == "__main__":
    experiment_a()
    experiment_b()
