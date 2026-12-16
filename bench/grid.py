"""A grid of runs: which server or database settings make a run markedly slower, and where its time goes.

    uv run bench/grid.py --image postgres:16 --rows 1000000 --profiles all --shapes narrow,keyless,wide,small --out grid.jsonl
    uv run bench/grid.py --report grid.jsonl [more.jsonl ...]

One throwaway container for the whole invocation. Per profile a fresh target database whose settings are set with
ALTER DATABASE; per shape the phases first, unchanged and changed (small: first and five times unchanged). One
JSON line per run. Not part of the tests or of CI; the full grid takes hours.
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

import psycopg
from psycopg import sql

NARROW_COLS = """id bigint PRIMARY KEY, linenr int, part bigint, supp bigint, qty numeric(12,2), price numeric(12,2),
  disc numeric(4,2), tax numeric(4,2), flag text, status text, ship date, commitd date, receipt date, instr text,
  mode text, comment text"""
NARROW_ROW = """g, g%7, g*3, g*5, (g%50)::numeric, (g%100000)/100.0, 0.05, 0.08, 'N', 'O',
  date '2020-01-01'+(g%2000)::int, date '2020-01-01'+(g%1900)::int, date '2020-01-01'+(g%2100)::int,
  'DELIVER IN PERSON', 'TRUCK', md5(g::text)"""
NARROW_NEW = "g, 1, 1, 1, 1, 1, 0, 0, 'N', 'O', current_date, current_date, current_date, 'x', 'y', 'new'"

WIDE_COLS = ", ".join(["id bigint PRIMARY KEY"] + [f"i{k} int" for k in range(1, 100)]
                      + [f"n{k} numeric(12,2)" for k in range(1, 101)] + [f"t{k} text" for k in range(1, 101)])
WIDE_ROW = ", ".join(["g"] + [f"(g+{k})%1000" for k in range(1, 100)] + [f"((g+{k})%100000)/100.0" for k in range(1, 101)]
                     + [f"substr(md5(g::text||'{k}'),1,8)" for k in range(1, 101)])

# shape -> (columns, row expression, new-row expression, the update of the change set, rows divisor)
TABLES = {
    "narrow": (NARROW_COLS, NARROW_ROW, NARROW_NEW, "comment = 'changed'", 1),
    "wide": (WIDE_COLS, WIDE_ROW, WIDE_ROW, "t100 = 'changed!'", 10),
    "small": (NARROW_COLS, NARROW_ROW, NARROW_NEW, None, None),
}
# shape -> (source, table of the source, key)
SOURCES = {"narrow": ("narrow", "narrow", True), "keyless": ("keyless", "narrow", False),
           "wide": ("wide", "wide", True), "small": ("small", "small", True)}

DEFINITION = """
[%(s)s]
type    = "postgres"
max_age = "1d"
connection = { url = "%(url)s" }
tables = { %(t)s = { %(key)smax_seconds = 900 } }
"""

STEPS = """
SELECT coalesce(sum(total_exec_time) FILTER (WHERE query LIKE 'COPY%FROM STDIN%'), 0) / 1000,
       coalesce(sum(total_exec_time) FILTER (WHERE query LIKE 'CREATE TEMP TABLE _diff%'), 0) / 1000,
       coalesce(sum(total_exec_time) FILTER (WHERE query ~ '^(CREATE TABLE|ALTER TABLE|INSERT INTO|DELETE FROM|COMMIT)'
                                               AND query !~ '_rowvioli'), 0) / 1000,
       coalesce(sum(total_exec_time), 0) / 1000, coalesce(sum(calls), 0)
  FROM pg_stat_statements WHERE dbid = (SELECT oid FROM pg_database WHERE datname = 'DB')
   AND query NOT LIKE '%pg_stat_statements%'
"""
TOP = """
SELECT left(query, 100), total_exec_time / 1000, calls FROM pg_stat_statements
 WHERE dbid = (SELECT oid FROM pg_database WHERE datname = 'DB') AND query NOT LIKE '%pg_stat_statements%'
 ORDER BY total_exec_time DESC LIMIT 6
"""

PROFILES = {
    "default": {},
    "analyzed": {"analyze": True},
    "work_mem_64kB": {"work_mem": "64kB"}, "work_mem_64MB": {"work_mem": "64MB"}, "work_mem_1GB": {"work_mem": "1GB"},
    "temp_buffers_min": {"temp_buffers": "800kB"}, "temp_buffers_1GB": {"temp_buffers": "1GB"},
    "hash_mem_1": {"hash_mem_multiplier": 1},
    "maint_mem_1MB": {"maintenance_work_mem": "1MB"},
    "stats_1": {"default_statistics_target": 1, "analyze": True},
    "stats_10000": {"default_statistics_target": 10000, "analyze": True},
    "rpc_1": {"random_page_cost": 1}, "rpc_100": {"random_page_cost": 100}, "spc_100": {"seq_page_cost": 100},
    "cpu_costs_high": {"cpu_tuple_cost": 1, "cpu_operator_cost": 1, "cpu_index_tuple_cost": 1},
    "cache_small": {"effective_cache_size": "8MB"},
    "parallel_0": {"max_parallel_workers_per_gather": 0},
    "parallel_free": {"parallel_setup_cost": 0, "parallel_tuple_cost": 0, "min_parallel_table_scan_size": 0,
                      "min_parallel_index_scan_size": 0, "max_parallel_workers_per_gather": 4},
    "parallel_debug": {"debug_parallel_query": "on", "force_parallel_mode": "on"},
    "sync_commit_off": {"synchronous_commit": "off"},
    "wal_compression": {"wal_compression": "on"},
    "commit_delay": {"commit_delay": 100000, "commit_siblings": 0},
    "log_all": {"log_statement": "all", "log_min_duration_statement": 0, "log_duration": "on"},
    "log_debug": {"log_min_messages": "debug2"},
    "auto_explain": {"session_preload_libraries": "auto_explain", "auto_explain.log_min_duration": 0,
                     "auto_explain.log_analyze": "on", "auto_explain.log_timing": "on",
                     "auto_explain.log_buffers": "on", "auto_explain.log_nested_statements": "on"},
    "track_all": {"track_io_timing": "on", "track_functions": "all", "track_wal_io_timing": "on"},
    "collapse_1": {"join_collapse_limit": 1, "from_collapse_limit": 1},
    "geqo_low": {"geqo_threshold": 2},
    "generic_plans": {"plan_cache_mode": "force_generic_plan"},
    "cursor_fraction_1": {"cursor_tuple_fraction": 1},
    "enable_rest_off": {k: "off" for k in (
        "enable_incremental_sort", "enable_memoize", "enable_gathermerge", "enable_parallel_hash",
        "enable_parallel_append", "enable_presorted_aggregate", "enable_partition_pruning",
        "enable_group_by_reordering", "enable_distinct_reordering", "enable_self_join_elimination")},
    "toast_lz4": {"default_toast_compression": "lz4"},
    "io_0": {"effective_io_concurrency": 0, "maintenance_io_concurrency": 0},
    "vacuum_cost": {"vacuum_cost_delay": "100ms", "vacuum_cost_limit": 1},
    "tiny": {"work_mem": "64kB", "temp_buffers": "800kB", "hash_mem_multiplier": 1, "maintenance_work_mem": "1MB"},
    "big": {"work_mem": "1GB", "temp_buffers": "1GB", "maintenance_work_mem": "1GB"},
}
# "analyze" is a flag of the profile, everything else a setting
PROFILES = {n: {"analyze": p.pop("analyze", False), "settings": p} for n, p in PROFILES.items()}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def query(url, text, params=None):
    with psycopg.connect(url, autocommit=True) as c:
        cur = c.execute(text, params)
        return cur.fetchall() if cur.description else None


def make_source(url, rows):
    """Two tables per shape (_a initial, _b after the change set) and the view the definition reads."""
    for shape, (cols, row, new, update, div) in TABLES.items():
        n = 100 if shape == "small" else rows // div
        query(url, f"CREATE TABLE {shape}_a ({cols}); INSERT INTO {shape}_a SELECT {row} FROM generate_series(1, {n}) g")
        if update:
            query(url, f"""CREATE TABLE {shape}_b (LIKE {shape}_a INCLUDING ALL); INSERT INTO {shape}_b SELECT * FROM {shape}_a;
                UPDATE {shape}_b SET {update} WHERE id % 100 = 0;
                DELETE FROM {shape}_b WHERE id % 1000 = 1;
                INSERT INTO {shape}_b SELECT {new} FROM generate_series({n} + 1, {n} + {n} / 1000) g""")
            query(url, f"VACUUM ANALYZE {shape}_b")
        query(url, f"VACUUM ANALYZE {shape}_a")
        query(url, f"CREATE VIEW {shape} AS SELECT * FROM {shape}_a")


def run_profile(args, server, server_version, settings_known, n, name, profile, out, shapes):
    db = f"t_{n}"
    target = f"{server}/{db}"
    applied = {}
    for guc, value in profile["settings"].items():
        # auto_explain.* is not in pg_settings before the library loads
        if guc in settings_known or guc.startswith("auto_explain."):
            applied[guc] = value
        else:
            log(f"  {name}: skipped {guc} (not in this server version)")
    if profile["settings"] and not applied:
        log(f"profile {name}: no applicable setting, skipped")
        return
    query(f"{server}/postgres", f'CREATE DATABASE "{db}"')
    try:
        query(target, "CREATE EXTENSION pg_stat_statements")
        for guc, value in applied.items():
            query(f"{server}/postgres", sql.SQL("ALTER DATABASE {} SET {} = {}").format(
                sql.Identifier(db), sql.SQL(guc), sql.Literal(str(value))))
        with tempfile.TemporaryDirectory() as dir:
            os.mkdir(f"{dir}/sources")
            for shape in shapes:
                s, t, keyed = SOURCES[shape]
                with open(f"{dir}/sources/{s}.toml", "w") as f:
                    f.write(DEFINITION % {"s": s, "url": f"{server}/source", "t": t,
                                          "key": 'key = ["id"], ' if keyed else ""})
            env = {**os.environ, "ROWVIOLI_TARGET_URL": target, "ROWVIOLI_KEY_FILE": f"{dir}/worker.key"}

            def rowvioli(*a, timeout=None):
                p = subprocess.run([args.rowvioli, *a], cwd=dir, env=env, capture_output=True, text=True,
                                   timeout=timeout)
                if p.returncode:
                    raise RuntimeError(f"rowvioli {' '.join(a)} failed: {p.stdout}{p.stderr}")
                return p.stdout

            rowvioli("init")
            rowvioli("key", "new")
            rowvioli("apply", "sources/")
            for shape in shapes:
                s, t, _ = SOURCES[shape]
                base = "narrow" if shape == "keyless" else shape
                phases = ["first"] + ["unchanged"] * 5 if shape == "small" else ["first", "unchanged", "changed"]
                for phase in phases:
                    query(f"{server}/source", f"CREATE OR REPLACE VIEW {t} AS SELECT * FROM {base}_{'b' if phase == 'changed' else 'a'}")
                    query(target, "SELECT pg_stat_statements_reset()")
                    rec = {"label": args.label, "image": args.image, "server_version": server_version,
                           "rows": args.rows, "profile": name, "shape": shape, "phase": phase, "error": None}
                    log(f"  {name} {shape} {phase}")
                    t0 = time.time()
                    answer = {}
                    try:
                        answer = json.loads(rowvioli("run", s, t, "--slots", "1", timeout=1000))
                        table = next(iter(answer.get("tables", {}).values()), {})
                        answer.update(inserted=table.get("inserted"), updated=table.get("updated"),
                                      deleted=table.get("deleted"))
                        if table.get("status") != "ok":
                            rec["error"] = json.dumps(answer)[:300]
                    except subprocess.TimeoutExpired:
                        rec["error"] = "timeout after 1000 s"
                    except Exception as e:  # a failed run is a result, not the end of the grid
                        rec["error"] = str(e)[:300]
                    rec["wall"] = time.time() - t0
                    [(fill, diff, publish, total, calls)] = query(target, STEPS.replace("'DB'", f"'{db}'"))
                    rec.update(seconds=answer.get("seconds"), fill=fill, diff=diff, publish=publish,
                               other=total - fill - diff - publish, calls=int(calls),
                               top=[[q, sec, c] for q, sec, c in query(target, TOP.replace("'DB'", f"'{db}'"))],
                               inserted=answer.get("inserted"), updated=answer.get("updated"),
                               deleted=answer.get("deleted"))
                    out.write(json.dumps(rec) + "\n")
                    out.flush()
                    if profile["analyze"]:
                        query(target, "ANALYZE")
                    if rec["error"]:
                        log(f"  error: {rec['error'][:100]}")
                        break
    finally:
        query(f"{server}/postgres", f'DROP DATABASE "{db}" WITH (FORCE)')


def grid(args):
    out = open(args.out, "a")
    names = list(PROFILES) if args.profiles == "all" else args.profiles.split(",")
    for n in names:
        if n not in PROFILES:
            raise SystemExit(f"unknown profile {n}")
    shapes = args.shapes.split(",")
    if "keyless" in shapes and "narrow" not in shapes:
        raise SystemExit("keyless reads the view of narrow: give narrow as well")
    shapes = [s for s in SOURCES if s in shapes]  # narrow before keyless
    cname = f"rowvioli-grid-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--name", cname, "--label", "rowvioli-test", "--cpus", "2", "--memory", "4g",
                    "--shm-size", "1g", "-e", "POSTGRES_PASSWORD=x", "-p", "127.0.0.1::5432", args.image,
                    "-c", "shared_preload_libraries=pg_stat_statements", "-c", "max_connections=200",
                    "-c", "autovacuum=off"], check=True, capture_output=True)
    try:
        port = subprocess.run(["docker", "port", cname, "5432/tcp"], check=True, capture_output=True,
                              text=True).stdout.split()[0].rsplit(":", 1)[1]
        server = f"postgresql://postgres:x@127.0.0.1:{port}"
        for _ in range(240):  # TCP opens only after initdb
            try:
                query(server + "/postgres", "SELECT 1")
                break
            except psycopg.OperationalError:
                time.sleep(0.5)
        [(version,)] = query(server + "/postgres", "SHOW server_version")
        known = {r[0] for r in query(server + "/postgres", "SELECT name FROM pg_settings")}
        log(f"container {cname}, server {version}; creating the source ({args.rows:,} rows)")
        query(server + "/postgres", "CREATE DATABASE source")
        make_source(server + "/source", args.rows)
        for i, name in enumerate(names):
            log(f"profile {name} ({i + 1}/{len(names)})")
            run_profile(args, server, version, known, i, name, PROFILES[name], out, shapes)
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", cname], capture_output=True)


COLUMNS = [(s, p) for s in ("narrow", "keyless", "wide") for p in ("first", "unchanged", "changed")] + \
          [("small", "first"), ("small", "unchanged")]


def report(files):
    recs = [json.loads(line) for f in files for line in open(f) if line.strip()]
    groups = {}
    for r in recs:
        groups.setdefault((r["label"], r["image"]), []).append(r)
    cell = lambda rs: ("ERR" if any(r["error"] for r in rs) else statistics.median(r["seconds"] for r in rs)) if rs else None
    for (label, image), rs in groups.items():
        by = {}
        for r in rs:
            by.setdefault((r["profile"], r["shape"], r["phase"]), []).append(r)
        profiles = list(dict.fromkeys(r["profile"] for r in rs))
        cols = [c for c in COLUMNS if any((p, *c) in by for p in profiles)]
        print(f"\n### {label or '(no label)'} on {image} (server {rs[0]['server_version']}, {rs[0]['rows']:,} rows), seconds\n")
        print("| profile | " + " | ".join(f"{s} {p}" for s, p in cols) + " |\n|---|" + "---|" * len(cols))
        base = {c: cell(by.get(("default", *c))) for c in cols}
        for p in profiles:
            row = []
            for c in cols:
                v = cell(by.get((p, *c), []))
                digits = 2 if c[0] == "small" else 1
                if v is None:
                    row.append("")
                elif v == "ERR":
                    row.append("ERR")
                else:
                    b = base[c]
                    ratio = f" ({v / b:.2f}x)" if isinstance(b, float) and b > 0 and (v / b >= 1.3 or v / b <= 0.75) else ""
                    row.append(f"{v:.{digits}f}{ratio}")
            print(f"| {p} | " + " | ".join(row) + " |")
        print("\nProfile default, by phase (seconds)\n")
        fields = ("wall", "seconds", "fill", "diff", "publish", "other", "calls")
        print("| shape phase | " + " | ".join(fields) + " |\n|---|" + "---|" * len(fields))
        for c in cols:
            d = by.get(("default", *c))
            if d:
                print(f"| {c[0]} {c[1]} | " + " | ".join(
                    "ERR" if any(r["error"] for r in d) and f == "seconds" else
                    f"{statistics.median(r[f] or 0 for r in d):.{0 if f == 'calls' else 2}f}" for f in fields) + " |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", nargs="+", metavar="FILE")
    ap.add_argument("--image", default="postgres:16")
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--profiles", default="all")
    ap.add_argument("--shapes", default="narrow,keyless,wide,small")
    ap.add_argument("--out")
    ap.add_argument("--rowvioli", default=shutil.which("rowvioli", path=os.path.dirname(sys.executable)))
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    if args.report:
        return report(args.report)
    if not args.out:
        raise SystemExit("--out FILE.jsonl is required")
    grid(args)


if __name__ == "__main__":
    main()
