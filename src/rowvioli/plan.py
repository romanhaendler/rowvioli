"""What a run does to the columns and the key of the mirror and its change log, decided before it changes anything
(decision 54), and what the comments on them say of earlier runs."""
import json
import re
from datetime import datetime

from . import target
from .channel import long
from .definition import RESERVED
from .reason import pasted
from .stage import unfit
from .target import COLUMNS, PRIMARY_KEY, literal, quote, sql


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
