"""The commands: arguments, the answer on stdout, the exit code."""
import argparse
import errno
import importlib.metadata
import json
import os
import re
import sys
import time
from decimal import Decimal
from pathlib import Path

import adbc_driver_postgresql.dbapi as adbc
import pyarrow as pa

from . import apply, contract, definition, reason, seal, stage, target, work


def main():
    # raw, with the path on a line of its own: wrapped at a hyphen it could not be copied
    p = argparse.ArgumentParser(prog="rowvioli", formatter_class=argparse.RawDescriptionHelpFormatter, epilog="ROWVIOLI_TARGET_URL: the target, a postgresql:// URL.\n"
                                "ROWVIOLI_KEY_FILE: the private key of run, work and list, without it worker.key here.\n"
                                f"A source no connector reads: this shows how to write one:\n{contract.SKILL}")
    p.add_argument("--version", action="version", version=importlib.metadata.version("rowvioli"))
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the schema _rowvioli in the target")
    new = "write worker.key (private, keep it secret) and worker.pub here"
    sub.add_parser("key", help="create a key pair").add_subparsers(dest="action", required=True).add_parser(
        "new", help=new, description=new)  # its own help: `key new --help` printed that of `key`
    lp = sub.add_parser("list", help="print the tables of a source")
    lp.add_argument("source")
    lp.add_argument("--definition", help="directory of the definition (default: sources here; without it, the target)")
    dp = sub.add_parser("read", help="read a source as a run would and say what would arrive; needs no target")
    dp.add_argument("source")
    dp.add_argument("table", nargs="?")
    dp.add_argument("--definition", default="sources", help="directory of the definition (default: sources)")
    ap = sub.add_parser("apply", help="write the definition into the target")
    ap.add_argument("directory", nargs="?", default="sources", help="directory of the definition (default: sources)")
    ap.add_argument("--check", action="store_true", help="only read and check the definition")
    ap.add_argument("--init", action="store_true", help="create the schema _rowvioli first if it is missing")
    ap.add_argument("--key", help="public key file (default: worker.pub next to the directory)")
    rp = sub.add_parser("run", help="load what is due, once")
    rp.add_argument("source", nargs="?")
    rp.add_argument("table", nargs="?")
    slots = "how many tables it loads at a time (default 4)"
    rp.add_argument("--slots", type=int, default=4, help=slots)
    sp = sub.add_parser("status", help="print the state of the enabled tables")
    sp.add_argument("source", nargs="?")
    sp.add_argument("table", nargs="?")
    sp.add_argument("--check", action="store_true", help="print only the tables that are failed, late, or due for longer than --grace "
                    "without loading (the grace time applies to the last only); exit 1 if any")
    sp.add_argument("--grace", help="with --check: how long a table may be due without loading, a whole number with "
                                    "s, m, h or d (default 5m)")
    yp = sub.add_parser("why", help="say which rows of the base tables a row was made from, and what changed it")
    yp.add_argument("relation", help="a table or view (schema.name), or the name of a dbt model or test")
    yp.add_argument("where", nargs="*", metavar="column=value", help="which row")
    tp = sub.add_parser("touches", help="say which rows of the views and dbt models a row of a base table is part of")
    tp.add_argument("table", help="a base table, such as a mirror (schema.name)")
    tp.add_argument("where", nargs="+", metavar="column=value", help="which row, or rows")
    for q in (yp, tp):
        q.add_argument("--manifest", help="dbt's manifest.json (default: target/manifest.json, if it is here)")
        q.add_argument("--json", action="store_true", help="the whole answer as JSON")
    yp.add_argument("--null", action="append", default=[], metavar="column", help="a column that is null in that row")
    yp.add_argument("--since", help="also the runs that changed it since then: a moment, or 7d for the last 7 days")
    sub.add_parser("work", help="load what is due, permanently").add_argument("--slots", type=int, default=4,
                                                                         help=slots)
    a = p.parse_args()
    if a.command == "status" and a.grace is not None:
        if not a.check:
            sp.error("--grace needs --check")
        if not re.fullmatch(r"(0|[1-9][0-9]*)[smhd]", a.grace):
            sp.error(f"--grace {a.grace!r} is not a whole number of the digits 0 to 9 with s, m, h or d")
        if len(a.grace) > 7:  # 999999d is 2,700 years; far more and now() minus it is before any timestamp
            sp.error(f"--grace {a.grace!r} is too long: at most 6 digits")
    if getattr(a, "slots", 1) < 1:  # with no slot `run` would wait forever for what is due
        p.error("--slots must be at least 1")
    try:
        command(a)
    except adbc.Error as e:  # the target refused or is unreachable: its message in one line, not a traceback
        if a.command == "init" and e.sqlstate == "57014":  # Ctrl+C: the driver cancelled, the step is rolled back
            stop("init was interrupted; nothing was changed")
        stop("connection to the target lost" if reason.lost(e) else
             # a worker's grants are the way out of a worker's step alone, and of `list`, which reads the target as a
             # worker does: another command's role has its own
             reason.reason_line(reason.target_secrets(), e, "asking the target" if a.command in ("run", "work", "list")
                                else f"running {a.command}"))
    except work.Silent as e:  # the bound of `run` and `work` (work.ask)
        stop(f"the target gave {e.args[0]}")
    except KeyboardInterrupt:  # Ctrl+C in a command that has no handler of its own, as `run` and `work` answer it
        work.out("stopped by Ctrl+C\n")
        raise SystemExit(130) from None
    except SystemExit as e:
        if not isinstance(e.code, str):
            raise
        stop(e.code)


def stop(message):
    """Ends with the message on stderr and exit code 1, as SystemExit(message) does, but written by out(): Python's own
    write stays in stderr's buffer, where a broken pipe fails it again at shutdown and makes the exit code 120."""
    work.out(shown(message) + "\n")
    raise SystemExit(1)


def command(a):
    from_target = a.command == "list" and a.definition is None and not Path("sources").is_dir()
    if from_target and not os.environ.get("ROWVIOLI_TARGET_URL"):
        raise SystemExit("list reads the source from a definition directory (sources/ here, or --definition <dir>) "
                         "or from the target (ROWVIOLI_TARGET_URL and the key file); neither is here")
    needs_target = a.command in ("init", "status", "run", "work", "why", "touches")
    if needs_target and not os.environ.get("ROWVIOLI_TARGET_URL"):
        raise SystemExit("ROWVIOLI_TARGET_URL is not set")
    if needs_target or from_target:
        target.check_address(os.environ["ROWVIOLI_TARGET_URL"])  # before the key file: it is the first slip to fix
    if a.command in ("run", "work") or from_target:  # one place for the default; the run processes inherit the absolute path
        key = os.path.abspath(os.environ.get("ROWVIOLI_KEY_FILE") or "worker.key")
        try:
            open(key, "rb").close()  # opened, not just looked for: a directory or an unreadable file stops here too
        except OSError as e:
            raise SystemExit(f"the key file {key}: {e.strerror}" + (
                "; copy worker.key from where `rowvioli key new` was run (only for a new target does "
                "`rowvioli key new` create it)" if e.errno == errno.ENOENT else ""))
        try:
            seal.private_keys(key)
        except ValueError as e:
            raise SystemExit(str(e))
        if os.name != "nt" and (mode := os.stat(key).st_mode & 0o777) & 0o044:  # Windows has no such bits
            work.out(shown(f"the key file {key} may be read by its group or others (mode {mode:o}): chmod 600 "
                           f"{key}, or for a mounted secret, which chmod cannot change, give the mount that mode "
                           "(Kubernetes: defaultMode: 0400)") + "\n")
        os.environ["ROWVIOLI_KEY_FILE"] = key
    if a.command == "init":
        target.connect(init=True)
        print("the schema _rowvioli is ready in the target")
    elif a.command == "key":
        seal.new_key()
        print("created worker.key (keep it secret, it is not to be committed: add `worker.key` to .gitignore) and worker.pub")
    elif a.command == "apply" and a.directory == "sources" and not Path("sources").is_dir():
        raise SystemExit(f"{Path('sources').resolve()} does not exist; `rowvioli apply <directory>` takes another")
    elif a.command == "apply" and a.check:
        definition.read(a.directory)
        print("the definition is valid")
    elif a.command == "apply":
        # a target that accepts and never answers (a paused host) is given up as `run` gives it up
        work.ask(apply.apply, a.directory, a.key or str(Path(a.directory).resolve().parent / "worker.pub"), a.init)
    elif a.command == "list":
        print_tables(None if from_target else a.definition or "sources", a.source)
    elif a.command == "read":
        sys.exit(read_tables(a.definition, a.source, a.table))
    elif a.command == "status":
        sys.exit(work.ask(print_status, a.source or "", a.table or "", (a.grace or "5m") if a.check else None))
    elif a.command in ("why", "touches"):
        sys.exit(print_lineage(a))
    elif a.command in ("run", "work"):
        if a.command == "work":
            work.loop(a.slots)
            return
        started = time.monotonic()
        answers, crashed = work.loop(a.slots, a.source or "", a.table or "", once=True)
        print(json.dumps({"seconds": round(time.monotonic() - started, 1), "tables": answers}))
        sys.exit(1 if crashed or any(answer["status"] != "ok" for answer in answers.values()) else 0)


# {late} and {warning}: the columns, or nulls on a target before version 6, which has neither
STATUS = """SELECT id, source, source_table, target_table, extract(epoch FROM max_age)::bigint,
       extract(epoch FROM age)::bigint, extract(epoch FROM {late})::bigint,
       CASE WHEN due_at <= now() THEN NULL ELSE ceil(extract(epoch FROM due_at - now()))::bigint END,
       status, reason, rows_written, rows_last_run, {warning}
  FROM _rowvioli.status
 WHERE """ + work.SCOPE + """
   AND ($3::text = '' OR status = 'failed' OR {late} IS NOT NULL OR (status <> 'loading' AND due_at < now() - $3::interval))
 ORDER BY source, source_table"""


def print_status(source, table, grace=None):
    """The status view as an aligned table. It formats; status, due time and progress are the view's. With --check
    only the tables that are failed, late, or due for longer than the grace time without loading (the grace time
    applies to the third only) are printed; the exit code is 1 if any."""
    conn = target.connect(versioned=False)
    try:  # status reads a target of another version, and says so; a role that may only read the view cannot tell
        [(version,)] = target.sql(conn, "SELECT schema_version FROM _rowvioli.meta")
    except adbc.Error as e:
        if e.sqlstate != "42501":
            raise
        version = target.SCHEMA_VERSION
    if version != target.SCHEMA_VERSION:
        work.out(shown(target.VERSION.format(version, target.SCHEMA_VERSION) + ": what status shows may lack what "
                       f"version {max(version, target.SCHEMA_VERSION)} added") + "\n")
    lines = [["source", "table", "target", "max_age", "age", "late", "due", "kept", "status", "reason"]]
    params = [source, table, grace and grace[:-1] + " " + definition.UNITS[grace[-1]] or ""]
    try:
        rows = target.sql(conn, STATUS.format(late="late", warning="warning"), params)
    except adbc.Error as e:
        if e.sqlstate != "42703":  # undefined_column: a target of version 3 to 5, which `status` is allowed on
            raise
        rows = target.sql(conn, STATUS.format(late="NULL::interval", warning="NULL::text"), params)
    kept = {}
    if rows:  # of the tables to print only: the whole view costs seconds with a month of runs for many tables
        try:
            # cut, not rounded: a table late for a minute in 30 days must not read 100.0
            kept = dict(target.sql(conn, "SELECT id, trunc(kept, 1) FROM _rowvioli.freshness WHERE " + work.SCOPE,
                                   [source, table]))
        except adbc.Error as e:  # a role that may read only the status view: no `kept`, no error
            if e.sqlstate not in ("42501", "42P01"):  # insufficient_privilege; undefined_table: a target of version 4
                raise
    for id, src, name, target_name, max_age, age, late, wait, status, why, written, last, warning in rows:
        if status == "loading":  # progress in place of a reason, none yet: no reason
            why = "" if written is None else f"{written:,} of about {last:,} rows" if last else f"{written:,} rows"
        why = why or warning  # a failure's reason, else the progress, else the view's warning
        # every cell: a name applied by an older version may hold a control character too
        lines.append([reason.plain(c) for c in (src, name, target_name, definition.duration(max_age),
                      "" if age is None else definition.duration(age),
                      "" if late is None else definition.duration(late),
                      "now" if wait is None else "in " + definition.duration(wait),
                      "" if kept.get(id) is None else f"{kept[id]} %", status, why or "")])
    widths = [max(len(line[i]) for line in lines) for i in range(9)]
    if grace and len(lines) == 1:
        # a probe with a mistyped name would say "all well" for ever
        if source and not target.sql(conn, f"SELECT 1 FROM _rowvioli.status WHERE {work.SCOPE}", [source, table]):
            raise SystemExit(f"{source} {table}".strip() + " names no enabled table")
        return 0
    for line in lines:
        print(("  ".join(c.ljust(w) for c, w in zip(line, widths)) + "  " + line[9]).rstrip())
    return 1 if grace else 0


LISTED = 5  # rows of a table that `why` prints; --json has them all


def print_lineage(a):
    """`rowvioli why` and `rowvioli touches` (decision 66): the answer of the lineage functions as text or JSON. They
    read any Postgres, also one without `_rowvioli`. Returns 1 where a row could not be proven, so that a script can
    rely on the answer."""
    try:
        from .lineage import Unknown, touches, why
    except ModuleNotFoundError as e:
        raise SystemExit(f'{e}; pip install "rowvioli[lineage]" installs it') from None
    if wrong := [w for w in a.where if "=" not in w]:
        raise SystemExit(f"{wrong[0]}: say which row as column=value")
    path = Path(a.manifest or "target/manifest.json")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8")) if a.manifest or path.is_file() else None
    except (OSError, ValueError) as e:
        raise SystemExit(f"{path}: {getattr(e, 'strerror', None) or e}") from None
    with target.unquoted(os.environ["ROWVIOLI_TARGET_URL"], autocommit=True) as conn:
        try:
            where = dict(w.split("=", 1) for w in a.where)
            answer = why(conn, a.relation, {**where, **dict.fromkeys(a.null)}, a.since, manifest) if a.command == "why" else touches(
                conn, a.table, where, manifest)
        except Unknown as e:
            raise SystemExit(str(e)) from None
        except adbc.Error as e:  # shown, unlike a run's: the answer itself holds the row's values
            if getattr(e, "canceled", False):  # by Ctrl+C, or in the database: ADBC says the same of both
                work.out("canceled\n")
                raise SystemExit(130) from None
            text = reason.WRAPPER.sub("", str(e)).split("\nLINE ")[0].split("\n\nQuery was")[0]
            raise SystemExit("the target: " + reason.scrub(reason.target_secrets(), text)) from None
    if a.json:
        print(json.dumps(answer, default=str, ensure_ascii=False))
    else:
        for line in (why_lines if a.command == "why" else touches_lines)(answer):
            print(reason.plain(line))
    return 0 if all(r["proven"] for r in answer.get("rows", [])) else 1


def values(row):
    return " ".join(f"{k}={'null' if v is None else v}" for k, v in row.items())


def touches_lines(answer):
    yield f"{answer['count']:,} row{'s' if answer['count'] != 1 else ''} of {answer['table']}, part of" + (
        "" if answer["touches"] else " no row of a view or model")
    for t in answer["touches"]:
        failed = " it makes fail" if t["kind"] == "test" else ""
        yield f"  {t['kind']} {t['relation']}{failed}: {t['count']:,} row{'s' if t['count'] != 1 else ''}"
        for row in t["rows"][:LISTED]:
            yield f"    {values(row)}"
        if (more := t["count"] - LISTED) > 0:
            yield f"    and {more:,} more"
    for note in answer["notes"]:
        yield f"note: {note}"


def why_lines(answer):
    def number(v):
        return isinstance(v, (int, Decimal)) and not isinstance(v, bool)

    def both(before, after):
        return ", ".join(f"{k} {'null' if before.get(k) is None else before[k]} -> "
                         f"{'null' if after.get(k) is None else after[k]}"
                         + (f" ({after[k] - before[k]:+})" if number(after[k]) and number(before.get(k)) else "")
                         for k in after if after[k] != before.get(k))

    def turned(before, after):
        """What rows became. Of several, those are taken for the same row that differ in numbers alone."""
        if len(before) == len(after) == 1 and len(answer["rows"]) < 2:
            return [both(before[0], after[0])]
        sides = [{}, {}]
        for side, rows in zip(sides, (before, after)):
            for r in rows:
                side.setdefault(values({k: v for k, v in r.items() if not number(v)}), []).append(r)
        same = [k for k in sides[0] if len(sides[0][k]) == len(sides[1].get(k, [])) == 1]
        return [f"{k}: {both(sides[0][k][0], sides[1][k][0])}" for k in same] + [
            f"{did}: {values(r)}" for did, side in zip(("gone", "new"), sides) for k, rows in side.items()
            if k not in same for r in rows]
    if not answer["rows"]:
        yield "no such row now"
    for r in answer["rows"]:
        yield values(r["row"])
        if r["made_of"] is not None:
            yield "  made of " + (", ".join(f"{m['count']:,} of {m['table']}" for m in r["made_of"]) or "no row") + (
                ": proven, the same SQL over these rows alone gives this row" if r["proven"] else
                ": NOT proven, the same SQL over these rows alone gives another row")
            for m in r["made_of"]:
                more = m["count"] - LISTED
                yield f"    {m['table']}: " + "; ".join(map(values, m["rows"][:LISTED])) + (
                    f"; and {more:,} more" if more > 0 else "")
    if "stored" in answer:
        yield "the database itself says otherwise, as a table on the way was built before a change or by other SQL: " + (
            "; ".join(map(values, answer["stored"])) or "it has no such row")
    if "changes" in answer:
        yield f"changed {len(answer['changes'])} times" if len(answer["changes"]) != 1 else "changed once"
    for c in answer.get("changes", []):
        head = f"  published {c['at'][:10]} {c['at'][11:19]} UTC  "
        for i, line in enumerate(turned(c["before"], c["after"])):
            yield (" " * len(head) if i else head) + line
        for by in c["by"]:
            yield f"    {by['table']}, run {by['run']}: {by['count']:,} row{'s' if by['count'] != 1 else ''}"
            for row in by["rows"]:
                did = {"I": "came", "D": "went"}.get(row["op"]) or both(row["before"], row["after"])
                alone = row.get("alone")
                yield f"      {values(row['key'])}: {did}" + (f"; alone it gives {'; '.join(map(values, alone))}" if alone else "")
            if (more := by["count"] - len(by["rows"])) > 0:
                yield f"      and {more:,} more"
    for note in answer["notes"]:
        yield f"note: {note}"


def shown(text):
    """A message for a terminal: control characters as `?`, line breaks kept. stop() applies it to every message."""
    return "\n".join(map(reason.plain, text.split("\n")))


def defined(directory, name):
    """One source of the definition, its placeholders filled in, and its tables."""
    sources, tables, _ = definition.read(directory, os.environ, only=name)
    s = next((s for s in sources if s["name"] == name), None)
    if s is None:
        raise SystemExit(f"{directory} has no source {name}")
    return s, [t for t in tables if t["source"] == name]


def read_tables(directory, name, table=None):
    """`rowvioli read` (decision 65): each table read to its end by its connector, as a run reads it, and held against
    the contract and its key. Prints what would arrive, never a value; returns 1 if a table failed. For who writes a
    connector or a definition: it writes nothing and needs neither a target nor a key pair."""
    s, tables = defined(directory, name)
    if table and not (tables := [t for t in tables if t["source_table"] == table]):
        raise SystemExit(f"{directory}: source {name} has no table {table}")
    connector = contract.connector(s["type"])
    values = reason.connection_values(s["connection"], reason.READABLE.get(s["type"], ()))
    failed = 0
    for t in tables:
        options = definition.unordered({**s["options"], **t["options"]})
        options.pop("renamed", None)  # the run's, not the connector's (decision 54)
        try:
            stage.agreed(connector, t := {"type": s["type"], **t})
            for line in arriving(connector.read(reason.Connection(s["connection"]), t["source_table"],
                                                reason.Options(options)), s["type"], t):
                print(reason.plain(line), flush=True)
        except Exception as e:  # a driver may quote the connection in its message
            failed = 1
            line = isinstance(e, KeyError) and reason.missing_value(e, name, t["source_table"])
            line = reason.plain(reason.scrub(values, line)) if line else reason.reason_line(
                values, e, "reading the source", t["source_table"], name, keyless=not t["key"])
            print(reason.plain(t["source_table"]) + ": failed: " + line, flush=True)
    return failed


def arriving(batches, type, t):
    """Reads `batches` to the end; the lines that say what they hold."""
    batches = stage.stream(batches, type, t["key"])
    if batches is None:
        raise Exception("the connector delivered nothing, not even the columns")
    schema, rows, count, largest, nulls, keys = batches.schema, 0, 0, 0, [0] * len(batches.schema), []
    stage.short(schema.names)
    batches = stage.whole(batches, t)
    stage.named(t["key"], t["source_table"], schema.names)
    for b in batches:
        rows, count, largest = rows + b.num_rows, count + 1, max(largest, b.nbytes)
        nulls = [n + c.null_count for n, c in zip(nulls, b.columns)]
        if t["key"]:  # shortcut: the key columns of the whole table in memory, when that is too much ask the target
            keys.append(pa.record_batch([key_column(b.column(k)) for k in t["key"]], names=t["key"]))
    if t["key"]:
        if empty := [k for k in t["key"] if nulls[schema.names.index(k)]]:
            raise Exception(f"a key column of ({', '.join(map(target.quote, t['key']))}) is null in a row of the source: "
                            f"{', '.join(empty)}")
        try:
            unique = not keys or rows == pa.Table.from_batches(keys).group_by(t["key"]).aggregate([]).num_rows
        except pa.ArrowNotImplementedError:  # a list, say, which Postgres can compare
            unique = None
        if unique is False:
            raise Exception(stage.TWICE.format(", ".join(map(target.quote, t["key"]))))
    yield (f"{t['source_table']}: {rows:,} rows in {count:,} batch{'es' if count > 1 else ''}"
           + (f", the largest of {largest / 2**20:,.0f} MB; " if largest >= 2**20 else "; ")
           + (f"the key ({', '.join(t['key'])}) is " + ("unique" if unique else "not checked, its type only the target "
                                                        "compares") if t["key"] else "no key"))
    width = max(map(len, schema.names), default=0)
    for f, n in zip(schema, nulls):
        named = (f.metadata or {}).get(contract.TYPE)  # the type the target casts the text to
        yield (f"  {f.name.ljust(width)}  {named.decode(errors='replace') if named else f.type}"
               + ("  null in every row" if rows and n == rows else f"  null in {n:,}" if n else ""))


def key_column(c):
    """A key's column in a type Arrow groups, copied: a part of a batch that came through Arrow's C interface keeps
    all its columns in memory."""
    c = c.storage if isinstance(c.type, pa.BaseExtensionType) else c
    c = c.dictionary_decode() if pa.types.is_dictionary(c.type) else c
    return c.take(pa.array(range(len(c)), pa.int64()))


def print_tables(directory, name):
    """The tables of a source from its connector's `tables`, as lines for the source's tables block."""
    if directory is None:  # no definition here: the connection `apply` stored in the target, opened with the worker key
        row = work.ask(target.sql, work.ask(target.connect), "SELECT type, connection, key_id FROM _rowvioli.sources "
                       "WHERE name = $1", [name])
        if not row:
            raise SystemExit(f"the target has no source {name}; `rowvioli apply` puts it there "
                             "(a source may be applied with an empty tables block first)")
        if row[0][1] is None:  # `apply` emptied it when the source left the definition
            raise SystemExit(f"{name} is not in the definition any more; `rowvioli apply` with it puts it back")
        try:
            s = {"type": row[0][0], "connection": seal.unseal(os.environ["ROWVIOLI_KEY_FILE"], row[0][2], name, row[0][1])}
        except Exception as e:
            raise SystemExit(f"the connection of source {name} cannot be decrypted: {e}")
    else:
        s, _ = defined(directory, name)
    connector = contract.connector(s["type"])
    if not hasattr(connector, "tables"):
        raise SystemExit(f"connector {s['type']} of source {name} cannot list tables")
    try:
        tables = connector.tables(reason.Connection(s["connection"]))
    except Exception as e:  # a driver may quote the connection in its message
        values = reason.connection_values(s["connection"], reason.READABLE.get(s["type"], ()))
        if text := reason.missing_value(e, name):
            raise SystemExit(reason.plain(reason.scrub(values, text)))
        line = reason.reason_line(values, e, "reading the source")
        # its hint on a stored connection fits a list from the target, not one from a definition read just now
        hint = "; the connection is the one the last apply stored"
        raise SystemExit(line if directory is None else line.partition(hint)[0])
    for table, key in tables.items():
        # a JSON string and a JSON list of strings are TOML as well
        print(f"{json.dumps(table)} = {{ key = {json.dumps(key)} }}" if key else f"{json.dumps(table)} = {{}}")
