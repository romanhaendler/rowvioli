"""One run, in a process of its own (docs/loading.md "A run"): claim, stage, diff, publish, or fail.

Started by the worker loop as `python -m rowvioli.load <worker> <source> <table> <since>` (`since`: when a `run`
began, empty for `work`), with a pipe on stdin that ends with the worker. It tells the worker on stdout, one JSON
object per line: {"claimed": <target table>, "run", "max_seconds"} right after the claim, before reading,
{"long": <what>} before a step of a change that may outlast max_seconds and {"long": null} after it, and
{"table": <target table>, "status", ...counts or "reason"} at the end. It prints nothing if it claimed nothing.
"""
import contextlib
import importlib.metadata
import itertools
import json
import os
import queue
import re
import signal
import sys
import threading
import time
from datetime import datetime

import pyarrow as pa
import pyarrow.compute as pc

from . import contract, reason, seal, target
from .reason import READABLE, connection_values, lost, missing_value, pasted, plain, reason_line, target_secrets
from .definition import CONTROL, RESERVED
from .target import CLAIMABLE, UNBOUNDED, literal, quote, sql

TABLE = """SELECT t.id, s.name AS source, s.type, s.connection, s.key_id, t.source_table, t.target_schema AS schema,
                  t.target_table AS "table", t.key, t.log, t.max_seconds, (s.options || t.options)::text AS options,
                  t.max_delete_share::float8 AS max_delete_share, t.loaded_at IS NOT NULL AS loaded,
                  t.changed_at, t.read_at,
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

# the columns of a table by name and type as Postgres shows them; none for a table that does not exist
COLUMNS = """SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute
              WHERE attrelid = to_regclass($1) AND attnum > 0 AND NOT attisdropped ORDER BY attnum"""

PRIMARY_KEY = """SELECT a.attname FROM pg_index i, unnest(i.indkey) WITH ORDINALITY k(attnum, n), pg_attribute a
                  WHERE i.indrelid = $1::regclass AND i.indisprimary AND a.attrelid = i.indrelid
                    AND a.attnum = k.attnum ORDER BY k.n"""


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
            if not (t["locked"] and getattr(e, "sqlstate", None) == "55P03"):  # lock_not_available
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
    for a transaction of the source that stamped its rows before it committed, and for the hour a local time repeats in
    autumn. None to read the whole table: asked for, or a mirror that says no such moment."""
    if not t["changed_at"] or t["whole"]:
        return None
    column, type = quote(t["changed_at"]), dict(sql(conn, COLUMNS, [t["mirror"]])).get(t["changed_at"], "")
    if not CHANGED_AT.fullmatch(type):
        return None
    # a moment after the last read is none the mirror can go by: one row dated 2099 would end the reading of changes. A
    # local time may be 14 hours ahead of UTC. The first years are left to a whole read: Python and ODBC have none BC
    last = "$1" if type.endswith("with time zone") else "($1 AT TIME ZONE 'UTC' + interval '14 hours')"
    return sql(conn, f"SELECT (max({column}) - interval '1 hour')::{type} FROM ONLY {t['mirror']} "
                     f"WHERE {column} BETWEEN '0002-01-01' AND {last}", [t["read_at"]])[0][0]


def held(conn, t, short, log=False):
    """Fails the run where a consumer's trigger on the mirror, or with `log` on the change log, kept rows of it from
    changing, which Postgres does without a word (a BEFORE trigger that returns NULL; a rule DO INSTEAD stops the run
    before, in load()): `short`, (what, rows kept, rows the run changed). Before COMMIT, so nothing is published. Names
    the enabled row-level BEFORE triggers of the table for those events, which only this stop reads."""
    if not (said := [f"{n} of {of} rows from being {what}" for what, n, of in short if n]):
        return
    table, name = (t["log_table"], f"{t['name']}__log") if log else (t["mirror"], t["name"])
    # tgtype: 1 a row's, 2 before; tgenabled O and A fire in a session of origin, as the run's is; a parent's trigger
    # Postgres 14 clones to a partition as an internal one
    triggers = sql(conn, "SELECT tgname::text, tgtype FROM pg_trigger WHERE tgrelid = $1::regclass AND (NOT "
                         "tgisinternal OR tgparentid <> 0) AND tgenabled IN ('O', 'A') AND tgtype & 3 = 3 ORDER BY 1",
                   [table])
    events = sum({"inserted": 4, "deleted": 8, "updated": 16}[what] for what, n, _ in short if n)
    if not (names := [n for n, type in triggers if type & events]) and events & 16:
        # an update's shortfall may be the insert of a row a person deleted while the run compared (the lost branch)
        names = [n for n, type in triggers if type & 4]
    where, so = (f"the change log {name}", "so the change log would lose them") if log else \
        (f"the mirror {name}", "so the mirror would differ from the source")
    if not names:  # dropped or disabled since, or another cause
        raise Exception(f"{where} kept {' and '.join(said)}, {so}, though no enabled BEFORE trigger on it does that "
                        "now; nothing was published, and the next run compares again")
    raise Exception(f"the trigger{'s' if names[1:] else ''} {' or '.join(names)} on {where} kept {' and '.join(said)}"
                    f", {so}; nothing was published: drop {'them' if names[1:] else 'it'} or disable "
                    f"{'them' if names[1:] else 'it'}, and the next run goes on: "
                    + "; ".join(f"ALTER TABLE {table} DISABLE TRIGGER {pasted(n)}" for n in names))


def acting(stated, had, delivered, logged):
    """Decision 54: the renames of `stated`, new name to old, that act: the old column is gone from what the source
    delivered and the new one has come."""
    return {new: old for new, old in (stated or {}).items() if old in had and old not in delivered
            and new in delivered and new not in had and (not logged or old in logged)}


def check(conn, t, staged, mirror, log_columns, renamed):
    """Step 4 (docs/loading.md "Checks before publishing") and the plan (decision 54): what the run does to the columns
    besides adding the new ones, which publish adds. Every stop a rule makes is here, before anything is written. The
    plan: `gone`, the mirror's columns that leave it and stay in the change log, `retired`, the change log's columns
    that keep their values under another name as one of another family comes, old name to new, and `key` when the
    mirror's primary key is not the definition's: the primary key it `was`, whether the change is `by` the definition
    or the primary key was changed by hand and is put back, and whether a change `log` exists. `renamed`, new name to
    old, the columns that keep their values and history under another name, the stated ones given and the proven ones
    added, and `proven`, the note of each one the data proved. `unpinned`, the retired ones whose pin under `columns`
    was taken out. `moved`, the names the retired and renamed columns have after the run, old name to new."""
    types, logged, had = dict(staged), dict(log_columns), dict(mirror)
    # first: a table or view of a person's under the name of the change log or the history view is never taken for it.
    # The change log's always, since one of the program's stops a run that would not write it (below)
    names = [(f"{t['name']}__log", "change log", "r", ("_run", "_op", "_loaded_at"))]
    if t["key"] and t["log"]:  # the history view's only where the run has one: 0.4.1 loaded beside a person's
        names.append((f"{t['name']}__history", "history view", "v", ("_valid_from", "_valid_to")))
    for name, what, kind, own in names:
        quoted = t["log_table"] if what == "change log" else t["history"]
        found = sql(conn, "SELECT relkind FROM pg_class WHERE oid = to_regclass($1)", [quoted])
        if found and (found[0][0] != kind or not set(own) <= dict(sql(conn, COLUMNS, [quoted])).keys()):
            raise Exception(f"{name} is not rowvioli's {what} (a {'table' if kind == 'r' else 'view'} with the columns "
                            f"{', '.join(own[:-1])} and {own[-1]}), so the run leaves it alone: rename it, or give the "
                            "table another target_table")
    key = t["key"] or []
    # a table there that the program has not published: not loaded under this name, no change log, no record of the
    # name, none of this table's under a name gone (a mirror renamed by hand). A person's, perhaps named by mistake: it
    # is taken over as it is, never altered, and its difference is told, never a drop (docs/operation.md)
    if mirror and not log_columns and not t["loaded"] and not sql(conn, """
            SELECT 1 FROM _rowvioli.columns WHERE (target_schema, target_table) = ($1, $2)
                OR id = $3 AND to_regclass(format('%I.%I', target_schema, target_table)) IS NULL LIMIT 1""",
                                                                  [t["schema"], t["table"], t["id"]]):
        primary = [k for (k,) in sql(conn, PRIMARY_KEY, [t["mirror"]])]
        # whose rows a read of the table shows, and the run, which reads ONLY the mirror, neither logs nor compares
        [(children, count)] = sql(conn, "SELECT string_agg(inhrelid::regclass::text, ', ' ORDER BY 1), count(*) "
                                        "FROM pg_inherits WHERE inhparent = $1::regclass", [t["mirror"]])
        narrow = misfits(conn, [(t["mirror"], n, had[n]) for n, type in staged if n in had and had[n] != type
                                and family(had[n]) == family(type) and wider(had[n], type) != had[n]])
        differ = [f"column {n} is not in the source" for n in had if n not in types] \
            + [f"column {n} of the source, {types[n]}, is not in it" for n in types if n not in had] \
            + [f"column {n} is {had[n]} there and {types[n]} in the source" for n in had
               if n in types and family(had[n]) != family(types[n])] \
            + [f"column {n} is {had[n]} there, which a value of the source's {types[n]} does not fit"
               for _, n, _ in narrow] \
            + ["its primary key is {}, the table's key {}".format(
                *(f"({', '.join(k)})" if k else "none" for k in (primary, key)))] * (set(primary) != set(key)) \
            + [f"{children} inherit{'s' if count == 1 else ''} from it"] * bool(count)
        if differ:
            raise Exception(f"{t['name']} exists and rowvioli has not published it, which takes such a table over "
                            "only where its columns, their types and its primary key are those of the source and no "
                            "table inherits from it, and changes none of them; here "
                            f"{', '.join(differ)}: make them the source's, or give the table another target_table")
        t["taken"] = True  # its rows change only where a change log keeps them (decision 54, item 11)
    if mirror:  # before the first statement on its rows
        owned(conn, t, False)
    if key:  # the change log's own columns are never what a way out below renames
        # the diff, the change log and the history view carry them beside the table's columns
        for name in RESERVED if t["log"] else ["_op"]:
            if name in types:
                freed = "; log = false frees it" if name != "_op" else \
                    "; _op cannot be freed: read the source through a view of it that names that column otherwise"
                raise Exception(f"column {name} is a name of the change log or the history view, so a table with a "
                                f"key cannot have it{freed}")

    def way(column):
        return ("rename that column of the change log and drop its history view, which the next run creates again: "
                f"ALTER TABLE {t['log_table']} RENAME COLUMN {column} TO <another name>; DROP VIEW {t['history']}")
    for new, old in renamed.items():  # the renames the definition states that act in this run (load)
        stated = f"column {old} is renamed {new} in the table's definition"
        if family(had[old]) != family(types[new]):
            raise Exception(f"{stated}, but {had[old]} and {types[new]} are types of two families, so their values "
                            f"are not the same: take {new} out of renamed")
        if new in logged:
            raise Exception(f"{stated}, but the change log has a column {new} already: " + way(pasted(new)))
    # the key after the renames: Postgres renames a column inside the primary key by itself (decision 54)
    renamed_to = {old: new for new, old in renamed.items()}
    primary_key = [renamed_to.get(k, k) for (k,) in sql(conn, PRIMARY_KEY, [t["mirror"]])] if mirror else []
    plan = {"renamed": renamed, "proven": {}, "gone": [], "retired": {}, "key": {}, "unpinned": [], "cast": {}}
    # a change log that exists is complete, and the program never ends one: a run that would leave it behind its mirror,
    # or lay a new mirror's history over it, fails, before a column or the key is looked at
    if log_columns and not (key and t["log"] and mirror):
        why = ("this run would not write to it (log = false or no key)" if not (key and t["log"])
               else "its mirror is missing")
        # without it, a column the source no longer has in its family stops with its drop: said here, so one round leads out
        drops = "; ".join(f"ALTER TABLE {t['mirror']} DROP COLUMN {pasted(n)}" for n, type in mirror
                          if n not in renamed.values() and (n not in types or family(types[n]) != family(type)))
        raise Exception(f"the change log {t['name']}__log exists and {why}: drop it with its history view "
                        f"(DROP TABLE {t['log_table']} CASCADE)"
                        + (f", and with it the columns of the mirror the source no longer has, whose values are "
                           f"nowhere else then ({drops})" if drops else "")
                        + ", or rename both" + (" with the mirror" if mirror else ""))
    # from here a change log implies a key, log = true and a mirror
    # nothing is proven without a catalog, a key or a change log, nor joined by a key of another family, which stops below
    if log_columns and not t["catalog"] and set(primary_key) == set(t["key"]) \
            and all(family(had[renamed.get(k, k)]) == family(types[k]) for k in t["key"]):
        proofs = proven(conn, t, mirror, staged, log_columns, renamed)
        renamed.update({new: old for new, (old, _) in proofs.items()})
        plan["proven"] = {new: note for new, (_, note) in proofs.items()}
    # a text column of a source with a catalog whose type is now one of IN_PLACE takes it in place, as a widening,
    # where every value of mirror and change log casts to it unchanged: the text a type wrote, such as 0.9.3's for an
    # inet; and 0.9.3's integer[] for an oid[] (decision 54, item 9). Not a file's or REST's, whose types the
    # definition gives or the data guess
    if cast := [(n, types[n]) for n, type in mirror if not t["catalog"] and n in types
                and family(types[n]) != family(type) and (logged.get(n) if log_columns else type) == type
                and ((type == "text" or type == "text[]" and types[n].endswith("[]")) and IN_PLACE.fullmatch(
                    types[n].removesuffix("[]")) or (type, types[n]) == ("integer[]", "bigint[]"))]:
        with long(f"reading {', '.join(n for n, _ in cast)} in every row of {t['name']}"
                  + (" and its change log" if log_columns else "") + " to tell whether each value casts to the "
                  "source's type; raise max_seconds once, until a run has told it"):
            # a consumer's unique index too, which the cast builds anew, where it holds the column unique by itself
            # (ticket arrays/02); one on an expression or a condition alter() names
            unique = sql(conn, "SELECT a.attname::text FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid "
                               "AND a.attnum = i.indkey[0] WHERE i.indrelid = $1::regclass AND i.indisunique AND "
                               "i.indnkeyatts = 1 AND i.indexprs IS NULL AND i.indpred IS NULL", [t["mirror"]])
            plan["cast"] = dict(casts(conn, t["mirror"], cast, [*key, *(n for (n,) in unique)]))
            if log_columns:
                plan["cast"] = dict(casts(conn, t["log_table"], list(plan["cast"].items())))
    missing, drops = [], []  # stopped after the loop, together, so that one statement leads out
    for name, type in mirror:
        if name in renamed.values():
            continue
        # a run adds a column to mirror and change log together, so one only the mirror has is a person's (story 8)
        # a column added to the change log too would leave the mirror with its values, so the copy is the way out
        if log_columns and name not in logged:
            raise Exception(f"column {name} of the mirror is not in the change log, so it is not known to be from the "
                            "source; " + (f"the source brings a column {name}, which a run would write into: "
                                          if name in types else "")
                            + "drop it from the mirror, after copying its values into a table of your own if they are "
                              "to be kept: CREATE TABLE <a table of yours> AS SELECT "
                              f"{', '.join(pasted(c) for c in [*t['key'], name])} FROM {t['mirror']}; "
                              f"ALTER TABLE {t['mirror']} DROP COLUMN {pasted(name)}")
        # the mirror's type changed by hand (cases G4), whatever the source delivers (ticket 17, M4)
        if name in logged and family(logged[name]) != family(type):
            raise Exception(f"column {name} of the mirror has the type {type}, of another family than the "
                            f"{logged[name]} it has in the change log, and a run does not change it back; drop it from "
                            f"the mirror and the next run brings it again: "
                            f"ALTER TABLE {t['mirror']} DROP COLUMN {pasted(name)}")
        if name not in types:
            if not log_columns:
                missing.append(name)
            plan["gone"].append(name)
        elif family(types[name]) != family(type) and name not in plan["cast"]:  # goes and comes (decision 54)
            changed = f"column {name} has changed its type from {type} to {types[name]}"
            if name in (t["key"] or []):  # first: a drop would take the key column for good
                raise Exception(f"{changed}, a type of another family in the key"
                                + (" whose values do not all cast to it unchanged (two would become one, or one does "
                                   "not cast or would round)" if name in dict(cast) else "")
                                + ", so a row before cannot be told from one after: give the table another "
                                  "target_table, which begins a new mirror")
            # where the definition names the columns it is the catalog. CSV, Excel and JSON deliver every other column
            # as text or jsonb, so another family there is a pin taken out; a type the file brings itself can flip
            if t["catalog"] == "data" and name not in t["pinned"]:
                if name in t["own_types"]:
                    raise Exception(f"{changed}; a source without a catalog guesses its types, so pin it under "
                                    "columns in the table's definition; where its pin was taken out, a person drops it "
                                    f"and the next run adds it anew: ALTER TABLE {t['mirror']} DROP COLUMN "
                                    f"{pasted(name)}")
                plan["unpinned"].append(name)
            if not log_columns:
                drops.append((name, type))
            plan["gone"].append(name)
    if missing or drops:
        one = len(missing + drops) == 1
        them = "it" if one else "them"
        anew = "" if not drops else f" and the next run adds {them} anew" if not missing else \
            " and the next run adds those whose type changed anew"
        raise Exception(", ".join([f"column {n} is missing in the source" for n in missing] + [
                            f"column {n} has changed its type from {type} to {types[n]}" for n, type in drops])
                        + f", and no change log keeps {'its' if one else 'their'} values, so a person drops {them}"
                        f"{anew}: ALTER TABLE {t['mirror']} "
                        + ", ".join(f"DROP COLUMN {pasted(n)}" for n in [*missing, *(n for n, _ in drops)])
                        # followed literally, the drop takes a consumer's indexes, constraints and grants on it too
                        + "".join(f"; dropping column {n} drops {note} too" for n in [*missing, *(n for n, _ in drops)]
                                  if (note := sql(conn, DROPS_WITH, [t["mirror"], n])[0][0])))
    # decision 54: the columns the last run recorded and its key (this target name's: an old one that stays keeps the
    # key it had)
    recorded = sql(conn, 'SELECT "column", mirror, "key" FROM _rowvioli.columns WHERE id = $1 AND target_schema = $2 '
                         'AND target_table = $3 ORDER BY "key"', [t["id"], t["schema"], t["table"]]) if mirror else []
    # a column the last run recorded in the mirror that a person dropped from it: its last values are closed in the
    # change log, as for a column that goes, and what the source delivers comes as a column that comes back (tickets
    # 17, M3, and 18). Without a record (a table last loaded before version 4) every column of the change log, in this
    # one run: write_log closes only a value that differs from the mirror's, which 0.4.1 left where a person dropped a
    # column it added again and a row's value had become null
    if log_columns:
        plan["closed"] = [n for n, in_mirror, _ in recorded if in_mirror and n in logged and n not in had] if recorded \
            else [n for n in logged if n not in ("_run", "_op", "_loaded_at", *(renamed.get(k, k) for k in key))]
    said = comments(conn, t)  # decision 54: a retired column is known by its comment, never by its name
    retired = {n: was for n, text in said.items() if (was := retirement(text))}
    for name, type in staged:
        if name not in logged or name in had and name not in plan["gone"]:
            continue
        if name in retired:
            raise Exception(f"column {name} of the source has the name under which the change log keeps the old "
                            f"values of {retired[name]}: " + way(pasted(name)))
        if family(logged[name]) == family(type):
            continue
        new = f"{name}__{t['run']}"
        if new in logged or new in types:  # by the source too, in this very run
            raise Exception(f"column {name} of the change log is to keep its old values under {new}, a name that is "
                            "taken: a later run keeps them under its own number, nothing is to be done")
        plan["retired"][name] = new
    # named together, so one round of work leads out: a column renamed alike in mirror and change log goes as one gone
    # from the source, and the source's comes anew (a change log's alone left the mirror's, unknown to it, P18)
    if overlong := {n: new for n, new in plan["retired"].items() if len(new.encode()) > 63}:
        raise Exception(f"the change log is to keep the old values of {' and '.join(overlong)} under "
                        f"{' and '.join(overlong.values())}, names longer than 63 bytes, the most Postgres keeps of a "
                        "name: give each the same shorter name in mirror, change log and history view, and the next run lets "
                        "it go as a column gone from the source, in one step: " + "; ".join(
                            f"ALTER {kind} {table} RENAME COLUMN {pasted(n)} TO <a shorter name>" for n in overlong
                            for kind, table in ([("TABLE", t["mirror"])] if n in had else [])
                            + [("TABLE", t["log_table"]), ("VIEW", t["history"])]))
    if mirror:
        was = [renamed_to.get(c, c) for c, _, k in recorded if k is not None]
        if set(primary_key) != set(key):  # the same columns in another order are the same key (story 20)
            # the key the last run recorded is the definition's, so a person changed the primary key
            # without a record (a program that kept none), the comment on _op names the key the change log was
            # written under, which is the definition's where a person changed the primary key
            keys = None if recorded or not log_columns else stretches(said)
            hand = set(was) == set(key) if recorded else \
                {renamed_to.get(c, c) for c in keys[-1]["key"]} == set(key) if keys else \
                before_the_record(conn, t, primary_key, key, log_columns, renamed)
            # by the definition, from the key the change log was written under, also where a person changed the
            # primary key to a third one meanwhile (ticket 18)
            old = was or ([renamed_to.get(c, c) for c in keys[-1]["key"]] if keys else primary_key)
            plan["key"] = {"was": primary_key if hand else old, "by": "hand" if hand else "definition",
                           "log": bool(log_columns), "primary": primary_key}
        elif log_columns and was and set(was) != set(key):
            # a person changed the primary key by hand to the definition's new key before a run did: the change log is
            # written under the recorded one, so the run changes the key as the definition would (ticket 18)
            plan["key"] = {"was": was, "by": "definition", "log": True, "primary": primary_key}
        elif log_columns and not sql(conn, "SELECT 1 FROM _rowvioli.columns WHERE id = $1 LIMIT 1", [t["id"]]):
            # before the record (0.4.1, which wrote no comment on _op): the change log must fit the key, and the comment
            # a person wrote at its stop says the key it was written under, which the run changes (ticket 19)
            if not (keys := stretches(said)):
                before_the_record(conn, t, primary_key, key, log_columns, renamed)
            elif {renamed_to.get(c, c) for c in keys[-1]["key"]} != set(key):
                # a first fill writes every row at one moment: under a key a change log was written under, no value has
                # two rows of one _op at one moment (not an I while it lives, which rows deleted by hand also break)
                with long(f"reading the change log {t['name']}__log under the key the comment on _op names, to tell "
                          "whether it was written under it; raise max_seconds once, until a run has told it"):
                    twice = sql(conn, f"SELECT 1 FROM ONLY {t['log_table']} GROUP BY "
                                      f"{', '.join(quote(c) for c in keys[-1]['key'])}, _op, _loaded_at "
                                      "HAVING count(*) > 1 LIMIT 1")
                if twice:
                    raise Exception(f"the comment on column _op of the change log {t['name']}__log names "
                                    f"({', '.join(keys[-1]['key'])}) last, but the change log has several rows of one "
                                    f"value of it at one moment, so it was not written under it: {written_under(t)}")
                plan["key"] = {"was": [renamed_to.get(c, c) for c in keys[-1]["key"]], "by": "definition", "log": True,
                               "primary": primary_key}
        # the diff joins the mirror by the definition's key, or where it replaces it writes its old rows' D by the old
        # one into a change log: a key column it lacks went by hand
        by = plan["key"].get("by") == "definition"
        if lost := [k for k in (plan["key"]["was"] if by and plan["key"]["log"] else [] if by else key)
                    if renamed.get(k, k) not in had]:
            raise Exception(f"key column {' and '.join(lost)} is missing in the mirror {t['name']}, dropped by hand, so "
                            "its rows cannot be told apart: give the table another target_table, which begins a new "
                            "mirror")
    # decision 54: one branch over a change log written under two keys gives wrong rows, so the record says them
    if log_columns and stretches(said) is None and (text := noted(conn, t)):
        raise Exception(f"the comment on column _op of the change log {t['name']}__log, which says the keys it was "
                        "written under, is missing or unreadable, and the key has changed: put it back, "
                        f"COMMENT ON COLUMN {t['log_table']}._op IS {literal(text)}")
    # and one that names another key last than the one the change log is written under, before this run's renames
    last = [renamed.get(c, c) for c in (plan["key"]["was"] if plan["key"].get("by") == "definition" else key)]
    if log_columns and last and (keys := stretches(said)) and set(keys[-1]["key"]) != set(last):
        text = (note := noted(conn, t)) or json.dumps([{"key": last}])
        way = f"put it back, COMMENT ON COLUMN {t['log_table']}._op IS {literal(text)}"
        # without a record under this target name (a mirror renamed by hand) a primary key changed by hand to the
        # definition's is the other cause, and the comment the program wrote is no way out (ticket 18)
        if not was and set(primary_key) == set(key):
            [(name,)] = sql(conn, "SELECT conname FROM pg_constraint WHERE conrelid = $1::regclass AND contype = 'p'",
                            [t["mirror"]])
            back = (f"ALTER TABLE {t['mirror']} DROP CONSTRAINT {pasted(name)}, ADD PRIMARY KEY "
                    f"({', '.join(pasted(c) for c in keys[-1]['key'])})")
            way = (f"put the old primary key back, and the next run changes it as the definition says, {back}"
                   # without a note the text is built from the definition's key, never written under (ticket 19)
                   if not note or text == said["_op"] else
                   f"put back what was changed, the comment, COMMENT ON COLUMN {t['log_table']}._op IS "
                   f"{literal(text)}, or the old primary key, {back}")
        raise Exception(f"the comment on column _op of the change log {t['name']}__log, which says the keys it was "
                        f"written under, names ({', '.join(keys[-1]['key'])}) last, where the change log is written "
                        f"under ({', '.join(last)}): the comment was changed, or the mirror's primary key was changed "
                        f"by hand to the definition's new key before a run changed it; {way}")
    # the same for a retired column's comment, whose text the record noted when the run retired it
    # also under an old target name (a mirror renamed by hand), where this one has not recorded the column otherwise
    for name, note in sql(conn, """SELECT "column", note FROM _rowvioli.columns c WHERE id = $1 AND NOT mirror
                                      AND strpos(note, $2) > 0 AND ((target_schema, target_table) = ($3, $4)
                                       OR NOT EXISTS (SELECT FROM _rowvioli.columns o WHERE (o.target_schema,
                                                      o.target_table, o."column") = ($3, $4, c."column")))""",
                          [t["id"], RETIRED_NOTE, t["schema"], t["table"]]):
        if name in said and name not in retired:
            text = retired_comment(note)
            raise Exception(f"the comment on column {name} of the change log {t['name']}__log, which says that it "
                            f"keeps the old values of {retirement(text)}, is missing or unreadable: put it back, "
                            f"COMMENT ON COLUMN {t['log_table']}.{pasted(name)} IS {literal(text)}")
    if key:
        names = ", ".join(quote(k) for k in key)
        # without statistics the planner expects few keys and hashes them, which spills a batch per row under a small
        # work_mem
        sql(conn, f"ANALYZE _stage ({', '.join(quote(k) for k in dict.fromkeys(key))})")  # a key may name one twice
        if sql(conn, f"SELECT 1 FROM _stage WHERE {' OR '.join(quote(k) + ' IS NULL' for k in key)} LIMIT 1"):
            # a source without a catalog delivers a field its data lack, or name otherwise, as null
            missing = " or missing from its data, where it may be named otherwise, also in case" if t["catalog"] else ""
            raise Exception(f"a key column of ({names}) is null in a row of the source{missing}: give it a value there, "
                            "or give the table a key whose columns always have one")
        if sql(conn, f"SELECT 1 FROM _stage GROUP BY {names} HAVING count(*) > 1 LIMIT 1"):
            raise Exception(f"a key combination of ({names}) occurs twice in the source: make it unique there, or give "
                            "the table a key that identifies a row")
    plan["moved"] = plan["retired"] | {old: new for new, old in renamed.items()}  # the names carry_out gives
    return plan


# the note in the columns table of a change of key, before the comment's text (the reader's versions may come first)
KEYS_NOTE = "the change log's keys: "
RETIRED_NOTE = "the change log's comment: "  # the note of a retired column, before its comment's text


def noted(conn, t):
    """The latest text of the comment on _op the columns log noted for the table, under any of its target names (a
    mirror renamed by hand), or None. Only a note of this change log counts, one no older than its first row: a change
    log created again, or one of an earlier target name, may have had other stretches (ticket 17). A note of this
    target name comes first: another's may be newer, made while the table was loaded under it (ticket 18). Not a D row:
    the old name of a renamed column takes its note along at the moment the new name notes the new text."""
    found = sql(conn, """SELECT substr(note, strpos(note, $2) + length($2)), _loaded_at FROM _rowvioli.columns__log
                          WHERE id = $1 AND strpos(note, $2) > 0 AND _op <> 'D'
                          ORDER BY (target_schema, target_table) = ($3, $4) DESC, _loaded_at DESC LIMIT 1""",
                [t["id"], KEYS_NOTE, t["schema"], t["table"]])
    # the oldest rows come first in a change log that is only appended to, so EXISTS ends at once where one counts
    if found and sql(conn, f"SELECT EXISTS (SELECT FROM ONLY {t['log_table']} WHERE _loaded_at <= $1)",
                     [found[0][1]])[0][0]:
        return found[0][0]


def written_under(t):
    """The way out of a stop before the record where the change log was not written under a key (ticket 19)."""
    return ("say the key it was written under, every column of the key the table had when its change log was written, "
            "by the names the change log has, and the next run changes the key as the definition says: COMMENT ON "
            f"COLUMN {t['log_table']}._op IS " + literal(json.dumps([{"key": ["<each column of that key>"]}])))


def before_the_record(conn, t, primary_key, key, log_columns, renamed):
    """Decision 54: whether a person changed the primary key of a mirror the record does not know (a target of 0.4.1,
    which refused every run under a primary key other than the definition's). The table's last successful run loaded
    under the definition's key then, so the same definition now says a person changed it. Otherwise the change log,
    written under one of the two keys, says which: under the other a key value has two rows at one moment, an I while
    it lives or a U or D while it does not. Stops where neither tells: the program never guesses what identifies a
    row (story 22). Where the primary key is the definition's, the change log must fit it (ticket 19)."""
    [(same,)] = sql(conn, """SELECT definition = (SELECT definition FROM _rowvioli.runs WHERE "table" = r."table"
                                                     AND status = 'ok' ORDER BY run DESC LIMIT 1)
                               FROM _rowvioli.runs r WHERE run = $1""", [t["run"]])
    if same:
        return True
    if not log_columns:  # replaced as a whole and under the definition's key either way, with no history to get wrong
        return False
    defined, primary = ([renamed.get(c, c) for c in k] for k in (key, primary_key))  # the change log's names
    keys = [defined] if set(defined) == set(primary) else [defined, primary]  # one key is read once
    with long(f"reading the change log {t['name']}__log under the definition's key and the primary key, to tell which "
              "of them wrote it; raise max_seconds once, until a run has told it"):  # 0.6 s per million rows
        fits = [bool(k) and set(k) <= dict(log_columns).keys() and not sql(conn, f"""
            SELECT 1 FROM (SELECT _op, _loaded_at, lag(_op) OVER w AS before, lag(_loaded_at) OVER w AS at
                           FROM ONLY {t['log_table']} WINDOW w AS (PARTITION BY {', '.join(quote(c) for c in k)}
                                                              ORDER BY _loaded_at)) l
             WHERE at = _loaded_at OR (_op = 'I') <> (before IS NULL OR before = 'D') LIMIT 1""")
                for k in keys]
    say = written_under(t)
    if len(keys) == 1:
        if fits[0]:
            return True
        raise Exception(f"the change log {t['name']}__log was not written under ({', '.join(key)}), the key of the "
                        "definition and of the mirror's primary key, as after a primary key changed by hand before a run "
                        f"changed it, or rows of the mirror deleted by hand: {say}")
    if fits[0] != fits[1]:
        return fits[0]
    if not fits[0]:  # each comment of the two would be false (ticket 19)
        raise Exception(f"the primary key of {t['name']} is ({', '.join(primary_key)}), the definition's key is "
                        f"({', '.join(key)}), and the change log {t['name']}__log was written under neither, so a "
                        f"person changed the primary key by hand before a run changed the key: {say}")
    comment = f"COMMENT ON COLUMN {t['log_table']}._op IS "
    raise Exception(f"the primary key of {t['name']} is ({', '.join(primary_key)}), the definition's key is "
                    f"({', '.join(key)}), and nothing in the target tells which of them the change log {t['name']}__log "
                    f"was written under: say it, {comment}{literal(json.dumps([{'key': defined}]))} where a "
                    "person changed the primary key, which the next run puts back, or "
                    f"{comment}{literal(json.dumps([{'key': primary}]))} where the definition changed the key")


# decision 54: what a proof of a rename needs, strict on purpose, since a false one points a consumer's view at another
# column: at least this many rows unchanged otherwise, all equal, with at least this many distinct values
PROOF_ROWS, PROOF_VALUES = 20, 5


def proven(conn, t, mirror, staged, log_columns, renamed):
    """Decision 54: the renames the data prove besides the `renamed` ones, new name to (old name, the note with the
    numbers). A column gone from the mirror and one come that is not in the change log, of one family, compared in one
    query over the rows, joined by the key, whose other columns are unchanged; each must be the other's only proof."""
    had, types, logged = dict(mirror), dict(staged), dict(log_columns)
    gone = [n for n in had if n not in types and n in logged and n not in renamed.values()]
    come = [n for n in types if n not in had and n not in logged and n not in renamed]
    pairs = [(old, new) for old in gone for new in come if family(had[old]) == family(types[new])]
    if not pairs:
        return {}
    renamed_to = {old: new for new, old in renamed.items()}
    on = " AND ".join(f"s.{quote(k)} = m.{quote(renamed_to.get(k, k))}" for k in t["key"])
    other = [n for n in types if n in had and family(had[n]) == family(types[n])]
    unchanged = ("WHERE ROW({}) IS NOT DISTINCT FROM ROW({})".format(
        *(", ".join(f"{a}.{quote(n)}" for n in other) for a in "ms")) if other else "")
    numbers = ", ".join(f"count(*) FILTER (WHERE m.{quote(old)} IS NOT DISTINCT FROM s.{quote(new)}), "
                        f"count(DISTINCT m.{quote(old)})" for old, new in pairs)
    with long(f"comparing {' and '.join(f'{old} with {new}' for old, new in pairs)} in every row of {t['name']} to "
              "prove a rename; raise max_seconds once, until a run has proven it"):
        [(rows, *found)] = sql(conn, f"SELECT count(*), {numbers} FROM ONLY {t['mirror']} m JOIN _stage s ON {on} "
                                     f"{unchanged}")
    proofs = [(old, new, equal, values) for (old, new), equal, values in zip(pairs, found[::2], found[1::2])
              if rows >= PROOF_ROWS and equal == rows and values >= PROOF_VALUES]
    return {new: (old, f"proven by the data: {rows} rows unchanged otherwise, {equal} of them equal, {values} "
                       "distinct values") for old, new, equal, values in proofs
            if [p[0] for p in proofs].count(old) == 1 and [p[1] for p in proofs].count(new) == 1}


# decision 54: the families of types; every other type, without its modifier, is a family of its own
FAMILIES = {"smallint": "exact", "integer": "exact", "bigint": "exact", "numeric": "exact", "real": "float",
            "double precision": "float", "date": "time", "timestamp without time zone": "time"}
INTEGERS = {"smallint": 5, "integer": 10, "bigint": 19}  # the digits of the largest value


def family(type):
    base = re.sub(r"\(.*?\)", "", type)  # numeric(10,2), timestamp(3) without time zone
    return FAMILIES.get(base, base)


def wider(a, b):
    """Decision 54: the type of the family of `a` and `b` that holds the values of both."""
    if a == b:
        return a
    if family(a) in ("float", "time"):
        return {"float": "double precision", "time": "timestamp without time zone"}[family(a)]
    if family(a) != "exact":  # of a length or a precision each the larger, else the type without its modifier
        sizes = [re.search(r"\((\d+)\)", x) for x in (a, b)]
        return re.sub(r"\(\d+\)", f"({max(int(m[1]) for m in sizes)})", a) if all(sizes) else family(a)
    if a in INTEGERS and b in INTEGERS:
        return max(a, b, key=INTEGERS.get)

    def digits(type):  # before and after the point, an integer as many as its largest value; none for plain numeric
        m = re.fullmatch(r"numeric\((\d+),(\d+)\)", type)
        return (INTEGERS[type], 0) if type in INTEGERS else (int(m[1]) - int(m[2]), int(m[2])) if m else None
    if not (digits(a) and digits(b)):
        return "numeric"
    before, after = (max(x, y) for x, y in zip(digits(a), digits(b)))
    return f"numeric({before + after},{after})" if before + after <= 1000 else "numeric"


def fit(conn, t, staged, mirror, log_columns, renamed, cast):
    """Decision 54: a staged column of the family of the mirror's or the change log's column keeps that type while every
    value fits it, so that the comparison happens in the target type; where one does not, that column is widened to
    the type that holds both. A renamed column is fitted to its old one. Returns the staged columns with the types
    they are checked and published in, the widenings as (table, column under its new name, type), and the change
    log's columns among them that follow a type a person widened in the mirror, under the plan's lock. `cast`, the text
    columns check() makes the source's type in place, are widenings to it."""
    types, had = dict(staged), dict(mirror)
    renamed_to = {old: new for new, old in renamed.items()}
    # not one the source retires: that log column takes another name in this run
    followed = {n: into for n, type in log_columns if (into := had.get(n)) and into != type
                and family(into) == family(type) == family(types.get(renamed_to.get(n, n), into))
                and wider(type, into) == into}
    log_columns = [(n, followed.get(n, type)) for n, type in log_columns]
    pairs = [(table, name, into) for table, columns in ((t["mirror"], mirror), (t["log_table"], log_columns))
             for name, type in staged if (into := dict(columns).get(renamed.get(name, name), type)) != type
             and family(into) == family(type)]  # another family is a column that goes and comes, check() plans it
    # only a target that does not hold the staged type already needs the scan
    widened = [(table, name, wider(into, types[name]))
               for table, name, into in misfits(conn, [p for p in pairs if wider(p[2], types[p[1]]) != p[2]])]
    follow = [(t["log_table"], renamed_to.get(n, n), into) for n, into in followed.items()
              if (t["log_table"], renamed_to.get(n, n)) not in {w[:2] for w in widened}]
    widened += follow + [(table, n, type) for n, type in cast.items()
                         for table in (t["mirror"], t["log_table"])[:2 if log_columns else 1]]
    # the staging table is not altered: the target's type applies on insert, where it now changes no value. A column
    # back in its family takes the change log's type (cases A12)
    taken = {name: into for table, name, into in pairs + widened
             if table == t["mirror"] or renamed.get(name, name) not in had}
    return [(name, taken.get(name, type)) for name, type in staged], widened, [name for _, name, _ in follow]


# the types a text column takes in place (decision 54, item 9), without []: those whose text reads the same under any
# setting of the target, as format_type writes them. Not a date's or a time's, whose text DateStyle and TimeZone read
IN_PLACE = re.compile(r"numeric(\(\d+,-?\d+\))?|inet|cidr|macaddr8?|bit varying|time with time zone|tsvector|tsquery"
                      r"|pg_lsn|xid8|(int4|int8|num|date|ts|tstz)(multi)?range")
# but a range over dates or timestamps only where each moment of its text is ISO, which every DateStyle reads alike, a
# timestamptz's with its offset, so that TimeZone does not read it either: before 0.9.1 the text was in the source
# role's DateStyle (ticket arrays/01). What else its text may hold: brackets, quotes and backslashes of a range or array
MOMENT = {f"{over}{multi}range": moment for over, moment in {
    "date": r"\d{4,}-\d\d-\d\d( BC)?", "ts": r"\d{4,}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?( BC)?",
    "tstz": r"\d{4,}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?[+-]\d\d(:\d\d){0,2}( BC)?"}.items() for multi in ("", "multi")}


def casts(conn, table, columns, key=()):
    """The (column, type) of `columns` whose every value in `table` casts to the type unchanged, in one scan: a value a
    numeric's modifier rounds does not, nor a range's moment not in ISO (MOMENT), nor two values of a `key` column, or
    one under a unique index, that become one. Postgres 16 tells a value that does not cast without an error, whose
    message would write the value into the server log; before, it raises, and column by column finds which."""
    if not columns:
        return []
    ask = target.SERVER_VERSION >= 160000

    def unchanged(n, type):
        n, plain, over = quote(n), re.sub(r"\(.*?\)", "", type), MOMENT.get(type.removesuffix("[]"))
        valid = f"pg_input_is_valid({n}::text, {literal(type)})"
        only = f" FILTER (WHERE {valid})" if ask else ""  # the casts below of the values that cast
        return " AND ".join([f"bool_and({valid}) IS NOT FALSE" if ask else f"count({n}::{type}) = count({n})"]
                            + [f"bool_and({n}::{type} = {n}::{plain}){only} IS NOT FALSE"] * (plain != type)
                            + ([f"bool_and(regexp_replace({n}::text, '{over}|-?infinity|empty|NULL', '', "
                                r"""'g') !~ '[^][(){},"\\]') IS NOT FALSE"""] if over else [])
                            + [f"count(DISTINCT {n}::{type}){only} = count(DISTINCT {n})"] * (n in map(quote, key)))
    try:
        [row] = sql(conn, f"SELECT {', '.join(unchanged(n, type) for n, type in columns)} FROM ONLY {table}")
        return [c for c, same in zip(columns, row) if same]
    except Exception as e:  # data_exception, or a text search's syntax_error: a value that is none of it
        if not unfit(e):
            raise
        return [] if len(columns) == 1 else [c for column in columns for c in casts(conn, table, [column], key)]


def misfits(conn, columns):
    """The (table, column, type) of `columns` with a staged value that the type would change, in one scan."""
    if not columns:
        return []
    def differs(name, type):
        # a value out of the range of an integer or a numeric(p,s) asked for first, without an error, which would go
        # to the target's server log at every run until the column widened (an oid of 0.9.3's integer column)
        n, bits, m = quote(name), {"smallint": 15, "integer": 31, "bigint": 63}.get(type), \
            re.fullmatch(r"numeric\((\d+),(-?\d+)\)", type)
        fits = f"round({n}::numeric) BETWEEN {-2 ** bits} AND {2 ** bits - 1}" if bits else \
            f"({n}::numeric = 'NaN' OR abs(round({n}::numeric, {m[2]})) < 1e{int(m[1]) - int(m[2])})" if m else None
        changes = f"{n}::{type} IS DISTINCT FROM {n}"
        return f"bool_or(CASE WHEN ({fits}) IS FALSE THEN true ELSE {changes} END)" if fits else f"bool_or({changes})"
    changed = [differs(name, type) for _, name, type in columns]
    try:
        [row] = sql(conn, f"SELECT {', '.join(changed)} FROM _stage")
    except Exception as e:  # a value too large for another type raises instead; column by column finds which
        if getattr(e, "sqlstate", None) != "22003":  # numeric_value_out_of_range
            raise
        return columns if len(columns) == 1 else [c for column in columns for c in misfits(conn, [column])]
    return [c for c, changes in zip(columns, row) if changes]


# json has no equality, so a comparison of it could not run: it is staged as jsonb, and the mirror's json of before is
# compared as jsonb while it goes
JSONB = {"json": "jsonb", "json[]": "jsonb[]"}


def stage(conn, t):
    """Opens the connection, calls the connector and fills the TEMP staging table chunk by chunk. Returns the
    number of rows read."""
    connector = contract.connector(t["type"], f" on worker {t['worker']}")
    t["catalog"] = getattr(connector, "catalog", None)  # the source's own, unless the connector says otherwise
    if t["catalog"] not in (None, "data", "definition"):  # else a rule would take it for neither and act by halves
        raise Exception(f'connector "{t["type"]}" says catalog = {t["catalog"]!r}, which is neither "data" nor '
                        '"definition"; without the entry the source has a catalog of its own')
    version = getattr(connector, "driver_version", None)
    if version is not None and not (isinstance(version, str) and len(version) <= 200 and not CONTROL.search(version)):
        raise Exception(f'connector "{t["type"]}" says a driver_version that is no text of one line and at most 200 '
                        'characters, which every run records: give it a short one, such as "mylib 2.3.1", or none')
    sql(conn, "UPDATE _rowvioli.runs SET driver_version = $2, read_from = $3 WHERE run = $1",
        [t["run"], version, t["since"] and str(t["since"])])
    if t["changed_at"] and not hasattr(connector, "read_changes"):  # a setting without effect looks like one that works
        raise Exception(f'connector "{t["type"]}" cannot read what changed: take changed_at from the table, or give '
                        "the connector a read_changes (docs/connector-guide.md)")
    try:
        connection = seal.unseal(os.environ["ROWVIOLI_KEY_FILE"], t["key_id"], t["source"], t["connection"])
    except Exception as e:
        raise Exception(f"the connection of source {t['source']} cannot be decrypted on worker {t['worker']}: {e}")
    t["values"] = connection_values(connection, READABLE.get(t["type"], ()))
    connection, options = reason.Connection(connection), reason.Options(t["options"])
    options.pop("renamed", None)  # the run's, not the connector's (decision 54)
    batches = stream(connector.read_changes(connection, t["source_table"], options, t["changed_at"], t["since"])
                     if t["since"] else connector.read(connection, t["source_table"], options), t["type"])
    if batches is None:
        raise Exception("the connector delivered nothing, not even the columns")
    decimals = [f.name for f in batches.schema if pa.types.is_decimal256(f.type)]  # staged as text by whole()
    batches = whole(batches, t)

    def cut(name):  # Postgres keeps the first 63 bytes of a name, whole characters, and drops the rest (cases A20)
        return name.encode()[:63].decode(errors="ignore")
    if overlong := [n for n in batches.schema.names if cut(n) != n]:
        twins = [n for n in batches.schema.names if cut(n) == cut(overlong[0])]
        raise Exception(f"columns {' and '.join(twins)} of the source are equal in their first 63 bytes, the most "
                        "Postgres keeps of a name: give them names in the source that differ there" if twins[1:] else
                        f"column {overlong[0]} of the source is longer than 63 bytes, the most Postgres keeps of a name: "
                        "give it a shorter name in the source")
    t["own_types"] = {f.name for f in batches.schema if contract.OWN_TYPE.items() <= (f.metadata or {}).items()}
    typed = {f.name: f.metadata[contract.TYPE].decode(errors="replace") for f in batches.schema
             if contract.TYPE in (f.metadata or {})}
    known = {type for type in set(typed.values()) if TYPED.fullmatch(type) and regtype(conn, type)}
    compared = {type for type in known if comparable(conn, type)}
    [(mark, true)] = contract.INFINITY.items()
    marked = [f.name for f in batches.schema if (f.metadata or {}).get(mark) == true]
    infinite = set()
    for f in batches.schema:  # a type's text reaches SQL only as the name of a type of the target
        if f.name in typed and not (typed[f.name] in known and pa.types.is_string(f.type)):
            raise Exception(f'connector "{t["type"]}" gives column {f.name} the rowvioli:type '
                            f"{json.dumps(typed[f.name])}, which the contract does not allow: the name of a type of "
                            'the target, such as "numeric(10,2)" or "inet[]", for a column of text')
        if f.name in typed and typed[f.name] not in compared:  # it loaded once, and every later run failed
            raise Exception(f'connector "{t["type"]}" gives column {f.name} the rowvioli:type '
                            f"{json.dumps(typed[f.name])}, a type without an equality, which a run needs to compare "
                            "the rows: name one that has it, such as jsonb for json, or text")
        if (said := (f.metadata or {}).get(mark)) not in (None, true, b"false"):  # else taken for false
            raise Exception(f'connector "{t["type"]}" marks column {f.name} with rowvioli:infinity = '
                            f'{json.dumps(said.decode(errors="replace"))}, which the contract does not allow: "true", '
                            'or "false" for none')
        if f.name in marked and not pa.types.is_timestamp(f.type):
            raise Exception(f'connector "{t["type"]}" marks column {f.name} with rowvioli:infinity, which the contract '
                            "allows for a timestamp only")

    def noted(b):  # the columns that hold the placeholder for infinity, which the run sets back once
        infinite.update(n for n in marked if pc.any(pc.equal(b.column(n).view(pa.int64()), 2**63 - 1)).as_py())
        return b
    if marked:
        batches = pa.RecordBatchReader.from_batches(batches.schema, map(noted, batches))
    if (gone := [k for k in t["key"] or [] if k not in batches.schema.names]):
        raise Exception(f"table {t['source_table']} has no column {', '.join(gone)}, which the key names: give the "
                        "table a key of the columns it has: " + ", ".join(batches.schema.names))
    with conn.cursor() as c:
        # the driver creates every decimal as numeric; Arrow's decimal128 keeps its precision and scale (decision 49).
        # A scale below 0 or above the precision needs Postgres 15 in the target: such a column stays numeric.
        exact = {f.name: f"numeric({f.type.precision}, {f.type.scale})" for f in batches.schema
                 if pa.types.is_decimal128(f.type) and 0 <= f.type.scale <= f.type.precision}
        # a reader without batches: Arrow cannot make an empty array of a list of an extension type
        empty = pa.RecordBatchReader.from_batches(batches.schema, [])
        c.adbc_ingest("_driver" if exact else "_stage", empty, mode="create", temporary=True)
        if exact:  # a table made AS SELECT takes milliseconds, an ALTER of 300 columns seconds
            sql(conn, "CREATE TEMP TABLE _stage AS SELECT " + ", ".join(
                f"{quote(n)}::{exact[n]} AS {quote(n)}" if n in exact else quote(n) for n in batches.schema.names)
                + " FROM _driver")
            sql(conn, "DROP TABLE _driver")
        raised = []
        try:
            rows_read = aside(c, without_nul(batches, raised))
        except Exception as e:  # the driver gives what the connector raised in its stream as its own error, wrapped
            if raised:
                raise raised[0] from None
            t["step"] = "staging the rows"  # the target refused them, not the source
            # a value its column's type cannot hold (a timestamp before 4713 BC): Postgres names the column, no value
            at = re.fullmatch(r"COPY _stage, line \d+, column (.+)", dict(getattr(e, "details", None) or []).get(
                b"PG_DIAG_CONTEXT", b"").decode(errors="replace"))
            if (getattr(e, "sqlstate", None) or "").startswith("22") and at and \
                    at[1] in (types := dict(sql(conn, COLUMNS, ["pg_temp._stage"]))):
                raise Exception(f"{t['source_table']}: column {at[1]} has a value its type in the target, "
                                f"{types[at[1]]}, cannot hold (SQLSTATE {e.sqlstate}); cast it in a view of the source "
                                "or change it there") from None
            raise
    # zero rows protect a mirror that has rows; a first load or an empty mirror publishes them
    if rows_read == 0 and not t["since"] and t["max_delete_share"] < 1 and sql(conn, "SELECT to_regclass($1)", [t["mirror"]])[0][0] and \
            sql(conn, f"SELECT 1 FROM ONLY {t['mirror']} LIMIT 1"):
        raise Exception("the source delivered zero rows; max_delete_share = 1.0 allows an empty table")
    # the driver writes Arrow's json only as json; a decimal256's text becomes numeric without the trailing zeros, as
    # the driver writes the decimal; a text the connector types becomes that type. One ALTER, so _stage is rewritten
    # once
    staged = sql(conn, COLUMNS, ["pg_temp._stage"])
    altered = [f"ALTER {quote(n)} TYPE {JSONB[type]} USING {quote(n)}::{JSONB[type]}"
               for n, type in staged if type in JSONB] + \
        [f"ALTER {quote(n)} TYPE numeric USING trim_scale({quote(n)}::numeric)" for n in decimals] + \
        [f"ALTER {quote(n)} TYPE {type} USING {quote(n)}::{type}" for n, type in typed.items()]
    t["step"] = "staging the rows"  # the target casts, not the source
    if altered:
        cast_staged(conn, t, altered, typed)
    if infinite:  # typed literals: the target's DateStyle and TimeZone cannot change them
        literal = {n: f"{type} '294247-01-10 04:00:54.775807+00'" for n, type in staged if n in infinite}
        sql(conn, "UPDATE _stage SET " + ", ".join(
            f"{quote(n)} = CASE WHEN {quote(n)} = {v} THEN 'infinity' ELSE {quote(n)} END" for n, v in literal.items())
            + " WHERE " + " OR ".join(f"{quote(n)} = {v}" for n, v in literal.items()))
    return rows_read


# the text of a type a connector names (contract.TYPE): a name and an optional []; a modifier only for numeric, since
# another's cast cuts or rounds without an error (varchar(5), bit(3), timestamp(0))
TYPED = re.compile(r"(numeric\(\d+(, ?-?\d+)?\)|[A-Za-z_][A-Za-z0-9_ ]*)(\[\])?", re.IGNORECASE)


def regtype(conn, type):
    """Whether the target knows the type `type` names."""
    try:
        return sql(conn, "SELECT to_regtype($1) IS NOT NULL", [type])[0][0]
    except Exception as e:  # a modifier the type does not take, such as varchar(0)
        if not getattr(e, "sqlstate", None):
            raise
        return False


def unfit(e):
    """Whether Postgres refused a value for its type: class 22, and a cast to tsquery's 42601, to tsvector's 54000 (a
    word too long), to regclass's 42602 and 42P01. Not a cancel, a timeout or a lost connection, which say nothing of
    a value."""
    state = getattr(e, "sqlstate", None) or ""
    return state.startswith("22") or state in ("42601", "54000", "42602", "42P01")


def cast_staged(conn, t, altered, typed):
    """The staging table's columns `altered` in one ALTER, so it is rewritten once. Where a value of a column the
    connector types does not cast, Postgres names no column and its message may hold the value, which goes to the
    target's server log too: from Postgres 16 every typed column is asked first, in one scan, so that nothing raises;
    before, each is probed after the ALTER failed, and the first that fails is named. Not asked of the `postgres`
    connector, whose text is the source's own output of the type under pinned settings: a scan of every run for a
    failure it practically cannot have, which the probe names all the same."""
    def refused(n, type, state=""):
        return Exception(f"{t['source_table']}: column {n} has a value that the target does not cast to {type}, the "
                         f"type the connector gives it{state}; cast it to text in a view of the source")
    if typed and t["type"] != "postgres" and target.SERVER_VERSION >= 160000:
        valid = sql(conn, "SELECT " + ", ".join(f"bool_and(pg_input_is_valid({quote(n)}::text, {literal(type)})) "
                                                "IS NOT FALSE" for n, type in typed.items()) + " FROM _stage")[0]
        if bad := [(n, type) for (n, type), fits in zip(typed.items(), valid) if not fits]:
            raise refused(*bad[0])
    try:
        sql(conn, "ALTER TABLE _stage " + ", ".join(altered))
    except Exception as e:
        if not unfit(e):
            raise
        for n, type in typed.items():
            try:
                sql(conn, f"SELECT count({quote(n)}::{type}) FROM _stage")
            except Exception as e:
                if not unfit(e):
                    raise
                raise refused(n, type, f" (SQLSTATE {getattr(e, 'sqlstate', None)})") from None
        raise


def comparable(conn, type):
    """Whether the target compares values of the type `type`, as the diff does, and groups them, as it does for a table
    without a key."""
    try:
        sql(conn, f"SELECT bool_and(x = x) FROM (SELECT NULL::{type} AS x) s GROUP BY x")
        return True
    except Exception as e:
        if getattr(e, "sqlstate", None) != "42883":  # undefined_function: no equality operator
            raise
        return False


def whole(batches, t):
    """The values as the driver writes them whole, or the run fails naming the column. The driver writes a uint64 as
    bigint and wraps one above 2**63 - 1 to a negative number: as decimal128(20, 0) it is staged as numeric(20,0), and a
    mirror's bigint stays while it fits. It cuts a time finer than a microsecond, the finest Postgres holds. It writes
    a decimal256 a hundred times slower than its text, so that goes as text, and stage() makes it numeric."""
    # shortcut: top-level columns only, a decimal256 in a list or struct goes the driver's slow way, and not an
    # interval's nanoseconds; upgrade when a source delivers one
    def kept(type):
        if pa.types.is_uint64(type):
            return pa.decimal128(20, 0)
        if pa.types.is_decimal256(type):
            return pa.string()
        if getattr(type, "unit", None) != "ns":
            return type
        return pa.timestamp("us", type.tz) if pa.types.is_timestamp(type) else \
            pa.time64("us") if pa.types.is_time64(type) else pa.duration("us")
    schema = pa.schema([f.with_type(kept(f.type)) for f in batches.schema], metadata=batches.schema.metadata)
    if schema.equals(batches.schema):
        return batches

    def cast(column, field):
        try:
            return column.cast(field.type)  # a safe cast: a time it would cut raises
        except pa.ArrowInvalid:
            pin = "time" if pa.types.is_time(field.type) else \
                "timestamptz" if getattr(field.type, "tz", None) else "timestamp"  # a file brings no duration
            raise Exception(f"{t['source_table']}: column {field.name} has a time finer than a microsecond, which the "
                            "target does not hold; " + (f'columns = {{ {field.name} = "{pin}" }} reads it rounded to '
                                                        "microseconds" if t["type"] == "file" else
                                                        "cut it to microseconds in a view of the source")) from None
    return pa.RecordBatchReader.from_batches(schema, (pa.record_batch(
        [cast(c, f) for c, f in zip(b.columns, schema)], schema=schema) for b in batches))


def aside(c, batches):
    """The driver's ingest of `batches` into _stage in a thread of its own, so that reading the source and writing the
    target overlap; returns its rows or raises what it raised. The source stays read here, in the main thread: a
    connector may use a library bound to its thread (sqlite3), and SIGINT cancels the source's statement only here.
    What ends the reading here, the connector's exception or SIGINT, is raised in the ingest's stream, as when the
    driver read it itself, so that the driver ends the COPY before the connection is used again."""
    handed, out = queue.Queue(2), []

    def pulled():
        while (b := handed.get()) is not None:
            if isinstance(b, BaseException):
                raise b
            yield b

    def ingest():
        try:
            out.append(c.adbc_ingest("_stage", pa.RecordBatchReader.from_batches(batches.schema, pulled()),
                                     mode="append", temporary=True))
        except BaseException as e:
            out.append(e)

    def hand(item):  # False once the ingest has ended, which then takes nothing more from the queue
        while thread.is_alive():
            with contextlib.suppress(queue.Full):
                return handed.put(item, timeout=0.1) or True
        return False
    thread, end, read = threading.Thread(target=ingest, daemon=True), None, False
    while True:  # nothing leaves while the ingest writes on the connection that fail() uses next
        try:
            if not read:
                read = True
                thread.start()
                for b in batches:
                    if not hand(b):  # the target refused a row, or its connection is lost
                        break
            elif isinstance(end, KeyboardInterrupt) and thread.is_alive():
                with contextlib.suppress(Exception):  # outside the main thread the driver cancels nothing on SIGINT
                    c.adbc_cancel()
            hand(end)  # None at the end, else what ended the reading, which the ingest raises in its stream
            if thread.ident:  # started
                thread.join()
            break
        except BaseException as e:  # SIGINT too, raised once the ingest has ended (normally, if it had its end)
            end = e
    if out and isinstance(out[0], BaseException):
        raise out[0]
    if end is not None:
        raise end
    return out[0]


def without_nul(batches, raised):
    """Postgres text cannot hold 0x00, so there is no faithful way to keep it: it is removed (decision 51). What the
    connector raises while its batches are read goes to `raised` too."""
    # shortcut: only top-level string columns, a NUL inside a list or struct still fails the run, upgrade when a
    # source needs it
    text = [i for i, f in enumerate(batches.schema) if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]

    def clean():
        try:
            for b in batches:
                for i in text:
                    b = b.set_column(i, batches.schema.field(i), pc.replace_substring(b.column(i), "\x00", ""))
                yield b
        except Exception as e:
            raised.append(e)
            raise
    return pa.RecordBatchReader.from_batches(batches.schema, clean())


def stream(batches, connector_type):
    """The driver's ingest needs the schema before the first batch; a connector may return any iterator. None for
    one without a batch. What is no record batch, or one of another schema than the first, fails naming the
    `connector_type`, instead of Arrow's words (ticket 17)."""
    if isinstance(batches, pa.RecordBatchReader):
        return batches
    batches = iter(batches)
    first = next(batches, None)
    if first is None:
        return None
    if not isinstance(first, pa.RecordBatch):
        raise odd(first, connector_type)

    def checked():
        for b in itertools.chain([first], batches):
            if not isinstance(b, pa.RecordBatch) or not b.schema.equals(first.schema):
                raise odd(b, connector_type)
            yield b
    return pa.RecordBatchReader.from_batches(first.schema, checked())


def odd(batch, connector_type):
    what = "a batch of another schema than its first" if isinstance(batch, pa.RecordBatch) else \
        f"a {type(batch).__name__}, not an Arrow record batch"
    return Exception(f'connector "{connector_type}" delivered {what}, which the contract does not allow')


def spare(columns, *wanted):
    """The helper names of a statement, each as wanted unless a column has it: then underscores are added."""
    taken = {c for c, _ in columns}
    return [w + "_" * next(i for i in range(len(taken) + 1) if w + "_" * i not in taken) for w in wanted]


def diff(conn, t, staged, mirror, plan):
    """Step 5, by the plan (decision 54): the rows that differ into the TEMP table _diff (docs/target.md "Comparing in
    the target"), over the columns of staging table and mirror together, every column list by name. Returns the
    counts."""
    had, staging = dict(mirror), dict(staged)
    # the mirror's column each reads: one that went under the change log's name for it, a retired one under its new
    # name and never compared with its successor, a renamed one under its old name
    read = {c: c for c in had if c not in plan["gone"]} | {plan["retired"].get(c, c): c for c in plan["gone"]} \
        | plan["renamed"]
    columns = staged + [(plan["retired"].get(c, c), JSONB.get(had[c], had[c])) for c in plan["gone"]]
    # a new column is null in the mirror once added, and one that went is null in the source, so a row differs only
    # if the other side has a value there
    s = ", ".join(f"s.{quote(c)}" if c in staging else f"NULL::{type}" for c, type in columns)
    # a text column the plan makes the source's type is compared in it, as json is as jsonb
    m = ", ".join(f"m.{quote(read[c])}" + (f"::{type}" if had[read[c]] in JSONB or c in plan["cast"] else "")
                  if c in read else f"NULL::{type}" for c, type in columns)
    names = ", ".join(quote(c) for c, _ in columns)
    if not t["key"]:  # the whole row is the key: the copies of every row on each side, and where the mirror's lie
        n, ctids, side, ctid = spare(columns, "_n", "_ctids", "_side", "_ctid")
        sql(conn, f"""CREATE TEMP TABLE _diff AS
            SELECT {names}, sum({side}) AS {n}, array_agg({ctid}) FILTER (WHERE {side} < 0) AS {ctids}
              FROM (SELECT {s}, 1, NULL::tid FROM _stage s
                    UNION ALL SELECT {m}, -1, ctid FROM ONLY {t['mirror']} m) b ({names}, {side}, {ctid})
             GROUP BY {names} HAVING sum({side}) <> 0""")
        [(inserted, deleted)] = sql(conn, f"SELECT coalesce(sum({n}) FILTER (WHERE {n} > 0), 0), "
                                          f"coalesce(-sum({n}) FILTER (WHERE {n} < 0), 0) FROM _diff")
        return {"inserted": int(inserted), "updated": 0, "deleted": int(deleted)}
    first = quote(read.get(t["key"][0], t["key"][0]))
    on = " AND ".join(f"s.{quote(k)} = m.{quote(read.get(k, k))}" + (f"::{staging[k]}" if k in plan["cast"] else "")
                      for k in t["key"])
    if plan["key"].get("by") == "definition":  # under another key: every old row goes, every new comes
        sql(conn, f"CREATE TEMP TABLE _diff (_op, {names}) AS "
                  f"SELECT 'D'::text, {m} FROM ONLY {t['mirror']} m UNION ALL SELECT 'I'::text, {s} FROM _stage s")
    else:
        # of a read of what changed, a row that is not there says nothing about its deletion
        gone = "" if t["since"] else f"""SELECT 'D'::text AS _op, {m} FROM ONLY {t['mirror']} m
             WHERE NOT EXISTS (SELECT FROM _stage s WHERE {on}) UNION ALL """
        sql(conn, f"""CREATE TEMP TABLE _diff (_op, {names}) AS
            {gone}SELECT CASE WHEN m.{first} IS NULL THEN 'I' ELSE 'U' END, {s}
              FROM _stage s LEFT JOIN ONLY {t['mirror']} m ON {on}
             WHERE m.{first} IS NULL OR ROW({s}) IS DISTINCT FROM ROW({m})""")
    counts = dict(sql(conn, "SELECT _op, count(*) FROM _diff GROUP BY _op"))
    return {"inserted": counts.get("I", 0), "updated": counts.get("U", 0), "deleted": counts.get("D", 0)}


def publish(conn, t, staged, delivered, mirror, log_columns, rows_read, counts, plan):
    """Step 6, one transaction in the order of decision 54: the plan, new columns, mirror, change log and its view,
    the columns table, loaded_at, attempts and the run's row. Raises, so nothing is published, when the table's row
    no longer gives it this target name."""
    names = ", ".join(quote(c) for c, _ in staged)
    mirrors, diffs = (", ".join(f"{a}.{quote(c)}" for c, _ in staged) for a in "md")
    logged = ", ".join(quote(c) for c in [*dict(staged), *(plan["retired"].get(c, c) for c in plan["gone"])])
    new = not mirror
    moved = plan["moved"]
    if new:
        # in a transaction of its own under a lock on its name, because two first runs of a source race on
        # IF NOT EXISTS; the one-number lock never counts as a table lock
        sql(conn, f"SELECT {UNBOUNDED}, pg_advisory_lock(hashtext($1))", [t["schema"]])
        if not sql(conn, "SELECT 1 FROM pg_namespace WHERE nspname = $1", [t["schema"]]):  # else no CREATE right needed
            sql(conn, f"CREATE SCHEMA IF NOT EXISTS {quote(t['schema'])}")
        sql(conn, "SELECT pg_advisory_unlock(hashtext($1))", [t["schema"]])
    changes, view = {}, None
    added = not new and dict(staged).keys() - {moved.get(n, n) for n, _ in mirror}
    # the change log's columns following a person's widening of the mirror's leave the mirror's as they are, and so
    # does another key, unless the mirror's key index is attached to one of the parent's
    columns = added or any(v for k, v in plan.items() if k not in ("closed", "widen", "followed", "key")) or any(
        into == t["mirror"] for into, *_ in plan["widen"])
    if (columns or plan["key"]) and (parent := sql(
            conn, "SELECT inhparent::regclass::text, EXISTS (SELECT FROM pg_index i JOIN pg_inherits h ON h.inhrelid = "
                  "i.indexrelid WHERE i.indrelid = $1::regclass AND i.indisprimary) FROM pg_inherits JOIN pg_class ON "
                  "oid = inhrelid WHERE inhrelid = $1::regclass AND relispartition", [t["mirror"]])) and (
            columns or parent[0][1]):  # Postgres refuses each change but on the parent
        raise Exception(f"{t['name']} is a partition of {parent[0][0]}, which gives it its columns and its key, and "
                        f"this run would change them: detach it, and the next run goes on: ALTER TABLE {parent[0][0]} "
                        f"DETACH PARTITION {t['mirror']}")
    if any(v for k, v in plan.items() if k != "closed"):  # anything but added columns and closed ones, rows alone
        lock(conn, t)
        changes, view = carry_out(conn, t, plan)
    elif added:
        # added columns alone: mirror, change log and history view are altered one after the other, so a run that waited
        # for one while holding another could deadlock with a consumer reading them (story 43)
        lock(conn, t)
    else:
        sql(conn, "BEGIN")
    if t["long"]:  # the rows of the mirror and the change log, under the lock that load() named
        say(long=t["long"])
    # a statement goes to the mirror or the change log only with rows, with a key and without, so that a consumer's
    # statement trigger fires for a change alone (docs/target.md)
    differs = sum(counts.values()) if counts else 0  # the rows of _diff, each a row of the change log
    logs = log_columns
    if t.get("taken") and differs and t["key"] and t["log"]:  # decision 54, item 11: before the mirror's rows change,
        # at the claim's moment, which the source's rows are of; before this transaction's, also under a clock set back
        begin_log(conn, t, names, "(SELECT least(attempted_at, now() - interval '1 microsecond') FROM _rowvioli.tables "
                                  f"WHERE id = {int(t['id'])})")
        logs = sql(conn, COLUMNS, [t["log_table"]])
        if counts["deleted"] or counts["updated"]:  # said in the record of its first column
            t["found"] = ("taken over: the rows this run found in the table begin the change log, before the rows of "
                          "this run that deleted or changed them")
    if new:  # created inside publishing, so a mirror never exists empty
        sql(conn, f"CREATE TABLE {t['mirror']} (LIKE _stage)")
    else:
        add_columns(conn, t["mirror"], staged, [(moved.get(n, n), type) for n, type in mirror if n not in plan["gone"]])
    if t["key"] and not new and plan["key"].get("by") != "definition":
        on = " AND ".join(f"d.{quote(k)} = m.{quote(k)}" for k in t["key"])
        # a row that differs only in a column that went keeps its place in the mirror (story 5)
        kept = f" AND ROW({diffs}) IS DISTINCT FROM ROW({mirrors})" if plan["gone"] else ""
        deleted = rowcount(conn, f"DELETE FROM ONLY {t['mirror']} m USING _diff d WHERE d._op = 'D' AND {on}") \
            if counts["deleted"] else 0
        # an update in place: as a delete and an insert, a consumer's foreign key onto the mirror refused it, or
        # cascaded the delete to its rows (ticket 17)
        values = ", ".join(f"{quote(c)} = d.{quote(c)}" for c, _ in staged)
        updated = rowcount(conn, f"UPDATE ONLY {t['mirror']} m SET {values} FROM _diff d WHERE d._op = 'U' AND {on}"
                                 f"{kept}") if counts["updated"] else 0
        # with the row of a U a person deleted while the run compared, which the change log keeps (ticket 18), in a
        # branch of its own, which Postgres joins as a whole (an OR probed the mirror once per U). Unless every U
        # updated its row, one at most under the primary key, which this transaction then holds until COMMIT
        lost = "" if not counts["updated"] or not kept and not plan["key"] and updated == counts["updated"] else \
            f" UNION ALL SELECT {names} FROM _diff d WHERE _op = 'U' AND NOT EXISTS (SELECT FROM ONLY {t['mirror']} " \
            f"m WHERE {on})"
        inserted = rowcount(conn, f"INSERT INTO {t['mirror']} ({names}) SELECT {names} FROM _diff d WHERE _op = 'I'"
                                  f"{lost}") if counts["inserted"] or lost else 0
        # fewer rows than the diff's: a row a person deleted while the run compared, a U that differs only in a column
        # that went, or a consumer's trigger that kept it, which the diff's rows the mirror does not show tell
        if deleted < counts["deleted"] or updated + inserted < counts["updated"] + counts["inserted"]:
            first = quote(t["key"][0])
            # a row this run wrote is its, whatever a trigger made of its values: its xmin is the run's transaction
            # or a subtransaction of it (a trigger's EXCEPTION block), both no older than the transaction's id, so
            # age() <= 0. So is a row another transaction committed since, or a frozen one of 2^31 transactions ago:
            # taken for the run's, it misses a stop, never makes one
            missed = dict(sql(conn, f"""SELECT d._op, count(*) FROM _diff d LEFT JOIN ONLY {t['mirror']} m ON {on}
                                         WHERE CASE d._op WHEN 'D' THEN m.{first} IS NOT NULL
                                                          WHEN 'I' THEN m.{first} IS NULL
                                               ELSE m.{first} IS NULL OR age(m.xmin) > 0
                                                    AND ROW({diffs}) IS DISTINCT FROM ROW({mirrors}) END
                                         GROUP BY 1"""))
            held(conn, t, [("deleted", missed.get("D"), counts["deleted"]),
                           ("updated", missed.get("U"), counts["updated"]),
                     ("inserted", missed.get("I"), counts["inserted"])])
        # the counts are the mirror's: a U only the change log gets, for a column that went, updates no row of it
        counts = {**counts, "updated": updated + inserted - counts["inserted"]}
    elif not t["key"] and counts:  # the copies the diff named, each by its place in the mirror, checked by its values
        n, ctids, ctid, i = spare(staged, "_n", "_ctids", "_ctid", "_i")
        deleted = 0
        if counts["deleted"]:
            # a Tid Scan per copy: else the planner reads the whole mirror for a few rows, or once per row under a
            # database's large random_page_cost (the session has enable_tidscan and enable_nestloop on, target)
            for setting in ("enable_hashjoin = off", "enable_mergejoin = off", "random_page_cost = 4"):
                sql(conn, f"SET LOCAL {setting}")
            copies = f"""(SELECT {names}, unnest({ctids}[1:(-{n})::int]) AS {ctid} FROM _diff WHERE {n} < 0) d
                 WHERE m.ctid = d.{ctid} AND ROW({mirrors}) IS NOT DISTINCT FROM ROW({diffs})"""
            deleted = rowcount(conn, f"DELETE FROM ONLY {t['mirror']} m USING {copies}")
            # the insert, a consumer's trigger and the deferred checks plan as ever: with the session's pins (target),
            # which RESET would leave for the database's, and with the database's random_page_cost, a tuning
            sql(conn, "SET LOCAL enable_hashjoin = on")
            sql(conn, "SET LOCAL enable_mergejoin = on")
            sql(conn, "RESET random_page_cost")
        if deleted != counts["deleted"]:  # the copies still there a consumer's trigger kept
            held(conn, t, [("deleted", sql(conn, f"SELECT count(*) FROM ONLY {t['mirror']} m, {copies}")[0][0],
                      counts["deleted"])])
            raise Exception(f"the mirror of {t['name']} was changed or rewritten while this run compared; nothing "
                            "was published, the next run compares again")
        inserted = rowcount(conn, f"INSERT INTO {t['mirror']} ({names}) SELECT {names} FROM _diff, generate_series("
                                  f"1, {n}) AS _g({i}) WHERE {n} > 0") if counts["inserted"] else 0
        held(conn, t, [("inserted", counts["inserted"] - inserted, counts["inserted"])])
    else:  # replaced as a whole (decision 54): a first run, a widened column, more than half gone without a key, or
        # under another key
        deleted = 0 if new else rowcount(conn, f"DELETE FROM ONLY {t['mirror']}")
        # fewer than load() counted: a trigger kept those still there. shortcut: a row a person adds between the
        # delete and the count is counted as kept; a data-modifying WITH, one snapshot, refuses a DO ALSO rule
        if not new and deleted < t["before"]:
            held(conn, t, [("deleted", sql(conn, f"SELECT count(*) FROM ONLY {t['mirror']}")[0][0], t["before"])])
        counts = {"inserted": rowcount(conn, f"INSERT INTO {t['mirror']} ({names}) SELECT {names} FROM _stage")
                  if rows_read else 0, "updated": 0, "deleted": deleted}
        held(conn, t, [("inserted", rows_read - counts["inserted"], rows_read)])
    # once the old rows are gone, which may hold the new key twice; a new mirror's after its rows, which is faster
    if t["key"] and (new or plan["key"]):
        primary = ", ".join(quote(k) for k in t["key"])
        try:
            sql(conn, f"ALTER TABLE {t['mirror']} ADD PRIMARY KEY ({primary})")
        except Exception as e:  # unique_violation: only rows kept, a primary key put back, can hold one value twice
            if getattr(e, "sqlstate", None) != "23505":
                raise
            raise Exception(f"the mirror {t['name']} holds rows of one value of its key ({primary}) more than once, "
                            "which rowvioli did not write, added while its primary key was changed by hand: delete "
                            f"the copies, and the next run puts the primary key back: DELETE FROM {t['mirror']} m "
                            f"USING {t['mirror']} o WHERE ({', '.join(f'm.{pasted(k)}' for k in t['key'])}) = "
                            f"({', '.join(f'o.{pasted(k)}' for k in t['key'])}) AND m.ctid > o.ctid") from None
    if t["key"] and t["log"]:  # the change log's columns under the names the plan gave them
        write_log(conn, t, staged, [(moved.get(n, n), type) for n, type in logs], logged, differs,
                  [moved.get(n, n) for n in plan.get("closed", [])], view)
        prune(conn, t)
    if t["long"]:
        say(long=None)
    record_columns(conn, t, delivered, mirror, log_columns, changes)
    # the table lock guards the table, not its name, which an apply may have given to another table meanwhile
    # (decision 53). Last, so the row lock that holds off an apply until COMMIT is taken after every wait on a mirror.
    # The rows are as of the claim, which precedes the read; the usual run time halves the weight of each older run and
    # ends now, not at the start of this transaction, so that it counts the publish and a wait for a consumer's lock;
    # never below zero, as a clock set back since the claim would make it, which makes the table due late. A whole read
    # of a table that reads what changed is not its usual run: the next read of changes would be due at once for good
    if not (claimed := sql(conn, """UPDATE _rowvioli.tables SET loaded_at = now(), attempts = 0, read_at = attempted_at,
                                           whole_at = CASE WHEN $4 THEN attempted_at ELSE whole_at END,
                                           usual_run = CASE WHEN $4 AND $5 THEN usual_run ELSE
                                               (greatest(coalesce(usual_run, clock_timestamp() - attempted_at),
                                                         interval '0')
                                                + greatest(clock_timestamp() - attempted_at, interval '0')) / 2 END
                                     WHERE id = $1 AND enabled AND target_schema = $2 AND target_table = $3
                                 RETURNING (options -> 'renamed')::text""", [t["id"], t["schema"], t["table"], not t["since"],
                                                                   bool(t["changed_at"])])):
        [(name, enabled)] = sql(conn, "SELECT target_schema || '.' || target_table, enabled FROM _rowvioli.tables"
                                      " WHERE id = $1", [t["id"]])
        raise Exception(f"the target name changed to {name} while this run loaded {t['name']}; nothing was published, "
                        f"the next run loads {name}" if enabled else
                        f"the table left the definition while this run loaded {t['name']}; nothing was published")
    # decision 54: a rename stated since the claim that would act could act no more after this run, which adds the new
    # column (and lets the old one go, or fills it empty for a file)
    if lost := [f"{old} to {new}" for new, old in acting(json.loads(claimed[0][0] or "null"), dict(mirror),
                                                          dict(delivered), dict(log_columns)).items()
                if plan["renamed"].get(new) != old]:
        raise Exception(f"the definition renames column {' and '.join(lost)} since this run claimed {t['name']}; "
                        "nothing was published, the next run renames it")
    sql(conn, """UPDATE _rowvioli.runs SET status = 'ok', finished_at = clock_timestamp(), rows_read = $2,
                        inserted = $3, updated = $4, deleted = $5 WHERE run = $1""",
        [t["run"], rows_read, counts["inserted"], counts["updated"], counts["deleted"]])
    sql(conn, "SELECT pg_notify('rowvioli_published', json_build_object('schema', $1::text, 'table', $2::text,"
              " 'run', $3::bigint, 'inserted', $4::bigint, 'updated', $5::bigint, 'deleted', $6::bigint)::text)",
        [t["schema"], t["table"], t["run"], counts["inserted"], counts["updated"], counts["deleted"]])
    sql(conn, "COMMIT")
    return {"status": "ok", **counts}


# the mirror $1, its change log $2 and its history view $3 whose owner the worker's role is no member of, in this order:
# kind, schema, name, owner, the role, and whether it is a table the role lacks a right on that a run of rows needs
# (UPDATE on the mirror with a key $4)
OTHERS = """
    SELECT CASE c.relkind WHEN 'v' THEN 'VIEW' ELSE 'TABLE' END, n.nspname::text, c.relname::text,
           c.relowner::regrole::text, current_user::text,
           c.relkind <> 'v' AND NOT (has_table_privilege(c.oid, 'SELECT') AND has_table_privilege(c.oid, 'INSERT')
                                     AND (c.oid <> to_regclass($1) OR has_table_privilege(c.oid, 'DELETE')
                                          AND (NOT $4 OR has_table_privilege(c.oid, 'UPDATE'))))
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.oid IN (to_regclass($1), to_regclass($2), to_regclass($3)) AND NOT pg_has_role(c.relowner, 'MEMBER')
     ORDER BY c.oid = to_regclass($3), c.oid = to_regclass($2)"""


def owned(conn, t, change):
    """Stops where the worker's role is no member of the owner of the mirror or its change log and the run needs the
    owner's rights: to `change` their columns, or a right on them that writing rows needs. Before the first statement
    that would fail with Postgres's "permission denied", which names no owner."""
    others = sql(conn, OTHERS, [t["mirror"], t["log_table"], t["history"] if t["key"] and t["log"] else None,
                                bool(t["key"])])
    if any(kind == "TABLE" and (change or lacks) for kind, *_, lacks in others):
        names, me = [f"{schema}.{name}" for _, schema, name, *_ in others], others[0][4]
        raise Exception(f"{' and '.join([', '.join(names[:-1]), names[-1]] if names[1:] else names)} "
                        f"{'belong' if names[1:] else 'belongs'} to "
                        f"{' and '.join(dict.fromkeys(owner for *_, owner, _, _ in others))}, whose member the "
                        f"worker's role {me} is not, and a run needs the rights of {'their' if names[1:] else 'its'} "
                        "owner: the mirror, its change "
                        "log and its history view must belong to the worker's role, or to one it is a member of: "
                        + "; ".join(f"ALTER {kind} {quote(schema)}.{quote(name)} OWNER TO {pasted(me)}"
                                    for kind, schema, name, *_ in others))


def lock(conn, t):
    """Decision 54: opens the publishing transaction holding mirror, change log and history view, taken in one
    statement that does not wait and tried again for up to ten seconds. A run that waited for one while holding
    another could deadlock with a consumer who reads them in another order (story 43). Every later wait for a lock in
    the transaction ends after 50 ms, far below the second after which Postgres looks for a deadlock: the run never
    waits while it holds what blocks the readers of the mirror (a consumer's table with a foreign key to it, the
    table's row while an apply holds it)."""
    history = t["history"] if t["key"] and t["log"] else None  # else a view of that name is a person's (check)
    objects = ", ".join(n for n in (t["mirror"], t["log_table"], history)
                        if n and sql(conn, "SELECT to_regclass($1) IS NOT NULL", [n])[0][0])
    owned(conn, t, True)
    # the history view is created again, which only a member of its owner may, and given back to its owner, which
    # needs CREATE on the schema; a lock of a view takes its owner's rights on the change log (story 43, ticket 15)
    for owner, me, schema in sql(conn, """
            SELECT relowner::regrole::text, current_user::text, relnamespace::regnamespace::text FROM pg_class
             WHERE oid = to_regclass($1) AND relowner <> quote_ident(current_user)::regrole
               AND NOT (pg_has_role(relowner, 'MEMBER') AND has_schema_privilege(relowner, relnamespace, 'CREATE')
                        AND has_table_privilege(relowner, $2, 'UPDATE, DELETE, TRUNCATE'))""",
            [history, t["log_table"]]):
        raise Exception(f"the history view {t['history']} is owned by {owner}, which the run cannot keep as its owner "
                        f"when it creates the view again for a change of columns: the worker's role must be a member of "
                        f"{owner}, and {owner} needs CREATE on schema {schema} and UPDATE on the change log "
                        f"{t['log_table']}; or give it back, ALTER VIEW {t['history']} OWNER TO {pasted(me)}")
    while True:
        sql(conn, "BEGIN")
        try:
            sql(conn, f"LOCK TABLE {objects} IN ACCESS EXCLUSIVE MODE NOWAIT")
            sql(conn, "SET LOCAL lock_timeout = '50ms'")
            t["locked"] = True
            return
        except Exception as e:
            sql(conn, "ROLLBACK")
            if getattr(e, "sqlstate", None) != "55P03":  # lock_not_available
                raise
            if time.monotonic() > t["tries"]:  # since the first try (load)
                raise Exception(f"{t['name']}, its change log or its history view stayed in use for 10 s, so its "
                                "columns could not change; the next run tries again") from None
            time.sleep(0.1)


# what Postgres drops with a column without a word (decision 54): indexes, constraints, statistics, the grants on the
# column, its comment
DROPS_WITH = """
    SELECT concat_ws(', ', (SELECT string_agg(pg_describe_object(classid, objid, 0), ', ' ORDER BY objid) FROM pg_depend
                             WHERE refclassid = 'pg_class'::regclass AND refobjid = a.attrelid
                               AND refobjsubid = a.attnum AND deptype = 'a'),
                           (SELECT string_agg(format('the grant of %s to %s', privilege_type, CASE grantee WHEN 0
                                   THEN 'public' ELSE grantee::regrole::text END), ', ') FROM aclexplode(a.attacl)),
                           CASE WHEN col_description(a.attrelid, a.attnum) IS NOT NULL THEN 'its comment' END)
      FROM pg_attribute a WHERE attrelid = $1::regclass AND attname = $2"""
# of those, the guarantees a consumer gave on columns $2 (a JSON list) of table $1, as (column, object): a unique index,
# a unique, check, exclusion or foreign key constraint, also over several columns. Not the primary key, the run's own
GUARDS = """
    SELECT DISTINCT a.attname::text, pg_describe_object(d.classid, d.objid, 0) COLLATE "C"
      FROM pg_depend d JOIN pg_attribute a ON (a.attrelid, a.attnum) = (d.refobjid, d.refobjsubid)
      LEFT JOIN pg_index i ON d.classid = 'pg_class'::regclass AND i.indexrelid = d.objid
      LEFT JOIN pg_constraint c ON d.classid = 'pg_constraint'::regclass AND c.oid = d.objid
     WHERE d.refclassid = 'pg_class'::regclass AND a.attrelid = $1::regclass AND d.deptype = 'a'
       AND a.attname IN (SELECT json_array_elements_text($2::json))
       AND (i.indisunique OR c.contype IN ('u', 'c', 'x', 'f'))
     ORDER BY 2"""


# the grants on a view but its owner's, as (privilege, column or None, grantee, grant option, grantor or None for the
# owner), in the order Postgres keeps them, which gives a grantee its grant option before it passes the grant on
GRANTS = """
    SELECT a.privilege_type, c.attname::text, CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END,
           a.is_grantable, nullif(a.grantor, r.relowner)::regrole::text
      FROM pg_class r CROSS JOIN LATERAL (SELECT NULL::name AS attname, 0 AS attnum, r.relacl AS acl UNION ALL
                                          SELECT attname, attnum, attacl FROM pg_attribute WHERE attrelid = r.oid) c,
           aclexplode(c.acl) WITH ORDINALITY a WHERE r.oid = to_regclass($1) AND a.grantee <> r.relowner
     ORDER BY c.attnum, a.ordinality"""


# what a person put on a view besides grants and its options (OPTIONS), as the statements that put it there again, in
# this order: its comment, its triggers and rules with their comments, its owner; its columns' comments and defaults are
# (column, comment, default)
KEPT = """
    SELECT s FROM (
        SELECT 1, format('COMMENT ON VIEW %s IS %L', $1, obj_description(to_regclass($1), 'pg_class'))
         WHERE obj_description(to_regclass($1), 'pg_class') IS NOT NULL
        UNION ALL SELECT 2, pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid = to_regclass($1) AND NOT tgisinternal
        UNION ALL SELECT 2, pg_get_ruledef(oid) FROM pg_rewrite WHERE ev_class = to_regclass($1) AND rulename <> '_RETURN'
        UNION ALL SELECT 3, format('COMMENT ON TRIGGER %I ON %s IS %L', tgname, $1, obj_description(oid, 'pg_trigger'))
          FROM pg_trigger WHERE tgrelid = to_regclass($1) AND obj_description(oid, 'pg_trigger') IS NOT NULL
        UNION ALL SELECT 3, format('COMMENT ON RULE %I ON %s IS %L', rulename, $1, obj_description(oid, 'pg_rewrite'))
          FROM pg_rewrite WHERE ev_class = to_regclass($1) AND obj_description(oid, 'pg_rewrite') IS NOT NULL
        UNION ALL SELECT 4, format('ALTER VIEW %s OWNER TO %s', $1, relowner::regrole) FROM pg_class
         WHERE oid = to_regclass($1) AND relowner <> quote_ident(current_user)::regrole) k(n, s) ORDER BY n"""
ON_COLUMNS = """SELECT attname, col_description(attrelid, attnum), pg_get_expr(d.adbin, d.adrelid)
                  FROM pg_attribute a LEFT JOIN pg_attrdef d ON (d.adrelid, d.adnum) = (a.attrelid, a.attnum)
                 WHERE attrelid = to_regclass($1) AND attnum > 0
                   AND (col_description(attrelid, attnum) IS NOT NULL OR d.oid IS NOT NULL)"""
OPTIONS = "SELECT array_to_string(reloptions, ', ') FROM pg_class WHERE oid = to_regclass($1)"
# a rule or trigger on the view $1 that names a column this run renames, retires ($3, $4: JSON lists) or drops from the
# mirror ($2, whose dropped ones are in $4 too), of the view, of the change log $5 or of the mirror: created again from its
# text, it would name another column or none
BOUND = """
    SELECT DISTINCT format('%s %s', CASE WHEN r.oid IS NULL THEN 'trigger' ELSE 'rule' END, coalesce(r.rulename, g.tgname)),
           format('column %s of %s.%s', a.attname, n.nspname, c.relname)
      FROM pg_depend d JOIN pg_attribute a ON (a.attrelid, a.attnum) = (d.refobjid, d.refobjsubid)
      JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
      LEFT JOIN pg_rewrite r ON d.classid = 'pg_rewrite'::regclass AND r.oid = d.objid
      LEFT JOIN pg_trigger g ON d.classid = 'pg_trigger'::regclass AND g.oid = d.objid
     WHERE d.refclassid = 'pg_class'::regclass AND d.deptype = 'n' AND coalesce(r.ev_class, g.tgrelid) = to_regclass($1)
       AND r.rulename IS DISTINCT FROM '_RETURN' AND c.oid IN (to_regclass($1), to_regclass($2), to_regclass($5))
       AND a.attname IN (SELECT json_array_elements_text(CASE WHEN c.oid = to_regclass($2) THEN $4 ELSE $3 END::json))
     ORDER BY 1, 2"""


# the publications of a table's updates or deletes that need its primary key as its replica identity
PUBLISHED = """
    SELECT string_agg(format('publication %I', p.pubname), ' and ' ORDER BY p.pubname)
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      JOIN pg_publication_tables pt ON (pt.schemaname, pt.tablename) = (n.nspname, c.relname)
      JOIN pg_publication p ON p.pubname = pt.pubname
     WHERE c.oid = $1::regclass AND c.relreplident = 'd' AND (p.pubupdate OR p.pubdelete)"""


def carry_out(conn, t, plan):
    """Decision 54, under the lock: the history view goes, since Postgres alters no column a view reads (write_log
    creates it again with its options, gives its grants again, a renamed column's under its new name, and puts back
    what a person put on it), then the plan. Returns what the columns table says beyond the catalogue (decision
    54), and for write_log the history view's grants, the statements that put back what a person put on it and its
    options, or None."""
    t["blocked"], view = [], None
    if t["key"] and t["log"]:  # else a view of that name is a person's (check)
        renamed_to = {old: new for new, old in plan["renamed"].items()}
        on_columns = [(quote(plan["moved"].get(c, c)), text, default)
                      for c, text, default in sql(conn, ON_COLUMNS, [t["history"]])]
        view = ([(p, renamed_to.get(c, c), *rest) for p, c, *rest in sql(conn, GRANTS, [t["history"]])],
                [f"COMMENT ON COLUMN {t['history']}.{c} IS {literal(text)}" for c, text, _ in on_columns if text]
                + [f"ALTER VIEW {t['history']} ALTER COLUMN {c} SET DEFAULT {default}" for c, _, default in on_columns
                   if default] + [s for (s,) in sql(conn, KEPT, [t["history"]])],  # the owner last
                sql(conn, OPTIONS, [t["history"]]))
        for what, column in sql(conn, BOUND, [t["history"], t["mirror"], json.dumps(list(plan["moved"])),
                                              json.dumps([*plan["moved"], *plan["gone"]]), t["log_table"]]):
            t["blocked"].append(
                f"the history view {t['name']}__history is created again for a change of columns, but {what} on it "
                f"names {column}, which this run renames or drops, so it cannot be carried over")
        alter(conn, t, f"the columns of {t['name']} change", f"DROP VIEW IF EXISTS {t['history']}", t["history"])
    changes = {}
    logged = dict(sql(conn, COLUMNS, [t["log_table"]]))
    keys = stretches(comments(conn, t)) if logged else None  # while the columns it names have those names
    for new, old in plan["renamed"].items():  # decision 54: before the widening, which names the new column
        for table in (t["mirror"], t["log_table"]) if old in logged else (t["mirror"],):
            sql(conn, f"ALTER TABLE {table} RENAME COLUMN {quote(old)} TO {quote(new)}")
        by = "source" if new in plan["proven"] else "definition"
        changes[old], changes[new] = {"by": by}, {"was": old, "by": by, "note": plan["proven"].get(new)}
    for old, new in plan["retired"].items():
        sql(conn, f"ALTER TABLE {t['log_table']} RENAME COLUMN {quote(old)} TO {quote(new)}")
        text = json.dumps({"retired": old})  # the change log says it of itself, as of its keys
        sql(conn, f"COMMENT ON COLUMN {t['log_table']}.{quote(new)} IS {literal(text)}")
        changes[new] = {"was": old, "note": RETIRED_NOTE + text}
    # decision 54: the comment on _op names the key columns of every stretch, renamed and retired ones by their new names
    moved = plan["moved"]
    if moved and keys:
        if (named := [{**k, "key": [moved.get(c, c) for c in k["key"]]} for k in keys]) != keys:
            note = KEYS_NOTE + keys_of_log(conn, t, named)
            for old in {c for k in keys for c in k["key"]} & moved.keys():
                changes[moved[old]]["note"] = "; ".join(filter(None, [changes[moved[old]].get("note"), note]))
    if plan["key"]:  # decision 54: publish adds the new primary key once the rows are in
        was, key, by = plan["key"]["was"], t["key"] or [], plan["key"]["by"]
        note = (f"the primary key ({', '.join(was)}) was put back to the definition's ({', '.join(key)})"
                if by == "hand" else None)
        dropped = True
        if plan["key"]["primary"]:
            [(name,)] = sql(conn, "SELECT conname FROM pg_constraint WHERE conrelid = $1::regclass AND contype = 'p'",
                            [t["mirror"]])
            why = f"the key of {t['name']} would change from ({', '.join(was)}) to ({', '.join(key)})"
            dropped = alter(conn, t, why, f"ALTER TABLE {t['mirror']} DROP CONSTRAINT {quote(name)}", t["mirror"],
                            constraint=name)
            # without its primary key Postgres refuses the deletes of a mirror whose deletes a publication publishes
            if published := sql(conn, PUBLISHED, [t["mirror"]])[0][0]:
                t["blocked"].append(
                    f"{why}, but {published} publishes its updates and deletes, for which the primary key is its "
                    f"replica identity: give it another for the change, ALTER TABLE {t['mirror']} REPLICA IDENTITY FULL")
        # Postgres leaves NOT NULL behind, also in a change log an older version created with LIKE, and in the mirror
        # of a primary key a person set; a column still in a key it refuses to free
        for table, named, of in [(t["mirror"], {}, dict.fromkeys([*was, *plan["key"]["primary"]])),
                                 (t["log_table"], plan["retired"], was)][:2 if plan["key"]["log"] else 1]:
            if (loose := [c for c in of if c not in key]) and dropped:
                # one retired in this run has its new name in the change log already
                sql(conn, f"ALTER TABLE {table} " + ", ".join(f"ALTER {quote(named.get(c, c))} DROP NOT NULL"
                                                              for c in loose))
        if by == "definition" and plan["key"]["log"]:  # a stretch of the change log begins under the new key
            [(now,)] = sql(conn, "SELECT to_json(now()) #>> '{}'")  # ISO 8601, whatever the DateStyle
            # without a comment (0.4.1) the one key before, a column retired in this run under its new name
            keys = stretches(comments(conn, t)) or [{"key": [plan["retired"].get(c, c) for c in was]}]
            keys += [{"from": now, "key": key}]
            note = KEYS_NOTE + keys_of_log(conn, t, keys)
        changes.update({c: {**changes.get(c, {}), "by": by, "note": note} for c in {*was, *key}})  # a rename keeps was
    guards, named = sql(conn, GUARDS, [t["mirror"], json.dumps(plan["gone"])]) if plan["gone"] else [], set()
    for name in plan["gone"]:
        [(note,)] = sql(conn, DROPS_WITH, [t["mirror"], name])
        changes[name] = {"note": f"{note} went with it" if note else None}
        if name in plan["retired"]:  # it comes back anew: a rename before was of the column the change log keeps
            changes[name]["was"] = None
        why = f"column {name} " + ("has another type in the source" if name in plan["retired"]
                                   else "is gone from the source") + f" and would leave the mirror {t['name']}"
        before = len(t["blocked"])
        alter(conn, t, why, f"ALTER TABLE {t['mirror']} DROP COLUMN {quote(name)}", t["mirror"], [name])
        if on := [o for c, o in guards if c == name and o not in named]:  # each named once, in the one stop
            named.update(on)
            t["blocked"][before:] = [f"{why}, but Postgres would drop {', '.join(on)} with it without a word" + "".join(
                "; " + b.removeprefix(f"{why}, but ") for b in t["blocked"][before:])]
    for name in plan["unpinned"]:  # decision 54: a type the definition gave, and took back
        changes[name]["by"] = changes[plan["retired"][name]]["by"] = "definition"
    for table in (t["mirror"], t["log_table"]):  # decision 54, one ALTER per table, so it is rewritten at most once
        if widened := [(name, type) for into, name, type in plan["widen"] if into == table]:
            columns = ", ".join(f"column {name} to {type}" for name, type in widened)
            hand = set(plan["followed"]) if table == t["log_table"] else set()
            cast = [n for n, _ in widened if n in plan["cast"]]
            why = " and ".join(w for w, some in [("for values of the source", len(widened) > len(hand) + len(cast)),
                                                 ("to follow the mirror, which a person widened", hand)] if some)
            why = " and ".join(filter(None, [why and f"widened {why}",
                                             cast and "given the source's type, which each of its values casts to"]))
            with long(f"widening {table}, {columns}; raise max_seconds once, until a run has widened it"):
                alter(conn, t, f"{table} would be {why}, {columns}",
                      f"ALTER TABLE {table} " + ", ".join(f"ALTER {quote(n)} TYPE {type}"
                                                          + (f" USING {quote(n)}::{type}" if n in cast else "")
                                                          for n, type in widened),
                      table, [n for n, _ in widened], drop=False)
    if t["blocked"]:
        raise Exception("; and ".join(t["blocked"]) + ": change or drop that, and the next run goes on")
    return changes, view


def comments(conn, t):
    """Decision 54: what the change log says of itself, the comment on each of its columns by name (None for none):
    on _op its keys, on a retired column whose old values it keeps. Empty without a change log."""
    return dict(sql(conn, "SELECT attname, col_description(attrelid, attnum) FROM pg_attribute WHERE attrelid = "
                          "to_regclass($1) AND attnum > 0 AND NOT attisdropped", [t["log_table"]]))


def retired_comment(note):
    """The text of a retired column's comment, from its note in the columns table, which may go on after it."""
    return json.dumps(json.JSONDecoder().raw_decode(note.partition(RETIRED_NOTE)[2])[0])


def retirement(text):
    """The column whose old values a change log's column keeps, as its comment says it, or None."""
    try:
        was = json.loads(text)["retired"]
        return was if isinstance(was, str) else None
    except Exception:  # no comment, or one the program did not write
        return None


def stretches(said):
    """Decision 54: the keys the change log was written under, as the comment on its column _op says them, a list of
    {"key": [...]} with "from", the moment it began, on every one but the first. None without a readable comment, also
    for one that names a column the change log lacks: such a change log has had one key. `said`: comments()."""
    try:
        keys, names = json.loads(said.get("_op")), list(said)
        if keys and all(isinstance(k["key"], list) and k["key"] and all(c in names for c in k["key"])
                        and ("from" in k) == (i > 0) and (not i or datetime.fromisoformat(k["from"]))
                        for i, k in enumerate(keys)):
            return keys
    except Exception:  # anything but the list it should be: unreadable
        pass
    return None


def keys_of_log(conn, t, keys):
    """Writes `keys` as the comment on the change log's column _op; returns the text."""
    text = json.dumps(keys)
    sql(conn, f"COMMENT ON COLUMN {t['log_table']}._op IS {literal(text)}")
    return text


# what Postgres refuses a change of table $1 for: of its columns $2 (a JSON list), of all of it for none, or of its
# constraint $4; with $5 a drop, else a change of type. A drop is refused for every object that depends on what it drops
# or on what goes with it (the index of a constraint or of a column), a change of type for the views and materialized
# views, rules, triggers, policies, publications and generated columns on the columns, and both for the views on those
# views, layer by layer, as the detail of a DROP says them. Read from the catalogue, which takes no lock on them. The last
# field: the history view $3, whose drop the plan makes and names what is in its way
IN_THE_WAY = """
    WITH RECURSIVE it(classid, objid, objsubid) AS (
        SELECT 'pg_class'::regclass, attrelid, attnum::int FROM pg_attribute
         WHERE attrelid = $1::regclass AND attname IN (SELECT json_array_elements_text($2::json))
        UNION SELECT 'pg_class'::regclass, $1::regclass::oid, 0 WHERE $2::text = '[]' AND $4::text IS NULL
        UNION SELECT 'pg_constraint'::regclass, oid, 0 FROM pg_constraint WHERE conrelid = $1::regclass AND conname = $4
        UNION
        SELECT d.classid, d.objid, 0 FROM it JOIN pg_depend d ON (d.refclassid, d.refobjid) = (it.classid, it.objid)
           AND it.objsubid IN (0, d.refobjsubid) AND d.deptype IN ('a', 'i') AND $5),
    on_it(rel, describe, what) AS (
        SELECT CASE WHEN r.rulename = '_RETURN' THEN r.ev_class END,
               CASE WHEN r.rulename = '_RETURN' THEN pg_describe_object('pg_class'::regclass, r.ev_class, 0)
                    WHEN g.oid IS NOT NULL THEN pg_describe_object('pg_class'::regclass, g.adrelid, g.adnum)
                    ELSE pg_describe_object(d.classid, d.objid, 0) END,
               pg_describe_object(it.classid, it.objid, it.objsubid)
          FROM it JOIN pg_depend d ON (d.refclassid, d.refobjid) = (it.classid, it.objid)
           AND it.objsubid IN (0, d.refobjsubid) AND d.deptype = 'n'
          LEFT JOIN pg_rewrite r ON d.classid = 'pg_rewrite'::regclass AND r.oid = d.objid
          LEFT JOIN pg_attrdef g ON d.classid = 'pg_attrdef'::regclass AND g.oid = d.objid
         WHERE $5 OR d.classid IN ('pg_rewrite'::regclass, 'pg_trigger'::regclass, 'pg_policy'::regclass,
                                   'pg_publication_rel'::regclass, 'pg_attrdef'::regclass)
        UNION
        SELECT CASE WHEN r.rulename = '_RETURN' THEN r.ev_class END,
               CASE WHEN r.rulename = '_RETURN' THEN pg_describe_object('pg_class'::regclass, r.ev_class, 0)
                    ELSE pg_describe_object('pg_rewrite'::regclass, r.oid, 0) END,
               pg_describe_object('pg_class'::regclass, o.rel, 0)
          FROM on_it o JOIN pg_depend d ON d.refclassid = 'pg_class'::regclass AND d.refobjid = o.rel
          JOIN pg_rewrite r ON r.oid = d.objid
         WHERE d.classid = 'pg_rewrite'::regclass AND r.ev_class <> o.rel AND o.rel IS DISTINCT FROM to_regclass($3))
    SELECT describe, what, coalesce(rel = to_regclass($3), false) FROM on_it ORDER BY describe, what"""


# what a change of type of columns $2 (a JSON list) of table $1 may fail for, where a function or an operator it uses
# has no form for the new type (undefined_function, datatype_mismatch): a consumer's index on an expression, with a
# condition or an operator class not the default (text_pattern_ops) on such a column, a check, exclusion or foreign key
# constraint, the column's default. Not a plain index nor a primary key or a unique constraint, which Postgres builds
# anew, nor what IN_THE_WAY names
ON_THE_COLUMNS = """
    SELECT DISTINCT pg_describe_object(d.classid, d.objid, 0),
                    pg_describe_object(d.refclassid, d.refobjid, d.refobjsubid)
      FROM pg_depend d JOIN pg_attribute a ON (a.attrelid, a.attnum) = (d.refobjid, d.refobjsubid)
      LEFT JOIN pg_index i ON d.classid = 'pg_class'::regclass AND i.indexrelid = d.objid
      LEFT JOIN pg_constraint c ON d.classid = 'pg_constraint'::regclass AND c.oid = d.objid
     WHERE d.refclassid = 'pg_class'::regclass AND a.attrelid = $1::regclass AND d.deptype IN ('a', 'n')
       AND a.attname IN (SELECT json_array_elements_text($2::json)) AND """
TYPED_IN_THE_WAY = ON_THE_COLUMNS + """(
           i.indexprs IS NOT NULL OR i.indpred IS NOT NULL
        OR EXISTS (SELECT FROM unnest(i.indkey::int2[], i.indclass::oid[]) k(attnum, opclass)
                     JOIN pg_opclass o ON o.oid = k.opclass WHERE k.attnum = a.attnum AND NOT o.opcdefault)
        OR c.contype IN ('c', 'f', 'x') OR d.classid = 'pg_attrdef'::regclass AND d.deptype = 'a')
     ORDER BY 1, 2"""
# the index or constraint $3 that Postgres could not build anew, since values the new type makes one break it
# (unique_violation, exclusion_violation)
BROKEN = ON_THE_COLUMNS + """$3 = coalesce(c.conname, (SELECT relname::text FROM pg_class WHERE oid = i.indexrelid))
     ORDER BY 1, 2"""


def alter(conn, t, why, statement, table, columns=(), constraint=None, drop=True):
    """A change Postgres refuses while a consumer's object depends on it: the reason says what would have changed,
    then Postgres's detail, which names the object (decision 54). Kept in `t["blocked"]` while carry_out goes on, so
    that the stop names every object in the way and one round of work clears it. The change is of `columns` of `table`,
    of all of it for none, or of its `constraint`: a drop, else a change of type, for which Postgres names one object,
    and the catalogue gives all (IN_THE_WAY), with those that may lack a function or an operator for the new type
    (TYPED_IN_THE_WAY) and the index the new values break (BROKEN). Says whether the change was made.
    A drop locks what depends on what it drops before it refuses: a consumer who reads such a view while the run holds
    the mirror waits for the run, so the run does not wait for the view, which would be a deadlock (story 43); the
    catalogue names it then. Every object is named with its schema: no schema of a person's is on the session's
    search path (target.SESSION)."""
    sql(conn, "SAVEPOINT alter")  # under the lock_timeout of lock()
    try:
        sql(conn, statement)
        done = True
    except Exception as e:
        details = {k.decode(): v.decode() for k, v in getattr(e, "details", None) or []}
        state = details.get("PG_DIAG_SQLSTATE")
        # a change of type, which Postgres refuses for the first object in its way: feature_not_supported for a view,
        # undefined_function, datatype_mismatch, unique_violation, exclusion_violation. Every one is named at once
        typed = state in ("0A000", "42883", "42804", "23505", "23P01") and not drop
        # dependent_objects_still_exist, lock_not_available
        if not typed and (state not in ("2BP01", "0A000", "55P03")
                          or state != "55P03" and "PG_DIAG_MESSAGE_DETAIL" not in details):
            raise
        sql(conn, "ROLLBACK TO SAVEPOINT alter")
        done = False
        found = sql(conn, IN_THE_WAY, [table, json.dumps(columns), t["history"] if t["key"] and t["log"] else None,
                                       constraint, drop])
        first = {}  # an object once, by the first of what it depends on (a foreign key on a column and its index)
        for d, w, history in found:
            if not history:
                first.setdefault(d, f"{d} depends on {w}")
        named = list(first.values())
        if typed:
            broken = details.get("PG_DIAG_CONSTRAINT_NAME")
            named = list(dict.fromkeys(named + [f"{d} depends on {w}" for d, w in sql(
                conn, TYPED_IN_THE_WAY, [table, json.dumps(columns)])
                + (sql(conn, BROKEN, [table, json.dumps(columns), broken]) if broken else [])]))
            if not (named or found):
                raise
            if named:  # else only the history view, whose drop is stopped already with what is in its way
                t["blocked"].append(f"{why}, but " + "; ".join(named))
            return done
        named = "; ".join(named)
        if state == "55P03":
            t["blocked"].append(f"{why}, but {named}, in use, so the run did not wait for it" if named
                                else f"{why}, but an object that depends on it was in use, so Postgres did not name "
                                     "it; the next run does")
        elif named or not found:  # else only the history view, whose drop is stopped already with what is in its way
            detail = named or details["PG_DIAG_MESSAGE_DETAIL"].replace("\n", "; ")
            t["blocked"].append(f"{why}, but {detail}")
    return done


def write_log(conn, t, staged, log_columns, names, differs, closed, view):
    """After the mirror is published, in the same transaction: a log that exists gets the diff where it `differs`, a
    new one begins with the whole mirror, so that replaying a log from the last change of key always gives the mirror;
    `closed`, the columns a person dropped from the mirror, get a U for every row whose latest version differs in one.
    `differs`: the rows of _diff, each of which the log gets, or a consumer's trigger kept it from it (held()).
    The history view is created when missing and replaced when the log got a column; otherwise it is not touched, so
    takes no lock. `view`: what carry_out found on it before it dropped it, or None."""
    if log_columns:
        added = add_columns(conn, t["log_table"], staged, log_columns)
        rows = f"SELECT _op, {names} FROM _diff" if differs else None
    else:
        begin_log(conn, t, names, "now()")
        rows = None
    if rows:  # now() is the transaction's moment, the one that goes into tables.loaded_at
        logged = rowcount(conn, f"INSERT INTO {t['log_table']} (_run, _loaded_at, _op, {names}) SELECT "
                                f"{int(t['run'])}, now(), * FROM ({rows}) r")  # with a parameter, no count
        held(conn, t, [("inserted", differs - logged, differs)], log=True)
    if closed:  # after this run's rows, in one pass over the change log (tickets 17, M3, and 18)
        key, mine, mirrored, gone = (", ".join(f"{a}{quote(c)}" for c in cs) for a, cs in (
            ("", t["key"]), ("", dict(staged)), ("m.", dict(staged)), ("", closed)))
        # a version is still current where it differs from the mirror, which has a value where the source kept one
        current = " OR ".join(f"l.{quote(c)} IS DISTINCT FROM m.{quote(c)}" if c in dict(staged) else
                              f"l.{quote(c)} IS NOT NULL" for c in closed)
        rows = f"""SELECT 'U', {mirrored} FROM ONLY {t['mirror']} m
                     JOIN (SELECT DISTINCT ON ({key}) {key}, {gone} FROM ONLY {t['log_table']}
                            ORDER BY {key}, _loaded_at DESC, _op = 'D') l USING ({key})
                    WHERE {current}"""
        # as above, only with rows, which one read of the change log keeps aside
        if closing := rowcount(conn, f"CREATE TEMP TABLE _closed (_op, {mine}) AS {rows}"):
            logged = rowcount(conn, f"INSERT INTO {t['log_table']} (_run, _loaded_at, _op, {mine}) SELECT "
                                    f"{int(t['run'])}, now(), * FROM _closed")
            held(conn, t, [("inserted", closing - logged, closing)], log=True)
    if log_columns and not added and sql(conn, "SELECT to_regclass($1) IS NOT NULL", [t["history"]])[0][0]:
        return
    columns = ", ".join(quote(c) for c, _ in sql(conn, COLUMNS, [t["log_table"]])
                        if c not in ("_run", "_op", "_loaded_at"))
    branches = []
    for key, cut in keys_and_cuts(conn, t):
        # _valid_to is the next version's moment, computed before the D rows are left out; the table's columns come
        # last so that a new one can be appended by replacing the view
        branches.append(f"""
        SELECT _valid_from, _valid_to, {columns} FROM (
            SELECT _op, _loaded_at AS _valid_from,
                   lead(_loaded_at) OVER (PARTITION BY {key} ORDER BY _loaded_at) AS _valid_to, {columns}
              FROM ONLY {t['log_table']}{cut}) h
         WHERE _op <> 'D'""")
    # decision 54: the options a person gave it, which a view created or replaced without them loses
    grants, kept, options = view or ([], [], sql(conn, OPTIONS, [t["history"]]))
    [(options,)] = options or [(None,)]
    sql(conn, f"CREATE OR REPLACE VIEW {t['history']}{f' WITH ({options})' if options else ''} AS"
              + "\n        UNION ALL".join(branches))
    for privilege, column, grantee, option, grantor in grants:
        # decision 54: a grant a grantee passed on comes back from it, given as that role; Postgres 14 to 17 take no
        # other grantor than the current role (GRANTED BY). Where the run's role may not act as it, the grantor may
        # no longer reach the view (USAGE on its schema) or no longer holds the grant option (a column's grant outlives
        # the table's option it was given under, and given again it would be none, with a warning), the grant is the
        # run's role's own
        grant = (f"GRANT {privilege}{f' ({quote(column)})' if column else ''} ON {t['history']} TO {grantee}"
                 + (" WITH GRANT OPTION" if option else ""))
        holds = (f"has_column_privilege($1::regrole, $2, {literal(column)}, $3)" if column else
                "has_table_privilege($1::regrole, $2, $3)")
        if grantor and sql(conn, f"SELECT {holds}", [grantor, t["history"], f"{privilege} WITH GRANT OPTION"])[0][0]:
            sql(conn, "SAVEPOINT grantor")
            try:
                sql(conn, f"SET LOCAL ROLE {grantor}")
                sql(conn, grant)
                sql(conn, "RESET ROLE")
                continue
            except Exception as e:
                if getattr(e, "sqlstate", None) != "42501":  # insufficient_privilege
                    raise
                sql(conn, "ROLLBACK TO SAVEPOINT grantor")  # the role too
        sql(conn, grant)
    for statement in kept:
        sql(conn, statement)


def begin_log(conn, t, names, moment):
    """A new change log, with an I row for every row of the mirror at `moment`."""
    # the mirror's columns without NOT NULL, which a person may have set and the U rows of a column gone break
    sql(conn, f"CREATE TABLE {t['log_table']} AS SELECT NULL::bigint AS _run, NULL::text AS _op, "
              f"NULL::timestamptz AS _loaded_at, m.* FROM ONLY {t['mirror']} m WITH NO DATA")
    # its one key said, so that a change of key the columns table noted for an earlier change log does not stop it
    keys_of_log(conn, t, [{"key": t["key"]}])
    # a table created just now, which no trigger is on
    sql(conn, f"INSERT INTO {t['log_table']} (_run, _loaded_at, _op, {names}) SELECT $1, {moment}, 'I', {names} "
              f"FROM ONLY {t['mirror']}", [t["run"]])


def keys_and_cuts(conn, t):
    """Decision 54: the change log's stretches of one key, as (the key's columns, the WHERE clause that cuts the
    stretch out of the change log): from its I rows at the moment it began, up to the D rows at the moment the next
    began."""
    keys = stretches(comments(conn, t)) or [{"key": t["key"]}]
    moments = [f"{literal(k['from'])}::timestamptz" for k in keys[1:]]
    for i, k in enumerate(keys):
        cut = ([f"(_loaded_at > {moments[i - 1]} OR _loaded_at = {moments[i - 1]} AND _op = 'I')"] if i else []) + \
              ([f"(_loaded_at < {moments[i]} OR _loaded_at = {moments[i]} AND _op = 'D')"] if i < len(moments) else [])
        yield ", ".join(quote(c) for c in k["key"]), " WHERE " + " AND ".join(cut) if cut else ""


def prune(conn, t):
    """Decision 57, in the publishing transaction after the change log got its rows, when the table has log_keep and
    its last pruning is older than a day: within each stretch of one key (cases J10), a row goes whose version ended
    more than log_keep ago, as the history view's branch computes its end, and a D row older than that. The history
    view answers for every moment within log_keep as before, and the newest row of every key still gives the mirror."""
    # ISO 8601 with its offset, whatever the DateStyle: ::text under SQL and Asia/Shanghai reads CST back as US Central
    if not (due := sql(conn, """SELECT to_json(now() - log_keep) #>> '{}' FROM _rowvioli.tables WHERE id = $1
                                AND log_keep IS NOT NULL AND (pruned_at IS NULL OR pruned_at < now() - interval '1 day')""",
                       [t["id"]])):
        return
    with long(f"pruning the change log {t['name']}__log under log_keep; raise max_seconds once, until a run has "
              "pruned it"):  # decision 54: named, so that a run it outlasts says why every next one fails alike
        for key, cut in keys_and_cuts(conn, t):
            try:
                sql(conn, f"""DELETE FROM ONLY {t['log_table']} WHERE ctid IN (SELECT ctid FROM (
                                  SELECT ctid, _op, _loaded_at, lead(_loaded_at) OVER (PARTITION BY {key} ORDER BY
                                         _loaded_at) AS ended FROM ONLY {t['log_table']}{cut}) h
                               WHERE ended < $1::timestamptz OR _op = 'D' AND _loaded_at < $1::timestamptz)""", due[0])
            except Exception as e:
                if getattr(e, "sqlstate", None) != "42501":  # insufficient_privilege
                    raise
                raise Exception(f"the change log {t['name']}__log is to be pruned under log_keep, which needs the right "
                                f"to DELETE from it, and the worker's role lacks it: GRANT DELETE ON {t['log_table']} TO "
                                "<the worker's role>, or take log_keep away; nothing was published") from None
    sql(conn, "UPDATE _rowvioli.tables SET pruned_at = now() WHERE id = $1", [t["id"]])


# the fields of a row of _rowvioli.columns and their types, but its id
FIELDS = {"target_schema": "text", "target_table": "text", "column": "text", "type": "text", "source_type": "text",
          "key": "int", "mirror": "boolean", "was": "text", "by": "text", "note": "text"}


def record_columns(conn, t, delivered, mirror, log_columns, changes):
    """Decision 54, last in publishing, in its transaction: what the columns of mirror and change log are now
    against what `_rowvioli.columns` says, as rows of `columns__log` with this transaction's moment. `mirror` and
    `log_columns` are the columns as the run found them, so that what differs from the record without this run is by
    hand.
    `changes` gives fields of the plan by column name (`was`, `note`, `by`). Notifies on `rowvioli_schema` when
    anything but a first fill was recorded."""
    def state(mirror, log_columns):
        return {**{n: (type, False) for n, type in log_columns if n not in ("_run", "_op", "_loaded_at")},
                **{n: (type, True) for n, type in mirror}}
    found = state(mirror, log_columns)
    now = state(sql(conn, COLUMNS, [t["mirror"]]), sql(conn, COLUMNS, [t["log_table"]]))
    # the primary key's order, not the definition's: the same columns in another order are the same key (story 20)
    key = {k: i + 1 for i, (k,) in enumerate(sql(conn, PRIMARY_KEY, [t["mirror"]]))}
    delivered = dict(delivered)
    fields = ", ".join(f'"{f}"' for f in FIELDS)
    recorded = sql(conn, f"""SELECT {fields}, to_regclass(format('%I.%I', target_schema, target_table)) IS NULL
                              FROM _rowvioli.columns WHERE id = $1""", [t["id"]])
    old = {r[2]: dict(zip(FIELDS, r)) for r in recorded if (r[0], r[1]) == (t["schema"], t["table"])}
    # the text to put back a retired column's comment (check) goes on with every later row of it, as `was` does, also
    # under a new target name
    retired = {r[2]: RETIRED_NOTE + retired_comment(r[9])
               for r in recorded if r[9] and RETIRED_NOTE in r[9] and not r[6]}
    # a mirror renamed by hand: what was recorded under a name that is no table any more is closed
    rows = [{**dict(zip(FIELDS, r)), "op": "D", "by": "hand"} for r in recorded if r[10]]
    rows += [{**r, "op": "D", "by": "hand"} for name, r in old.items() if name not in now]
    for name, (type, in_mirror) in now.items():
        # one the source did not deliver keeps the type it last did, a retired one that of the name it had (story 34)
        last = old.get(changes.get(name, {}).get("was", name), {}).get("source_type", type)
        row = dict(target_schema=t["schema"], target_table=t["table"], column=name, type=type,
                   source_type=delivered.get(name, last), key=key.get(name), mirror=in_mirror, was=None,
                   note=None if in_mirror else retired.get(name))
        if (before := old.get(name)) is None:
            # a first fill finds what is there; what this run changed in a mirror it found has its cause (story 45)
            untouched = not mirror or found.get(name) == (type, in_mirror) and name not in changes
            row.update(op="I", by=("found" if untouched else "source") if not old
                       else "source" if name not in found else "hand")
        else:
            hand = found.get(name) != (before["type"], before["mirror"]) \
                or changes.get(name, {}).get("by") == "hand"  # a primary key put back: the record knew the key
            if not hand and all(before[f] == row[f] for f in ("type", "source_type", "key", "mirror")):
                continue
            row.update(op="U", by="hand" if hand else "source", was=before["was"])
        rows.append(row)
    if not rows:
        return
    # whether another reader than the last successful run's gave these columns, perhaps, and not the source
    [(differs, note)] = sql(conn, """
        SELECT (l.program_version, l.driver_version) IS DISTINCT FROM (c.program_version, c.driver_version),
               format('program %s to %s, driver %s to %s', coalesce(l.program_version, 'none'),
                      coalesce(c.program_version, 'none'), coalesce(l.driver_version, 'none'),
                      coalesce(c.driver_version, 'none'))
          FROM _rowvioli.runs c LEFT JOIN LATERAL (SELECT program_version, driver_version FROM _rowvioli.runs
                WHERE "table" = c."table" AND status = 'ok' AND run < c.run ORDER BY run DESC LIMIT 1) l ON true
         WHERE c.run = $1""", [t["run"]])
    pinned = t["pinned"]  # a type the definition gives (decision 54)
    for r in rows:  # the cause: what the plan says, else the definition where it gives the column, else the reader
        if (r["target_schema"], r["target_table"]) == (t["schema"], t["table"]):
            r.update(changes.get(r["column"], {}))
            # REST's columns are all the definition's, also one taken out of it; a retired one is by its name's cause
            if r["by"] == "source" and (t["catalog"] == "definition" or r["column"] in pinned or r["was"] in pinned):
                r["by"] = "definition"
        if r["by"] == "source" and differs:
            r.update({"by": "reader", "note": "; ".join(filter(None, [note, r["note"]]))})
    if "found" in t:  # a table taken over (publish)
        first = next(r for r in rows if r["op"] != "D")
        first["note"] = "; ".join(filter(None, [first["note"], t["found"]]))
    typed = ", ".join(f'"{f}" {type}' for f, type in FIELDS.items())
    recordset = f"jsonb_to_recordset($1::jsonb) AS x(op text, {typed})"
    payload = json.dumps(rows)
    sql(conn, f"INSERT INTO _rowvioli.columns__log SELECT $2::bigint, op, now(), {fields}, $3::int FROM {recordset}",
        [payload, t["run"], t["id"]])
    sql(conn, f"""DELETE FROM _rowvioli.columns c USING {recordset} WHERE x.op = 'D'
                     AND (c.target_schema, c.target_table, c."column") = (x.target_schema, x.target_table, x."column")""",
        [payload])
    sql(conn, f"""INSERT INTO _rowvioli.columns SELECT {fields}, $2::int FROM {recordset} WHERE op <> 'D'
                  ON CONFLICT (target_schema, target_table, "column") DO UPDATE SET type = excluded.type,
                  source_type = excluded.source_type, "key" = excluded."key", mirror = excluded.mirror,
                  was = excluded.was, "by" = excluded."by", note = excluded.note, id = excluded.id""",
        [payload, t["id"]])
    if any(r["by"] != "found" for r in rows):
        sql(conn, "SELECT pg_notify('rowvioli_schema', json_build_object('schema', $1::text, 'table', $2::text,"
                  " 'run', $3::bigint)::text)", [t["schema"], t["table"], t["run"]])


def add_columns(conn, table, staged, existing):
    """Decision 17: adds the source's columns the table lacks, under the lock publish took first (story 43). Says
    whether it added one. Not plan["widen"], which widens types."""
    have = dict(existing)
    new = [(name, type) for name, type in staged if name not in have]
    for name, type in new:
        try:
            sql(conn, f"ALTER TABLE {table} ADD COLUMN {quote(name)} {type}")
        except Exception as e:
            if getattr(e, "sqlstate", None) != "54011":  # too_many_columns
                raise
            raise Exception(f"column {name} cannot be added to {table}: Postgres counts the columns once dropped "
                            "from a table towards its 1600; rewrite the table to free them, by dump and restore") \
                from None
    return bool(new)


def rowcount(conn, query):
    with conn.cursor() as c:
        target.execute(c, query)
        return c.rowcount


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


CHANNEL = sys.stdout  # the line to the worker; main takes it away from fd 1
ORPHANED = []  # the worker died: the run asked itself to end


def say(**line):
    print(json.dumps(line), file=CHANNEL, flush=True)


@contextlib.contextmanager
def long(what):
    """Decision 54: a step of a change that may outlast max_seconds, said to the worker, which names it if it ends the
    run meanwhile, and its end; nothing for None."""
    if what:
        say(long=what)
    try:
        yield
    finally:
        if what:
            say(long=None)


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


def main(worker, source, table, since=""):
    global CHANNEL
    if hasattr(signal, "SIGBREAK"):  # Ctrl+Break reaches the run processes too, and they are to finish (decision 33)
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    # a library may write to stdout, DuckDB its progress bar: only say() reaches the worker, the rest is dropped
    CHANNEL = os.fdopen(os.dup(1), "w")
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
    conn.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
