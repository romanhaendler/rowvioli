"""Read and check the source files, fill in placeholders."""
import hashlib
import json
import os
import re
import tomllib
import unicodedata
from importlib.metadata import entry_points
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .target import check_address

UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
# a table may override these; its row carries them with the source's filled in
TABLE_SETTINGS = {"max_age": str, "log": bool, "max_delete_share": (int, float), "max_seconds": int, "at": list,
                  "timezone": str, "target_schema": str, "log_keep": str}
# settings of a table only, not of the source and not a connector option; `renamed` travels with the options
TABLE_ONLY = {"key": list, "changed_at": str, "target_table": str, "renamed": dict}
# the columns a change log and its history view carry beside the table's (decision 54)
RESERVED = ["_op", "_run", "_loaded_at", "_valid_from", "_valid_to"]
DEFAULTS = {"log": True, "max_delete_share": 0.5, "max_seconds": 3600}
SOURCE_SETTINGS = {"type": str, "connection": dict, "tables": dict, "parallel": int,
                   **TABLE_SETTINGS}
# what holds for the target as a whole, in the file PROJECT directly in the directory (decision 63), and the defaults
PROJECT, PROJECT_SETTINGS = "rowvioli.toml", {"max_running": int, "runs_keep": str}
PROJECT_DEFAULTS = {"max_running": 20, "runs_keep": "90d"}
RANGES = {"parallel": (lambda v: v >= 1, "at least 1"), "max_running": (lambda v: 1 <= v <= 10000, "between 1 and 10000"),
          "max_delete_share": (lambda v: 0 <= v <= 1, "between 0 and 1"),
          "max_seconds": (lambda v: v > 0, "greater than 0")}
KINDS = {str: "a string", bool: "true or false", int: "a whole number", (int, float): "a number", dict: "a table",
         list: "a list"}
# `$NAME`, `$$`, or a `$` that is neither (group 1 is None)
PLACEHOLDER = re.compile(r"\$(\$|[A-Z][A-Z0-9_]*)?")
# group 1 is the user info of a URL: `scheme://user:password@`
USERINFO = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://(?:([^/?#]*)@)?")
# C0, DEL, C1, and U+2028/2029, where splitlines() splits; a name with one is nothing a person types in SQL
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def clean(where, setting, name, invisible=False):
    """Fails on a control character in a name of the definition, showing it as an escape (decision 39). With
    `invisible`, a format character too (category Cf: zero width, U+202E, U+FEFF), which can show a name reversed."""
    def bad(c):
        return "control" if CONTROL.match(c) else "format" if invisible and unicodedata.category(c) == "Cf" else None
    if kind := next(filter(None, map(bad, name)), None):
        shown = "".join((f"\\x{ord(c):02x}" if ord(c) < 256 else f"\\u{ord(c):04x}") if bad(c) else c for c in name)
        raise SystemExit(f"{where}: {setting} {shown} holds a {kind} character")


def parsed(path, label):
    try:
        with open(path, "rb") as f:  # TOML is UTF-8, whatever the platform's encoding is
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"{label}: {e}")
    except UnicodeDecodeError:
        raise SystemExit(f"{label}: cannot be read: it is not UTF-8; save it as UTF-8") from None
    except OSError as e:
        raise SystemExit(f"{label}: cannot be read: {e.strerror}")


def project(directory):
    """The settings of rowvioli.toml, one it leaves out with its default; None without the file or without a
    setting in it. A table in it is a source, as in every file."""
    path = Path(directory, PROJECT)
    if not os.path.lexists(path):
        return None
    given = {k: v for k, v in parsed(path, PROJECT).items() if not isinstance(v, dict)}
    for k in given.keys() - PROJECT_SETTINGS.keys():
        clean(PROJECT, "setting", k)
        raise SystemExit(f"{PROJECT}: {k} is not a setting; it knows {' and '.join(PROJECT_SETTINGS)}")
    settings(given, PROJECT_SETTINGS, PROJECT)
    if "runs_keep" in given:
        interval(given["runs_keep"], PROJECT, "runs_keep")
        if seconds(given["runs_keep"]) < 31 * 86400:
            raise SystemExit(f"{PROJECT}: runs_keep must be at least 31d: the freshness view reads the runs of a month")
    return PROJECT_DEFAULTS | given if given else None


def read(directory, env=None, only=None):
    """Reads and checks every *.toml in the directory and its subfolders. With env, the placeholders of each
    connection are filled in from it; without, they are only checked. With `only`, just that source's are filled:
    `list` needs no other source's secrets. Returns (sources, tables, hash of the definition)."""
    if not Path(directory).is_dir():
        raise SystemExit(f"{directory} is not a directory")
    whole, sources, tables, names = {}, [], [], {}
    files = toml_files(directory)
    if not files:
        raise SystemExit(f"{directory} holds no source files (*.toml): write one, as the README shows with "
                         "sources/erp.toml; applying none would disable every table")
    for path in files:
        label = path.relative_to(directory).as_posix()
        if label == PROJECT:
            project(directory)
        for name, s in parsed(path, label).items():
            if name in PROJECT_SETTINGS and not isinstance(s, dict):
                if label == PROJECT:
                    continue
                raise SystemExit(f"{label}: {name} belongs in {PROJECT}, directly in the directory of the definition")
            clean(label, "source name", name, invisible=True)
            where = f"{label}: {name}"
            if name in whole:
                raise SystemExit(f"{where}: source {name} is defined twice")
            whole[name] = s
            settings(s, SOURCE_SETTINGS, where)
            typos(s, where)
            if isinstance(s.get("type"), str):
                clean(where, "type", s["type"], invisible=True)
                type_slip(s["type"], where)
            for k in s.keys() - SOURCE_SETTINGS.keys():
                clean(where, "option", k)
            for k in TABLE_ONLY.keys() & s.keys():  # one table's, so no default for all, no connector option either
                raise SystemExit(f"{where}: {k} belongs to a table, not to the source")
            for required in ("type", "max_age", "connection", "tables"):
                if required not in s:
                    raise SystemExit(f"{where}: {required} is missing")
            interval(s["max_age"], where)
            sources.append({"name": name, "type": s["type"], "parallel": s.get("parallel", 2),
                            "options": ordered({k: v for k, v in s.items() if k not in SOURCE_SETTINGS}),
                            "connection": fill(s["connection"], f"{where}: connection",
                                              env if only in (None, name) else None)})
            url = sources[-1]["connection"].get("url") if s["type"] == "postgres" else None
            # what every run and `list` refuse; a placeholder left unfilled (`$`) is not known here
            if isinstance(url, str) and not url.startswith("$"):
                from .connectors import postgres  # its sentence, without connecting
                if sentence := postgres.refused(url):
                    raise SystemExit(f"{where}: connection.url: {sentence}")
            for table, t in s["tables"].items():
                clean(where, "source table", table)
                spot = f"{where}: {table}"
                settings(t, {**TABLE_SETTINGS, **TABLE_ONLY}, spot)
                typos(t, spot)
                for k in t.keys() - TABLE_SETTINGS.keys() - TABLE_ONLY.keys():
                    clean(spot, "option", k)
                for k in (SOURCE_SETTINGS.keys() - TABLE_SETTINGS.keys()) & t.keys():
                    raise SystemExit(f"{spot}: {k} belongs to the source, not to a table")
                if s["type"] == "file" and ("*" in table or "?" in table) and "target_table" not in t:
                    raise SystemExit(f"{spot}: a pattern needs target_table, since no table name follows from it")
                key = t.get("key")
                if key is not None and not (key and all(isinstance(c, str) and c for c in key)):
                    raise SystemExit(f"{spot}: key must be a list of column names")
                if len(set(key or [])) < len(key or []):
                    raise SystemExit(f"{spot}: key must name each column once")
                for c in key or []:
                    clean(spot, "key", c)
                if (changed_at := t.get("changed_at")) is not None:  # decision 61
                    clean(spot, "changed_at", changed_at)
                    if not changed_at or not key:
                        raise SystemExit(f"{spot}: changed_at must name a column" if not changed_at else
                                         f"{spot}: changed_at needs a key, by which a row that changed finds the one "
                                         "it replaces in the mirror")
                    if s["type"] in ("file", "rest"):
                        raise SystemExit(f"{spot}: changed_at has no effect: the {s['type']} connector reads every row "
                                         "on every run; postgres and odbc read what changed")
                renamed = t.get("renamed", {})  # new name = "old name" (decision 54)
                if not all(isinstance(old, str) and old and new for new, old in renamed.items()) \
                        or len(set(renamed.values())) < len(renamed):
                    raise SystemExit(f'{spot}: renamed must be a table of new = "old" column names, each old one once')
                for c in [*renamed, *renamed.values()]:
                    clean(spot, "renamed", c)
                if reserved := [n for n in renamed if n in RESERVED]:
                    raise SystemExit(f"{spot}: renamed {reserved[0]}: the program keeps this name for the change log "
                                     "and the history view")
                # a file's extension is not a name part: `customers.csv` becomes `customers`; a last part in double
                # quotes may hold a dot: `hv."v1.2"` becomes `v1.2`
                last = re.search(r'"((?:[^"]|"")*)"$|[^.]*$', table)
                target = t["target_table"] if "target_table" in t else (
                    Path(table).stem if s["type"] == "file" else
                    last[0] if last[1] is None else last[1].replace('""', '"')).lower()
                schema = t.get("target_schema", s.get("target_schema", f"raw_{name}"))
                clean(spot, "target_schema", schema, invisible=True)
                clean(spot, "target_table", target, invisible=True)
                # Postgres cuts names at 63 bytes; the change log and the history view add `__log`, `__history`
                if len(schema.encode()) > 63:
                    raise SystemExit(f"{spot}: target_schema {schema} is longer than 63 bytes")
                if len(target.encode()) > 54:
                    raise SystemExit(f"{spot}: target table {target} is longer than 54 bytes")
                if not schema or not target or schema == "_rowvioli":
                    raise SystemExit(f"{spot}: target_schema and target_table must not be empty, "
                                     "and the schema must not be _rowvioli")
                if schema.startswith("pg_") or schema == "information_schema":  # Postgres refuses to create pg_*
                    raise SystemExit(f"{spot}: target_schema {schema} is a schema of Postgres itself: the schemas pg_* "
                                     "and information_schema are its own")
                for suffix in ("", "__log", "__history"):
                    if (schema, target + suffix) in names:
                        first_path, first = names[schema, target + suffix]
                        both = (f"{first_path}: {first} and {label}: {name}: {table}" if first_path != label
                                else f"{label}: {first} and {name}: {table}")
                        raise SystemExit(f"{both} both become {schema}.{target + suffix}; "
                                         "set target_table at one of them")
                    names[schema, target + suffix] = label, f"{name}: {table}"
                if s["type"] == "rest" and not str(t.get("path", s.get("path", "/"))).startswith("/"):
                    raise SystemExit(f"{spot}: path must start with /")
                # no default zone: 14:00 that silently means UTC is found in production (decision 36)
                times = {k: t.get(k, s.get(k)) for k in ("at", "timezone")}
                if times["at"] and not times["timezone"]:
                    raise SystemExit(f"{spot}: at needs a timezone, from the table or the source")
                if changed_at and times["at"] is None:  # decision 64: a deletion nobody will see is said, not found out
                    raise SystemExit(f"{spot}: changed_at needs at, since a row the source deleted leaves the mirror only "
                                     'when the whole table is read: at = ["02:00"] with a timezone reads it whole every '
                                     "night; at = [] says that the source deletes none, or that somebody asks for the "
                                     f"whole read (rowvioli run {name} {table})")
                keep = t.get("log_keep", s.get("log_keep"))  # story 37: a setting without effect is a mistake
                if keep is not None and not (key and t.get("log", s.get("log", DEFAULTS["log"]))):
                    raise SystemExit(f"{spot}: log_keep has no effect: the table keeps no change log, since "
                                     + ("it has no key" if not key else "log = false"))
                tables.append({"source": name, "source_table": table, "target_schema": schema,
                               "target_table": target, "key": key, "changed_at": changed_at,
                               "max_age": interval(t.get("max_age", s["max_age"]), spot),
                               **{k: t.get(k, s.get(k, DEFAULTS[k])) for k in DEFAULTS},
                               **times, "log_keep": keep if keep is None else interval(keep, spot, "log_keep"),
                               "options": ordered({k: v for k, v in t.items() if k not in TABLE_SETTINGS
                                                   and (k not in TABLE_ONLY or k == "renamed")})})
    if not whole and Path(directory, PROJECT) in files:
        raise SystemExit(f"{directory} holds no source, only {PROJECT}: applying it would disable every table")
    # of the text as written: placeholders stay unfilled, so the hash says nothing about a secret
    digest = hashlib.sha256(json.dumps(whole, sort_keys=True, default=str).encode()).hexdigest()
    return sources, tables, digest


def toml_files(directory):
    """Every *.toml below the directory, sorted by path (a message names the first of two). A folder that cannot be
    read stops, since skipping it would disable its sources. Links to folders are not followed. A folder or a dangling
    link named *.toml is listed too: it cannot be read as a file, which stops there."""
    def unreadable(e):
        raise SystemExit(f"{e.filename}: cannot be read: {e.strerror}; make it readable, or keep the definition in a "
                         "folder of its own, since every folder below it is read")
    return sorted(Path(root, name) for root, dirs, names in os.walk(directory, onerror=unreadable)
                  for name in [*dirs, *names] if name.endswith(".toml"))


def ordered(options):
    """jsonb forgets the order of a table's keys, so `columns` is stored as pairs (the REST mirror follows its order)."""
    return {k: list(v.items()) if k == "columns" and isinstance(v, dict) else v for k, v in options.items()}


def unordered(options):
    """The options as the connector gets them, from what ordered() made of them: a dict under `columns` was stored as
    pairs, any other value there as written."""
    c = options.get("columns")
    return {**options, "columns": dict(c)} if isinstance(c, list) and all(
        isinstance(p, (list, tuple)) and len(p) == 2 for p in c) else dict(options)


def settings(block, known, where):
    """Checks that a source or table is a table and that its known settings have the right kind of value."""
    if not isinstance(block, dict):
        raise SystemExit(f"{where}: must be a table")
    for k, kind in known.items():
        # bool is a subclass of int, so true must not pass as a whole number and 1 not as true
        if k in block and (not isinstance(block[k], kind) or isinstance(block[k], bool) != (kind is bool)):
            raise SystemExit(f"{where}: {k} must be {KINDS[kind]}")
        if k in block and k in RANGES and not RANGES[k][0](block[k]):
            raise SystemExit(f"{where}: {k} must be {RANGES[k][1]}")
    for time in block.get("at", []):
        if not (isinstance(time, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", time)):
            raise SystemExit(f"{where}: at {time!r} is not a time HH:MM from 00:00 to 23:59")
    if "timezone" in block:
        try:
            ZoneInfo(block["timezone"])
        except (KeyError, ValueError, OSError):  # not found, not a zone's name, a directory
            raise SystemExit(f"{where}: timezone {block['timezone']!r} is not a time zone")


def edits(a, b):
    """Edit distance of two words (insert, delete, replace, swap of two neighbours)."""
    d = [[i] + [0] * len(b) for i in range(len(a) + 1)]
    d[0] = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def typos(block, where):
    """A key that is no setting but a typo of one would silently go to the connector as an option: one edit from
    a setting under 6 letters, two from 6 (`sep` is two edits from `key`, so it stays an option)."""
    known = SOURCE_SETTINGS.keys() | TABLE_ONLY.keys()
    for k in block.keys() - known:
        for setting in known:
            if edits(k, setting) <= (2 if len(setting) >= 6 else 1):
                raise SystemExit(f"{where}: {k} is not a setting; did you mean {setting}? "
                                 "(other keys go to the connector as options)")


def type_slip(type, where):
    """apply does not know the connectors (decision 22), but a near miss of a built-in name that no installed
    connector bears is a slip. An installed type always passes, so a connector of one's own can be named alike."""
    if type in {e.name for e in entry_points(group="rowvioli.connectors")}:
        return
    for built_in in ("postgres", "file", "odbc", "rest"):
        if edits(type, built_in) <= 1 or (type, built_in) == ("postgresql", "postgres"):
            raise SystemExit(f"{where}: type {type} is not installed here; did you mean {built_in}? A connector of "
                             f"your own passes once it is installed where apply runs")


def interval(value, where, setting="max_age"):
    m = re.fullmatch(r"([1-9][0-9]*)([smhd])", value)
    if m and len(m[1]) > 6:  # 999999d is 2,700 years; far more and the status view's now() plus it overflows
        raise SystemExit(f"{where}: {setting} {value!r} is too long: at most 6 digits")
    if not m:
        raise SystemExit(f"{where}: {setting} {value!r} is not a whole number above 0 of the digits 0 to 9 with s, m, "
                         "h or d")
    return f"{m[1]} {UNITS[m[2]]}"


def seconds(value):
    """The seconds of a duration that interval() took."""
    return int(value[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[value[-1]]


def duration(seconds):
    """Seconds as a person reads them, the largest two units: `5m`, `1h 3m`. For the status, not for the definition."""
    parts = []
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size and len(parts) < 2:
            parts.append(f"{seconds // size}{unit}")
            seconds %= size
    return " ".join(parts) or "0s"


def fill(template, where, env):
    """`$NAME` from env, `$$` a literal `$`, in every string of the connection, also nested ones. A value landing
    in the user info of a URL is percent-encoded (decision 32). Without env, the placeholders are only checked. No
    value ever appears in an error."""
    if isinstance(template, dict):
        return {k: fill(v, f"{where}.{k}", env) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, where, env) for v in template]
    if not isinstance(template, str):
        return template
    url = USERINFO.match(template)
    userinfo_end = url.end(1) if url and url[1] is not None else -1

    def sub(m):
        if m[1] is None:
            raise SystemExit(f"{where}: a $ must start a placeholder like $NAME or be written $$")
        if m[1] == "$" or env is None:
            return "$"
        if m[1] not in env:
            raise SystemExit(f"{where}: variable {m[1]} is not set")
        return quote(env[m[1]], safe="") if m.start() < userinfo_end else env[m[1]]
    filled = PLACEHOLDER.sub(sub, template)
    if filled.startswith(("postgresql://", "postgres://")):  # a password that breaks it (ticket 17)
        check_address(filled, where, ", or come from a variable ($NAME), which apply encodes")
    return filled
