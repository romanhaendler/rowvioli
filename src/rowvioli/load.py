"""One run, in a process of its own (docs/loading.md "A run"): claim, stage, diff, publish, or fail.

Started by the worker loop as `python -m rowvioli.load <worker> <source> <table> <since>` (`since`: when a `run`
began, empty for `work`), with a pipe on stdin that ends with the worker. It tells the worker on stdout, one JSON
object per line: {"claimed": <target table>, "run", "max_seconds"} right after the claim, before reading,
{"long": <what>} before a step of a change that may outlast max_seconds and {"long": null} after it, and
{"table": <target table>, "status", ...counts or "reason"} at the end. It prints nothing if it claimed nothing.
"""
import contextlib
import importlib.metadata
import json
import os
import re
import signal
import sys
import threading
import time

from . import channel, reason, target
from .channel import long, say
from .plan import acting, check, fit, owned
from .publish import diff, publish
from .reason import lost, missing_value, pasted, plain, reason_line, target_secrets
from .stage import stage
from .target import CLAIMABLE, COLUMNS, UNBOUNDED, quote, sql


TABLE = """SELECT t.id, s.name AS source, s.type, s.connection, s.key_id, t.source_table, t.target_schema AS schema,
                  t.target_table AS "table", t.key, t.log, t.max_seconds, (s.options || t.options)::text AS options,
                  t.max_delete_share::float8 AS max_delete_share, t.loaded_at IS NOT NULL AS loaded,
                  t.changed_at, t.read_at, t.attempts,
                  -- decision 63: whether the table's oldest run is one to delete, and the role may
                  has_table_privilege('_rowvioli.runs', 'DELETE') AND (
                      SELECT coalesce(r.finished_at, r.started_at) < now() - m.runs_keep
                        FROM _rowvioli.runs r, _rowvioli.meta m WHERE r."table" = t.id ORDER BY r.run LIMIT 1) AS old_runs,
                  -- decision 61: asked for since the last whole read began, by a request or a load time, of which the
                  -- last is today's or yesterday's; or never read whole as the definition says now
                  t.whole_at IS NULL OR coalesce(t.requested_at > t.whole_at, false) OR EXISTS (
                      SELECT FROM unnest(t.at) a, generate_series(-1, 0) day,
                             LATERAL (SELECT ((now() AT TIME ZONE t.timezone)::date + day + a)
                                             AT TIME ZONE t.timezone AS instant) c
                       WHERE c.instant > t.whole_at AND c.instant <= now()) AS whole,
                  (SELECT CASE c.relkind WHEN 'v' THEN 'a view' WHEN 'm' THEN 'a materialized view'
                               WHEN 'p' THEN 'a partitioned table' WHEN 'f' THEN 'a foreign table'
                               WHEN 'S' THEN 'a sequence' WHEN 'c' THEN 'a composite type'
                               WHEN 'i' THEN 'an index' WHEN 'I' THEN 'an index' END
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace  -- no right on the schema needed
                    WHERE n.nspname = t.target_schema AND c.relname = t.target_table) AS kind,
                  -- a rule that fires instead of the run's INSERT, UPDATE or DELETE, also on a condition, or of
                  -- the INSERT into the change log (its DELETE, log_keep's, at worst keeps old rows)
                  (SELECT json_agg(json_build_array(c.relname, r.rulename) ORDER BY c.relname, r.rulename)::text
                     FROM pg_rewrite r JOIN pg_class c ON c.oid = r.ev_class
                          JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = t.target_schema AND r.is_instead AND r.ev_enabled IN ('O', 'A')
                      AND (c.relname = t.target_table AND r.ev_type IN ('2', '3', '4')
                           OR c.relname = t.target_table || '__log' AND r.ev_type = '3')) AS instead,
                  -- mirror and change log under row level security the worker's role is subject to: false for their
                  -- owner without FORCE, a superuser and a role with BYPASSRLS; whether the role acts as the owner
                  (SELECT json_agg(json_build_array(c.relname, pg_has_role(c.relowner, 'USAGE'))
                                   ORDER BY c.relname)::text
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = t.target_schema AND c.relname IN (t.target_table, t.target_table || '__log')
                      AND c.relkind = 'r' AND CASE WHEN c.relrowsecurity THEN row_security_active(c.oid) END) AS hidden
             FROM _rowvioli.tables t JOIN _rowvioli.sources s ON s.name = t.source WHERE t.id = $1"""


def claim(conn, worker, source, table, since=""):
    """In one transaction under the counting lock (docs/target.md "How Postgres counts"): takes the table lock of a
    claimable table in scope never tried, else of the most overdue, counts the attempt and opens the run's row with
    the hash of the definition. Returns the run's facts, as the definition says at this moment, or None."""
    version = importlib.metadata.version("rowvioli")  # milliseconds, not to be spent under the lock every claim shares
    sql(conn, "BEGIN")
    try:
        # init's lock, shared: an init waits for the claims under way, and a claim for an init, whose version it then
        # reads in the next statement; connect() read it before, and an init in between let a program of before claim
        sql(conn, f"SELECT {UNBOUNDED}, pg_advisory_xact_lock_shared(hashtext('_rowvioli')), "
                  "pg_advisory_xact_lock(0, 0)")
        if (schema := sql(conn, "SELECT schema_version FROM _rowvioli.meta")[0][0]) != target.SCHEMA_VERSION:
            raise SystemExit(target.other_version(schema))
        picked = sql(conn, f"SELECT id, source_id FROM ({CLAIMABLE}) c ORDER BY overdue DESC NULLS FIRST LIMIT 1",
                     [source, table, since])
        if not picked:
            sql(conn, "ROLLBACK")
            return None
        id, source_id = picked[0]
        sql(conn, "SELECT pg_advisory_lock($1::int, $2::int)", [source_id, id])  # the table lock outlives COMMIT
        sql(conn, "UPDATE _rowvioli.tables SET attempted_at = now(), attempts = attempts + 1, reason = NULL"
                  " WHERE id = $1", [id])
        # the lock was free, so a run of this table that still says `running` is dead (the status shows `worker lost`)
        sql(conn, """UPDATE _rowvioli.runs SET status = 'failed', finished_at = clock_timestamp(), reason = 'worker lost'
                      WHERE run = (SELECT max(run) FROM _rowvioli.runs WHERE "table" = $1) AND status = 'running'""",
            [id])  # only its newest can be: the one row, not all of runs, under the lock all claims share
        [(run,)] = sql(conn, """INSERT INTO _rowvioli.runs ("table", worker, definition, program_version)
                                SELECT $1, $2, definition, $3 FROM _rowvioli.meta RETURNING run""",
                       [id, worker, version])
        with conn.cursor() as c:
            target.execute(c, TABLE, [id])
            t = dict(zip([d[0] for d in c.description], c.fetchone()), run=run, worker=worker)
        sql(conn, "COMMIT")
    except BaseException:
        sql(conn, "ROLLBACK")
        raise
    t["options"] = json.loads(t["options"])  # the source's options, overridden by the table's
    # a dict under columns is stored as pairs (definition.ordered), any other value as written; `pinned` are the types
    # the definition gives, none where a connector of one's own takes another value there
    if isinstance(c := t["options"].get("columns"), list) and all(isinstance(p, list) and len(p) == 2 for p in c):
        t["options"]["columns"] = dict(c)
    t["pinned"] = c if isinstance(c := t["options"].get("columns"), dict) else {}
    t["name"] = f"{t['schema']}.{t['table']}"
    t["mirror"] = f"{quote(t['schema'])}.{quote(t['table'])}"
    t["log_table"] = f"{quote(t['schema'])}.{quote(t['table'] + '__log')}"
    t["history"] = f"{quote(t['schema'])}.{quote(t['table'] + '__history')}"
    return t


def load(conn, t):
    """Steps 2 to 6. Raises with the reason when the run fails."""
    if t["kind"]:  # what the claim found at the mirror's name, which no statement of a run fits
        raise Exception(f"{t['name']} is {t['kind']}, where the mirror is to be a table of its own, which rowvioli "
                        "creates or takes over: give the table another target_table")
    if t["hidden"]:  # a run that does not see every row writes again what it does not see
        tables, role = json.loads(t["hidden"]), reason.ROLE
        raise Exception(f"row level security is active on {' and '.join(t['schema'] + '.' + n for n, _ in tables)} "
                        f"for the worker's role {role}, which sees only the rows its policies let through, so a run "
                        "would write again what it does not see; the program cannot tell a policy that lets every row "
                        "through: drop it, or let the role through, and the next run goes on: "
                        # never DISABLE, which ends the policies for every role, nor OWNER TO, which takes the
                        # owner's rights: a table another role owns leaves the role's BYPASSRLS alone
                        + ("" if not all(owner for _, owner in tables) else "; ".join(
                            f"ALTER TABLE {quote(t['schema'])}.{quote(n)} NO FORCE ROW LEVEL SECURITY"
                            for n, _ in tables) + ", or ")
                        + f"ALTER ROLE {pasted(role)} BYPASSRLS, by a superuser")
    if t["instead"]:  # Postgres counts what the rule did, so no count of the run could tell
        rules, said = json.loads(t["instead"]), []
        for table in dict.fromkeys(table for table, _ in rules):
            names = [r for d, r in rules if d == table]
            said.append(f"{t['schema']}.{table} has the rule{'s' if names[1:] else ''} {' and '.join(names)}, which "
                        f"do{'' if names[1:] else 'es'} something instead of what a run writes into it, so "
                        + ("the mirror would differ from the source" if table == t["table"] else
                           "the change log would lose the rows of every run"))
        raise Exception("; ".join(said) + f": drop {'them' if rules[1:] else 'it'}, and the next run goes on: "
                        + "; ".join(f"DROP RULE {pasted(r)} ON {quote(t['schema'])}.{quote(d)}" for d, r in rules))
    t["since"] = since(conn, t)
    t["step"] = "reading the source"
    try:
        rows_read = stage(conn, t)
    except KeyError as e:  # a value the connector reads and the connection or the options lack, in the program's words
        if t["step"] == "reading the source" and (text := missing_value(e, t["source"], t["source_table"])):
            raise Exception(text) from None
        raise
    t["step"] = "checking the data"
    delivered = staged = sql(conn, COLUMNS, ["pg_temp._stage"])
    if t["changed_at"] and not CHANGED_AT.fullmatch(type := dict(staged).get(t["changed_at"], "")):
        raise Exception(f"changed_at names {t['changed_at']}, " + (
            f"which has the type {type}: name a column of type date, timestamp or timestamptz" if type else
            f"which table {t['source_table']} has not: name one of its columns: {', '.join(dict(staged))}"))
    mirror = sql(conn, COLUMNS, [t["mirror"]])  # empty before the first run
    log_columns = sql(conn, COLUMNS, [t["log_table"]])
    # decision 54: a connector whose catalog is its data (a file) has no column that goes; one its data lack this run
    # is empty. One a change log lacks, or every one without a change log, is not known to be from the source, and
    # check() stops it rather than empty a person's column. One the definition says is renamed to a column the data
    # have is renamed. REST delivers every column under `columns`, even one no row has: the definition is its catalog,
    # and a column taken out of it goes as one a database drops
    had, logged = dict(mirror), dict(log_columns)
    renamed = acting(t["options"].get("renamed"), had, dict(staged), logged)
    if t["catalog"] == "data" and (missing := [(n, type) for n, type in mirror if n not in dict(staged)
                                            and n not in renamed.values() and n in logged]):
        sql(conn, "ALTER TABLE _stage " + ", ".join(f"ADD {quote(n)} {type}" for n, type in missing))
        staged = sql(conn, COLUMNS, ["pg_temp._stage"])
    # an ANALYZE of autovacuum during a load that made a small table large counts its new pages, not yet their rows. The
    # planner then takes the table for one of no rows and compares each row with each, for hours: without nested loops
    # until the statistics know better. Less than a row per page is what tells it, or a bloated table, which loses little
    sql(conn, """SELECT set_config('enable_nestloop', CASE WHEN EXISTS (SELECT FROM pg_class
                        WHERE oid IN (to_regclass($1), to_regclass($2)) AND reltuples >= 0 AND reltuples < relpages)
                        THEN 'off' ELSE 'on' END, false)""", [t["mirror"], t["log_table"]])
    plan = check(conn, t, staged, mirror, log_columns, renamed)
    staged, plan["widen"], plan["followed"] = fit(conn, t, staged, mirror, log_columns, plan["renamed"], plan["cast"])
    if t["since"] and (dict(staged).keys() != dict(mirror).keys()
                       or any(v for k, v in plan.items() if k != "closed")):
        # what this run would do to columns or key is of every row, and it has read some
        sql(conn, "DROP TABLE _stage")
        t["whole"] = True
        return load(conn, t)
    t["step"] = "comparing with the mirror"
    # decision 54: the steps that write a row per row, named to the worker in case they outlast max_seconds
    replaced = plan["key"].get("by") == "definition"
    t["long"] = None
    if replaced:
        t["long"] = (f"replacing {t['name']} under the key ({', '.join(t['key'] or [])})"
                     + (", with a D and an I in the change log for every row" if plan["key"]["log"] else "")
                     + "; raise max_seconds once, until a run has replaced it")
    elif plan["gone"]:
        t["long"] = (f"writing a row of the change log for every row of {t['name']} that had a value in "
                     f"{' and '.join(plan['gone'])}; raise max_seconds once, until a run has written them")
    with long(t["long"]):
        # a first load has nothing to compare with. Without a key: compared by the copies of its rows
        counts = diff(conn, t, staged, mirror, plan) if mirror and (t["key"] or not plan["key"]) else None
    if t.get("taken") and not (t["key"] and t["log"]) and (counts["deleted"] or counts["updated"]) \
            and t["max_delete_share"] < 1:  # decision 54, item 11
        raise Exception(f"{t['name']} exists and rowvioli has not published it, and without a change log its first run "
                        f"would lose rows it changes: {counts['deleted']} of its rows the source lacks and "
                        f"{counts['updated']} differ from the source's; max_delete_share = 1.0 on the table lets one "
                        "run through, or give the table another target_table")
    if mirror and not t["since"]:  # a broken source must not empty the mirror in a perfectly consistent way (decision 18)
        # the mirror's rows, from a diff where one ran: under another key its D rows are all of them
        before = rows_read - counts["inserted"] + counts["deleted"] if counts else \
            sql(conn, f"SELECT count(*) FROM ONLY {t['mirror']}")[0][0]
        t["before"] = before
        # without a key or under another key the mirror may be replaced as a whole: only its shrinkage counts
        gone = counts["deleted"] if t["key"] and not replaced else before - rows_read
        if gone > 0 and gone / before > t["max_delete_share"]:
            share = f"{round(100 * gone / before)} % would be deleted, more than max_delete_share = " \
                    f"{t['max_delete_share']} allows"
            # a table taken over, perhaps by a mistyped target_table: said first, before the share is raised
            raise Exception((f"{t['name']} exists, rowvioli has not published it and it holds {before} rows, of which "
                             f"{share}: check that target_table names the table meant" if t.get("taken") else
                             f"{share.replace(' %', ' % of the rows', 1)}: the source table may have been replaced or "
                             "emptied") + "; if so, max_delete_share = 1.0 on the table lets one run through")
        # more than half goes: one delete is cheaper; or a widened column rewrites the mirror, which moves the copies
        # the diff found by their place, so that only a run that deletes none keeps its rows where they are
        if not t["key"] and counts and (counts["deleted"] * 2 > before or plan["widen"] and counts["deleted"]):
            counts = None
    t["step"] = "publishing"
    t["tries"] = time.monotonic() + 10  # decision 54: lock() and every wait after it, for up to ten seconds
    while True:
        t["locked"] = False
        try:
            return publish(conn, t, staged, delivered, mirror, log_columns, rows_read, counts, plan)
        except Exception as e:  # lock() bounds every wait after it at 50 ms: the run lets go of all and tries again
            state = getattr(e, "sqlstate", None) or ""
            if t["since"] and state.startswith("23"):
                # a consumer's constraint, such as a unique index: a row the source deleted, still in the mirror, may
                # hold what a new one brings
                sql(conn, "ROLLBACK")
                sql(conn, "DROP TABLE _stage, _diff")
                t["whole"] = True
                return load(conn, t)
            if not (t["locked"] and state == "55P03"):  # lock_not_available
                raise
            sql(conn, "ROLLBACK")
            if time.monotonic() > t["tries"]:
                raise Exception(f"{t['name']}, its change log and its history view were held by this run when an "
                                "object it needed was in use (such as a table with a foreign key to it, or its row in "
                                "_rowvioli.tables while apply ran), and it stayed in use for 10 s of tries, so the run "
                                "did not wait for it: nothing was published, the next run tries again") from None
            time.sleep(0.1)


# the types of a changed_at, as format_type writes them
CHANGED_AT = re.compile(r"date|timestamp(\(\d\))? with(out)? time zone")


def since(conn, t):
    """Decision 61: the moment from which a run reads what changed: the newest changed_at of the mirror less one hour,
    for a transaction of the source that stamped its rows before it committed. None to read the whole table: asked for,
    or a mirror that says no such moment."""
    if not t["changed_at"] or t["whole"]:
        return None
    column, type = quote(t["changed_at"]), dict(sql(conn, COLUMNS, [t["mirror"]])).get(t["changed_at"], "")
    if not CHANGED_AT.fullmatch(type):
        return None
    owned(conn, t, False)  # else the mirror of another role stops here in Postgres's words, without the way out
    # no row changed after the last read is older than that read, so a newer moment in the mirror, such as a row dated
    # 2099, does not count as the newest. A local time says no zone, and in the one furthest west it is 12 hours behind
    # UTC: so no zone, nor a change of it, loses a row. The first years are left out: Python and ODBC have none BC
    last = "$1" if type.endswith("with time zone") else "($1 AT TIME ZONE 'UTC' - interval '12 hours')"
    newest = f"SELECT max({column}) FROM ONLY {t['mirror']} WHERE {column} BETWEEN '0002-01-01' AND {last}"
    return sql(conn, f"SELECT (coalesce(({newest}), (SELECT {last} WHERE EXISTS (SELECT FROM ONLY {t['mirror']} WHERE "
                     f"{column} IS NOT NULL))) - interval '1 hour')::{type}", [t["read_at"]])[0][0]


def fail(conn, t, reason):
    """The one way a run fails: the reason on the table and the run's row first, then the lock, which goes with
    the connection. A run whose publish committed before the signal that brought it here stays `ok`, as its row says."""
    try:  # outside a transaction a ROLLBACK writes a warning into the server log; inside one, now() stands still
        inside = sql(conn, "SELECT now()") == sql(conn, "SELECT now()")
    except Exception:  # an aborted transaction answers nothing but its ROLLBACK
        inside = True
    if inside:
        sql(conn, "ROLLBACK")
    if sql(conn, """WITH r AS (UPDATE _rowvioli.runs SET status = 'failed', finished_at = clock_timestamp(), reason = $2
                                WHERE run = $1 AND status <> 'ok' RETURNING "table")
                    UPDATE _rowvioli.tables t SET reason = $2 FROM r WHERE t.id = r."table" RETURNING 1""",
           [t["run"], reason]):
        return {"status": "failed", "reason": reason}
    [counts] = sql(conn, "SELECT inserted, updated, deleted FROM _rowvioli.runs WHERE run = $1", [t["run"]])
    return {"status": "ok", **dict(zip(("inserted", "updated", "deleted"), counts))}


ORPHANED = []  # the worker died: the run asked itself to end


def orphaned():
    """Decision 33: a worker killed hard takes its runs with it. Stdin is a pipe from the worker that it never
    writes to; it ends with the worker on every platform (a parent id does not change on Windows), and the run
    process ends with it; its connection and lock go too. On POSIX it first asks itself as the worker asks a run
    (work.interrupt), so that its driver cancels what it waits for and it records `worker lost`, and ends after 5
    seconds."""
    while os.read(0, 4096):  # not sys.stdin.buffer.read(): its lock aborts the interpreter if it exits meanwhile
        pass
    if os.name != "nt":
        ORPHANED.append(True)
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)
    os._exit(1)


def forget(conn, t):
    """Decision 63: deletes the old ones among the table's oldest 100 runs, so that each run takes away more than it
    adds and none has a long backlog to clear. The last publish of more than 31 days ago stays, as do those after it: the
    freshness view reads them."""
    sql(conn, """WITH oldest AS (SELECT run, status, coalesce(finished_at, started_at) AS ended FROM _rowvioli.runs
                                  WHERE "table" = $1 ORDER BY run LIMIT 100)
                 DELETE FROM _rowvioli.runs WHERE run IN (
                     SELECT r.run FROM _rowvioli.runs r JOIN oldest o ON o.run = r.run CROSS JOIN _rowvioli.meta m
                      WHERE o.ended < now() - m.runs_keep
                        AND (o.status <> 'ok' OR EXISTS (SELECT FROM oldest n WHERE n.status = 'ok' AND n.run > o.run
                                                                            AND n.ended < now() - interval '31 days'))
                        -- a person may be deleting them too: the worker gives a run that has answered five seconds
                        FOR UPDATE OF r SKIP LOCKED)""",
        [t["id"]])


def main(worker, source, table, since=""):
    if hasattr(signal, "SIGBREAK"):  # Ctrl+Break reaches the run processes too, and they are to finish (decision 33)
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    # a library may write to stdout, DuckDB its progress bar: only say() reaches the worker, the rest is dropped
    channel.CHANNEL = os.fdopen(os.dup(1), "w")
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    try:  # under a limit of threads the watch's start raises: said as a reason too
        threading.Thread(target=orphaned, daemon=True).start()
        conn = target.connect(pooler=False)  # the worker that started this process checked for a pooler
        t = claim(conn, worker, source, table, since)
    except (Exception, SystemExit) as e:  # nothing to record it on: the worker says it (decision 54, item 8: by the
        # one rule), also what connect() refuses, such as a schema version another program's init brought
        say(error="connection to the target lost" if lost(e) else reason_line(target_secrets(), e, "claiming"))
        raise SystemExit(1) from None
    if t is None:
        return
    say(claimed=t["name"], run=t["run"], max_seconds=t["max_seconds"])
    try:
        answer = load(conn, t)
    except BaseException as e:  # everything, so no unscrubbed traceback reaches stderr (open point F4)
        step = t.get("step", "claiming")
        try:
            answer = {"reason": reason_line(t.get("values", []), e, step, t.get("source_table"), t.get("source"),
                                           not t.get("key"))}
        except Exception:  # an exception whose text raises in turn: the run fails all the same, with a reason
            answer = {"reason": plain(f"the driver gave a message rowvioli cannot read while {step} "
                                      f"({type(e).__name__})")}
    if "reason" in answer:  # outside the except, so a failing fail() cannot print the unscrubbed error with it
        try:
            answer = fail(conn, t, "worker lost" if ORPHANED else answer["reason"])
        except Exception:  # the target dropped the connection: the lock went with it, nothing can be stored
            answer = {"status": "failed", "reason": "connection to the target lost"}
    say(table=t["name"], **answer)
    if t["old_runs"]:
        with contextlib.suppress(Exception):  # after the answer: the run is over, and the next one tries again
            forget(conn, t)
    conn.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
