"""A run's last steps: the rows that differ into the TEMP table _diff, then everything in one transaction."""
import json
import time

from . import target
from .channel import long, say
from .plan import DROPS_WITH, KEYS_NOTE, RETIRED_NOTE, acting, comments, owned, retired_comment, stretches
from .reason import pasted
from .stage import JSONB
from .target import COLUMNS, PRIMARY_KEY, UNBOUNDED, literal, quote, sql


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
            # database's large random_page_cost (the session has enable_tidscan on, target), or per copy where its
            # statistics know no rows of it (load() then has enable_nestloop off)
            for setting in ("enable_hashjoin = off", "enable_mergejoin = off", "enable_nestloop = on",
                            "enable_seqscan = off", "random_page_cost = 4"):
                sql(conn, f"SET LOCAL {setting}")
            copies = f"""(SELECT {names}, unnest({ctids}[1:(-{n})::int]) AS {ctid} FROM _diff WHERE {n} < 0) d
                 WHERE m.ctid = d.{ctid} AND ROW({mirrors}) IS NOT DISTINCT FROM ROW({diffs})"""
            deleted = rowcount(conn, f"DELETE FROM ONLY {t['mirror']} m USING {copies}")
            if deleted != counts["deleted"]:  # the copies still there a consumer's trigger kept
                held(conn, t, [("deleted", sql(conn, f"SELECT count(*) FROM ONLY {t['mirror']} m, {copies}")[0][0],
                          counts["deleted"])])
                raise Exception(f"the mirror of {t['name']} was changed or rewritten while this run compared; nothing "
                                "was published, the next run compares again")
            # the insert, a consumer's trigger and the deferred checks plan as ever: with the session's pins (target),
            # which RESET would leave for the database's, and with the database's random_page_cost, a tuning
            sql(conn, "SET LOCAL enable_hashjoin = on")
            sql(conn, "SET LOCAL enable_mergejoin = on")
            sql(conn, "SET LOCAL enable_seqscan = on")
            sql(conn, "RESET random_page_cost")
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
    # of a table that reads what changed is not its usual run: the next read of changes would be due at once for good.
    # Nor does it count as one where an apply since the claim may have changed how the table is read (decision 61)
    if not (claimed := sql(conn, """UPDATE _rowvioli.tables SET loaded_at = now(), attempts = 0, read_at = attempted_at,
                                           whole_at = CASE WHEN $4 AND (
                                               SELECT r.definition IS NOT DISTINCT FROM m.definition
                                                 FROM _rowvioli.runs r, _rowvioli.meta m WHERE r.run = $6)
                                               THEN attempted_at ELSE whole_at END,
                                           usual_run = CASE WHEN $4 AND $5 THEN usual_run ELSE
                                               (greatest(coalesce(usual_run, clock_timestamp() - attempted_at),
                                                         interval '0')
                                                + greatest(clock_timestamp() - attempted_at, interval '0')) / 2 END
                                     WHERE id = $1 AND enabled AND target_schema = $2 AND target_table = $3
                                 RETURNING (options -> 'renamed')::text""", [t["id"], t["schema"], t["table"], not t["since"],
                                                                   bool(t["changed_at"]), t["run"]])):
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
    return {"status": "ok", **counts} | ({"read_from": str(t["since"])} if t["since"] else {})


def lock(conn, t):
    """Decision 54: opens the publishing transaction holding mirror, change log and history view, taken in one
    statement that does not wait and tried again for up to ten seconds. A run that waited for one while holding
    another could deadlock with a consumer who reads them in another order (story 43). Every later wait for a lock in
    the transaction ends after 50 ms, far below the second after which Postgres looks for a deadlock: the run never
    waits while it holds what blocks the readers of the mirror (a consumer's table with a foreign key to it, the
    table's row while an apply holds it)."""
    history = t["history"] if t["key"] and t["log"] else None  # else a view of that name is a person's (check)
    objects = [n for n in (t["mirror"], t["log_table"], history)
               if n and sql(conn, "SELECT to_regclass($1) IS NOT NULL", [n])[0][0]]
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
            sql(conn, f"LOCK TABLE {', '.join(objects)} IN ACCESS EXCLUSIVE MODE NOWAIT")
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
            # only if nothing but a vacuum is in the way (an SIReadLock is in nobody's), and of a table that keeps failing
            # only at its 1st, 2nd, 4th, 8th ... try: cancelled by every run, an autovacuum would never end
            if t["attempts"] & (t["attempts"] - 1) == 0 and sql(conn, f"""
                             SELECT NOT EXISTS (SELECT FROM pg_locks WHERE granted
                                 AND mode NOT IN ('ShareUpdateExclusiveLock', 'SIReadLock')
                                 AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                                 AND relation IN ({', '.join(f'to_regclass({literal(n)})' for n in objects)}))""")[0][0]:
                for name in objects:
                    if name != history:  # a view has no autovacuum
                        give_way(conn, name, t["tries"])
            time.sleep(0.1)


def give_way(conn, name, until):
    """Ends an autovacuum of a table: Postgres cancels one that a session has waited for longer than `deadlock_timeout`
    (a second), which a try without waiting never does. This lock is one an autovacuum holds off and no reader or writer
    does, nor waits behind; the run holds no other meanwhile, and lets go of it at once."""
    sql(conn, "BEGIN")
    try:
        sql(conn, f"SET LOCAL lock_timeout = {max(1, int((until - time.monotonic()) * 1000))}")
        sql(conn, f"LOCK TABLE {name} IN SHARE UPDATE EXCLUSIVE MODE")
    except Exception as e:
        if getattr(e, "sqlstate", None) != "55P03":  # held by something else, such as a person's VACUUM: lock() says so
            raise
    finally:
        sql(conn, "ROLLBACK")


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
