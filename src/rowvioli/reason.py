"""The reason of a failure as it is stored, shown and logged: without a secret of a connection, without a value of a row."""
import os
import re
import sys
import unicodedata
from urllib.parse import unquote

import adbc_driver_manager

from .definition import CONTROL


# the password of an ODBC connection string: `PWD=secret` or `PWD={se;cret}` with `}}` for a `}`
ODBC_PASSWORD = re.compile(r"(?:^|;)\s*(?:PWD|Password)\s*=\s*(\{(?:[^}]|\}\})*\}|[^;]*)", re.I)


def url_password(url):
    """The password of a URL; urlsplit refuses a `[` in the host part (Invalid IPv6 URL), so the user info is cut by
    hand. Without an @host after it, what follows the first colon if it is no port: the driver reads user:password as
    host:port and quotes the port it cannot read (a URL a version of before stored, check_address refuses it now)."""
    authority = re.split(r"[/?#]", url.partition("://")[2])[0]
    userinfo, at, _ = authority.rpartition("@")
    _, colon, port = authority.rsplit("]", 1)[-1].partition(":") if not at and "," not in authority else ("", "", "")
    return userinfo.partition(":")[2] or (port if colon and not re.fullmatch("[0-9]*", port) else None) or None


# the values of a connection that stay readable in a reason: a file source's directory, region and endpoint are no
# secret, and a reason without them is not readable (decision 47)
READABLE = {"file": ("path", "region", "endpoint")}


def connection_values(value, readable=()):
    """Every text of a connection, and the password of a URL or an ODBC string in it as written and decoded, since a
    driver may quote either (docs/connections.md "What happens to the decrypted connection")."""
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in connection_values(v) if k not in readable or s != v]
    if isinstance(value, list):
        return [s for v in value for s in connection_values(v)]
    if not isinstance(value, str):
        return []
    password = url_password(value) if "://" in value else None
    odbc = [m[1].strip() for m in ODBC_PASSWORD.finditer(value)]
    return ([value] + ([password, unquote(password)] if password else [])
            + odbc + [p[1:-1].replace("}}", "}") for p in odbc if p.startswith("{")])


def target_secrets():
    """The password of the target's URL, written and decoded: its user and host stay readable in an error."""
    password = url_password(os.environ.get("ROWVIOLI_TARGET_URL") or "")
    return [password, unquote(password)] if password else []


# what ADBC and nanoarrow put before the server's message: the call that failed with its errno and Arrow's status,
# the statement (its SQL may hold quotes and lines); a source's error while its rows are read
WRAPPER = re.compile(r"^(?:[A-Z_]+: )?(?:\[libpq\] )?(?:Execution error \[PGRES_[A-Z_]+\]: )?"
                     r"(?:nanoarrow call failed: )?(?:[A-Za-z]+\(.*?\) = \(\d+\) [^.]*\. [A-Za-z ]+: )?"
                     r"(?:Failed to (?:prepare query|execute query(?: '.*?')?|execute prepared statement|execute COPY statement): )?"
                     r"(?:PGRES_[A-Z_]+ )?(?:(?:ERROR|FATAL):\s+)?", re.S)


# a value quoted in a message without a SQLSTATE, a connector's of one's own say: last, after a colon (`invalid input
# syntax for type integer: "abc"`), or before `is out of range` (`value "…"`, bare for a float), as Postgres quotes them
VALUE = re.compile(r'(?<=: )"[^\n]*"\r?$|(?:^|(?<=\s))"[^\n]*"(?= is out of range)')
# where a value of these forms opens, and the words that follow its end: a line kept that ends before them is cut
# inside it (the first quote of `value "` opens it: a name before, `relation "orders"`, does not)
OPENS = [(re.compile(o), re.compile(c, re.M)) for o, c in (
    (r'(?:^|(?<=\bvalue ))"', r'" is out of range'), (r'(?<=: )"', r'"\r?$'))]


def unclosed(line, q):
    """Where a text quoted in q opens in the line without a quote that closes it after, or None: it opens after a space
    or a sign (`'Anna`, `(1, 'Anna`; not the apostrophe of `can't`) and closes before one or the end."""
    at, opening, closing = 0, re.compile(rf"(?:^|(?<=[\s(\[{{,=:])){q}"), re.compile(rf"{q}(?!\w)")
    while o := opening.search(line, at):
        if not (c := closing.search(line, o.end())):
            return o.start()
        at = c.end()
    return None


# the types whose text Python or Arrow builds from the value they could not take (int(), fromisoformat, a decode, a
# cast, json, a library's lookup such as ZoneInfo's): whatever its words, which no list of forms can know, such a
# message is withheld whole (decision 54, item 8). Arrow's ArrowTypeError is a TypeError that quotes the value too;
# Python's own TypeError names types. A KeyError or IndexError is shown: in a connector it is the common slip of a
# field's name, `row["city"]`, more than a lookup of a value
DATA = (ValueError, ArithmeticError, LookupError)


def data(e, exception):
    """The name of the type of `e` where it is one of DATA but a plain KeyError or IndexError, or Arrow's
    ArrowTypeError, or of the one the traceback a driver relays ends in (`exception`, its last line); else None. One
    whose type ADBC cut away, or that names a class of a module not loaded, counts as one, named `an exception`."""
    raised = type(e)
    if exception and not isinstance(e, DATA):
        module, _, name = re.match(r"[\w.]*", exception)[0].rpartition(".")
        raised = getattr(sys.modules.get(module or "builtins"), name, None)
        if not isinstance(raised, type):
            return "an exception"
    return raised.__name__ if issubclass(raised, DATA) and raised not in (KeyError, IndexError) or any(
        c.__name__ == "ArrowTypeError" for c in raised.__mro__) else None


def masked(line, at):
    """The line with what follows `at` hidden, in the quotes that open it there."""
    q = line[at] if line[at] in "\"'" else ""
    return line[:at] + f"{q}***{q}"
# the SQLSTATE in arrow-odbc's text of a driver's diagnostic record, the ODBC standard's for every driver
# (`ODBC emitted an error calling 'SQLExecDirect': State: 22P02, Native error: 1, Message: ...`); a driver that sets
# none leaves five NULs there. Before it the ODBC call that failed: a failure to connect (SQLDriverConnect) comes before
# any row and is shown, whatever its SQLSTATE (the driver manager's `Can't open lib` is a 01000)
ODBC_STATE = re.compile(r"(?:\bcalling '(\w+)':\s*)?\bState: ([^,]{5}), Native error: (-?\d+), Message: ")
OWN = os.path.dirname(os.path.abspath(__file__)) + os.sep  # the program's code, its shipped connectors among it


# what a run process that may start no further thread or process says, Python's `can't start new thread` or EAGAIN
LIMIT = ("a limit of processes or threads stopped the run process; raise it (a container's pids limit, TasksMax of a "
         "systemd unit, ulimit -u)")
# the role of the program's sessions in the target, as target.connect read it: the role a GRANT to paste names
ROLE = None
# the rights of a worker's role in _rowvioli (docs/operation.md "The target"); those on columns and columns__log are
# init's of version 4, said below
RIGHTS = {"sources": "SELECT", "tables": "SELECT, UPDATE", "meta": "SELECT", "status": "SELECT",
          "runs": "SELECT, INSERT, UPDATE", "freshness": "SELECT"}
SEQUENCES = "(?:sources_id|tables_id|runs_run)_seq"  # the identities of _rowvioli
# what one that may open no further file says, EMFILE
NOFILE = ("a limit of open files stopped the run process; raise it (ulimit -n, LimitNOFILE of a systemd unit, a "
          "container's nofile ulimit)")


def unseen(c):
    """A control character, or a format character (Cf: U+202E, zero width): a reason is read in psql or a dashboard
    too, where either would garble or hide its text, so it shows as ? there as on a terminal (story 22)."""
    return bool(CONTROL.match(c)) or unicodedata.category(c) == "Cf"


def plain(text):
    """The text with every control character (C0, DEL, C1) and format character (Cf: U+202E, zero width) as `?`: a
    table name or a reason quoting source data cannot clear the screen, set the title, forge a line or read reversed."""
    return "".join("?" if unseen(c) else c for c in text)


def pasted(name):
    """A name in a statement a reason gives to paste: quoted, and where it holds a character that does not show, with
    Unicode escapes (U&), so that the statement works when pasted and the reason stays one line. The prose of a reason
    names it as it is, with ? for such a character (plain)."""
    quoted = '"' + name.replace('"', '""') + '"'
    return quoted if not any(map(unseen, name)) else "U&" + "".join(
        (f"\\{ord(c):04X}" if ord(c) < 0x10000 else f"\\+{ord(c):06X}") if unseen(c) else c
        for c in quoted.replace("\\", "\\\\"))


def reason_line(values, e, step, source=None, name=None, keyless=False):
    """The reason as it is stored, shown and logged: the first line of the driver's message without its wrapper,
    joined with the next when it ends in a colon, without a value of a row (VALUE), scrubbed after the wrapper is
    cut, so that a password that occurs in the wrapper (`x`, `query`) does not keep it, and with a control or format
    character as `?`. A message that holds a traceback gives the text before it, or the exception's own line (the
    last traceback's, after its frames) when nothing is before it; ADBC cuts long messages, and the line is cut at
    1,000 characters, so the end may be missing, and a value the cut or the line's end falls in (a value with a line
    break), or a quote it leaves open, hides what follows it. A line saying so, with the exception's type, when there
    is no message. A database's message that may hold a row's value is withheld (withheld); `source` is the source
    table, `name` the source's; `keyless`: the table has no key."""
    if reason := withheld(e, step, source, name):
        return plain(scrub(values, reason))
    text = f"{type(e).__name__}: {e}" if isinstance(e, LookupError) and str(e) else str(e)  # alone `'city'`
    # first only a value with a line break or another control character, which the cut and the ? would break up
    text = scrub([v for v in values if v and any(map(unseen, v))], text).strip()
    raised = e.__traceback__
    while raised and raised.tb_next:
        raised = raised.tb_next
    # the program's own reason is one line: a name in it may hold a control character. A plain Exception raised
    # elsewhere, by a connector of one's own, is cut as a driver's message is, since its next lines may quote a row
    own = type(e) is Exception and raised and os.path.abspath(raised.tb_frame.f_code.co_filename).startswith(OWN)
    if own:  # a name in its way out is pasted() already
        text = plain(text)
    before, _, traceback = text.partition("Traceback (most recent call last)")
    before = re.sub(r"\s*Detail: Python exception:\s*$", "", before)
    # without text before it, the exception's own: its lines after the frames of the last traceback, which are indented
    last = traceback.rpartition("Traceback (most recent call last)")[2].partition("\n")[2]
    exception = re.search(r"^\S[\s\S]*", last, re.M)
    first, *rest = (WRAPPER.sub("", before).strip() or exception and exception[0].strip()
                    or traceback.strip().split("\n")[-1]).split("\n")
    if not own and (kind := data(e, exception and exception[0])):
        return plain(scrub(values, f"{kind} while {step}" + (
            f" ({source})" if source and step == "reading the source" else "") + ": Python or Arrow write its message "
            "from a value they could not take, which may be a row's, so it is left out here; look in the source for a "
            "value its column's type cannot take, or, in a connector of one's own, raise the connector's own "
            "exception where no value is at fault (docs/connector-guide.md, \"A row's values in your errors\")"))
    joined = first.endswith(":") and rest
    line = f"{first} {rest[0].strip()}" if joined else first
    after = "\n".join(rest[1:] if joined else rest)  # a value with a line break runs on there
    # scrubbed before the cut, which would leave a part of a secret readable; cut before VALUE, which takes time
    # quadratic in a line without its pattern: an API's error body is one line, which needs no more in a reason. The
    # program's own reason is whole: its way out may be a statement to paste
    line = scrub(values, line)
    if cut := not own and (len(line) > 1000 or after.strip()):
        # the part kept ends inside a value of a known form that opens in it and whose last words follow only after it:
        # hidden from where it opens, since a quote of its own (doubled, \", one of a pair) breaks a count of them, and
        # the words of the form after it kept (`… is out of range for type integer`)
        whole, kept = f"{line}\n{after}", min(len(line), 1000)
        line = line[:kept]
        if opened := [(o.start(), end) for opens, ends in OPENS if (o := opens.search(line))
                      and (end := max((e.start() for e in ends.finditer(whole)), default=-1)) >= kept]:
            at, end = min(opened)
            line = masked(line, at) + whole[end:].partition("\n")[0][whole[end] in "\"'":].rstrip("\r")
    line = line if own else VALUE.sub('"***"', line)
    # else, the values the line closes hidden, inside a text in quotes it does not close, or after an odd count of ",
    # whose last opens a value
    if cut and (opened := [o for o in (unclosed(line, '"'), unclosed(line, "'"),
                                       line.rindex('"') if line.count('"') % 2 else None) if o is not None]):
        line = masked(line, min(opened))
    line = line.strip()
    where = "source" if step == "reading the source" else "target"
    line = re.sub(r"canceling statement due to statement timeout$", rf"\g<0>: the statement_timeout of the role in the "
                  rf"{where} ended it; to let a run take longer, ALTER ROLE <its role> IN DATABASE <its database> SET "
                  "statement_timeout = 0", line)
    line = re.sub(r"No space left on device$", rf"\g<0>: the {where}'s disk is full: free space there or enlarge it, "
                  "and the next run tries again", line)
    # Python's and the system's words when a run process may start no further thread or process
    line = re.sub(r"can't start new thread$", rf"\g<0>: {LIMIT}", line)
    line = re.sub(r"Too many open files(: '[^\n]*')?$", rf"\g<0>: {NOFILE}", line)
    # a failed connection to a source, through ADBC or ODBC: a variable changed since apply is not in it (ticket 17); a
    # network that is down or a name that does not resolve apply does not cure
    if step == "reading the source" and (re.search(r"\bFailed to connect\b|\bcalling 'SQLDriverConnect'", str(e))
                                         or str(getattr(e, "sqlstate", None) or "").startswith("28")) \
            and not re.search(r"could not translate host name|Connection refused|actively refused|timeout expired"
                              r"|timed out|Network is unreachable|No route to host", line):
        line += ("; the connection is the one the last apply stored: after changing a variable it reads, run apply "
                 "again")
    if step == "publishing":  # a row of the mirror is updated in place, deleted only where the source deleted it
        line = re.sub(r'^update or delete on table "[^"]*" violates foreign key constraint "[^"]*" on table ("[^"]*")$',
                      r"\g<0>: the source deleted a row that table \1 refers to, or changed a column of it, which "
                      "deletes and inserts a row of a table without a key; delete the rows there that refer to it, or "
                      "name a key for the table, which updates the row in place" if keyless else
                      r"\g<0>: the source deleted a row that table \1 refers to, or changed the value it refers to; "
                      "delete the rows there that refer to it, or give the constraint ON DELETE CASCADE or ON DELETE "
                      "SET NULL (ON UPDATE CASCADE for a changed value)", line)
        # and the update checks a unique index per row, where values swapped between rows passed a delete and insert
        line = re.sub(r'^duplicate key value violates unique constraint "[^"]*"$', r"\g<0>: Postgres checks a unique "
                      "index on the mirror row by row, so it refuses a value that moves from one row to another within "
                      "a run, as well as one the source holds twice; drop it, or put in its place a constraint that "
                      "Postgres checks at the end of the statement: ALTER TABLE <the mirror> ADD UNIQUE (<its "
                      "columns>) DEFERRABLE", line)
        line = re.sub(r'^conflicting key value violates exclusion constraint "[^"]*"$', r"\g<0>: Postgres checks an "
                      "exclusion constraint on the mirror row by row, so it refuses a value that moves from one row to "
                      "another within a run, as well as one the source holds twice; drop it, or put it in again so that "
                      "Postgres checks it at the end of the statement: ALTER TABLE <the mirror> ADD EXCLUDE (<its "
                      "elements>) DEFERRABLE", line)
    # a source may have a table of that name; a command other than `run` and `work` (`running apply`) has a role of its
    # own, whose rights docs/operation.md lists apart
    if step != "reading the source" and not step.startswith("running "):
        to = pasted(ROLE) if ROLE else "<the worker's role>"
        line = re.sub(r"must be owner of table \S+$", lambda m: f"{m[0]}: the worker's role must own it, or be a "
                      f"member of the role that owns it, to change its columns with the mirror's (ALTER TABLE <it> "
                      f"OWNER TO {to})", line)
        # a target schema: without USAGE even the look for the mirror is refused
        line = re.sub(r"permission denied for schema (?!_rowvioli$)(\S+)$", lambda m: f"{m[0]}: the worker's role "
                      f"needs USAGE and CREATE on it (GRANT USAGE, CREATE ON SCHEMA {pasted(m[1])} TO {to})", line)
        line = re.sub(rf"permission denied for (schema _rowvioli|table ({'|'.join(RIGHTS)})|sequence {SEQUENCES})$",
                      lambda m: f"{m[0]}: the worker's role lacks a right in _rowvioli, as docs/operation.md \"The "
                      "target\" lists them: GRANT " + (f"{RIGHTS[m[2]]} ON _rowvioli.{m[2]}" if m[2] else
                      "USAGE ON SCHEMA _rowvioli" if m[1].startswith("schema") else
                      "USAGE ON ALL SEQUENCES IN SCHEMA _rowvioli") + f" TO {to}", line)
        line = re.sub(r"permission denied for table (columns(?:__log)?)$", r"\g<0>: the worker's role lacks a right on "
                      r"_rowvioli.\1, which rowvioli init printed with the upgrade to version 4 "
                      '(docs/operation.md "The target")', line)
    return plain(scrub(values, line) or f"the driver gave no message while {step} ({type(e).__name__})")


class Lacking(KeyError):
    """A key a connector looked up and a Connection or Options lacks: the program's own, so that a KeyError of anything
    else, a connector's own `{...}[value]` say, is an ordinary error and never taken for the connection's."""


class Connection(dict):
    """The connection handed to a connector. A copy, dict(connection), is a plain dict again."""
    def __missing__(self, key):
        raise Lacking(key)


class Options(dict):
    """The options of a table handed to a connector."""
    def __missing__(self, key):
        raise Lacking(key, "option")


def missing_value(e, name, table=None):
    """The reason for a value the connector reads and the connection of source `name` lacks (`url`), or the options of
    its `table`, or None for any other error."""
    if not (isinstance(e, Lacking) and isinstance(e.args[0], str)):
        return None
    if e.args[1:]:
        return f"{table}: the table has no option {e.args[0]}, which the connector reads: it belongs in its definition"
    return (f"the connection of source {name} has no {e.args[0]}: it belongs in the source's connection block, which "
            "apply stores")


# a frame of a function in the context Postgres gives an error, in every language that names its frames:
# `PL/pgSQL function guard() line 3 at RAISE`, `SQL function "f" statement 1`, `PL/Python function "guard"`
FRAME = re.compile(r'(?:PL/\w+|SQL) (?:function|procedure) ("(?:[^"]|"")*"|(?:"[^"]*"|[^\s(])+\(.*?\))')
# Postgres's own messages of a violated constraint, which show names and no value (of class 23, not under a function)
CONSTRAINT = re.compile(r'duplicate key value violates unique constraint "[^"]*"'
                        r'|(?:insert or update|update or delete) on table "[^"]*" violates foreign key constraint '
                        r'"[^"]*"(?: on table "[^"]*")?'
                        r'|null value in column "[^"]*" of relation "[^"]*" violates not-null constraint'
                        r'|new row for relation "[^"]*" violates check constraint "[^"]*"'
                        r'|conflicting key value violates exclusion constraint "[^"]*"'
                        # and those of a change of a table that re-checks its rows (a widening, a new primary key)
                        r'|check constraint "[^"]*" of relation "[^"]*" is violated by some row'
                        r'|column "[^"]*" of relation "[^"]*" contains null values'
                        r'|could not create (?:unique index|exclusion constraint) "[^"]*"')


# the SQLSTATEs whose messages name objects, users or limits and never a value of a row, and which an operator needs.
# Codes, not classes: in a class, some code's message quotes what a cast or a function was given (`relation "Anna" does
# not exist` 42P01, `syntax error in tsquery: "…"` 42601, `could not open file "…"` 58P01, `cross-database references
# are not implemented: …` 0A000). A code comes in only with the reason why its message holds no value. A constraint's
# message (class 23) is known by its words (CONSTRAINT); an ODBC driver's failure to connect is the connector's own
SHOWN = {"08000", "08001", "08003", "08004", "08006", "08P01", "08S01",  # a connection lost or refused: a host
         "28000", "28P01",  # a refused login: the user
         "25006",  # a read-only transaction, as on a standby: the statement's kind
         "2BP01",  # objects that depend on one to be dropped: the objects
         "40001", "40P01",  # a serialization failure, a deadlock: fixed words
         "42501",  # a missing right: an object that exists
         "53000", "53100", "53200", "53300", "53400",  # resources, a full disk: a file, a size, a role
         "55006", "55P03",  # an object in use: the object
         "57014", "57P01", "57P02", "57P03", "57P04", "57P05"}  # a cancel, a timeout, a shutdown: fixed words

# SQL Server's missing right on an object (229) or a column (230) and Informix's missing SELECT right (-272, names the
# table) come with the catch-all 42000, which also carries `Incorrect syntax near '<value>'`, so it is told by the native
# error: names alone. Code in the source can raise these numbers only as it can raise a SQLSTATE of SHOWN (an Informix
# SPL routine may `RAISE EXCEPTION -272` with its own text; SQL Server's own code raises 50000 and up)
SHOWN_NATIVE = {("42000", "229"), ("42000", "230"), ("42000", "-272")}


# an object a statement names that does not exist: a table, a column, a type, a function or a schema (a quoted one
# misspelt); ODBC's for a table and a column. Its message may name a row's value (`relation "Anna" does not exist` of
# ::regclass), so the program says it
MISSING = {"42P01", "42703", "42704", "42883", "3F000", "42S02", "42S22"}


def withheld(e, step, source, name=None):
    """Decision 54, item 8, the one rule for a database's message, of the source or the target, through ADBC or ODBC:
    it reaches a reason only where the SQLSTATE the driver gives says that it holds names alone (SHOWN, or through
    ODBC with the native error that tells it, SHOWN_NATIVE),
    or as Postgres's own message of a violated constraint, and never from under a consumer's function. Every other is
    withheld: a value's (class 22), a consumer's RAISE or ASSERT (P0001, P0004) or a function in C (it names no frame),
    a code the program does not know, a driver's HY000 or none. Returns the reason, which names what the program
    knows: the function its frame names in the context the driver gives, in whatever language (`PL/pgSQL function
    guard() line 3 at RAISE`, `SQL function "f" statement 1`, `PL/Python function "guard"`), the SQLSTATE, the source
    table or the target. None for a message to show, and for one without a SQLSTATE: the program's own, a connector's,
    libpq's before a server answered, which reason_line shows without a quoted value."""
    # an ADBC driver's diagnostic fields, also of an error while it reads a stream; another library's `details`
    # (grpc's a method, google.api_core's a list of objects) is no such list
    details = {k.decode(): v.decode(errors="replace") for k, v in (e.details or [] if isinstance(
        e, adbc_driver_manager.Error) else [])}
    text = str(e)
    odbc = ODBC_STATE.search(text)
    if not details and odbc and odbc[1] == "SQLDriverConnect":
        return None
    state = details.get("PG_DIAG_SQLSTATE") or (odbc and odbc[2])
    function = FRAME.search(details.get("PG_DIAG_CONTEXT") or text.partition("\nCONTEXT:  ")[2])
    message = details.get("PG_DIAG_MESSAGE_PRIMARY") or WRAPPER.sub("", text).split("\n")[0]
    # a server whose lc_messages is not English writes its severity in its language (`FEHLER:  ` for `ERROR:  `), and
    # its frames too (`PL/pgSQL-Funktion`), which FRAME cannot read: its message is withheld whatever its SQLSTATE
    foreign = bool(details) and f"{details.get('PG_DIAG_SEVERITY_NONLOCALIZED', 'ERROR')}:  {message}" not in text
    # a constraint's words count only as Postgres's own: of class 23 and not under a consumer's code, which may copy them
    if not foreign and (not function and str(state).startswith("23") and CONSTRAINT.fullmatch(message)
                        or not (function or state and state not in SHOWN
                                and not (not details and odbc and (state, odbc[3]) in SHOWN_NATIVE))):
        return None
    who = f"function {function[1]}" if function else "a function" if state in ("P0001", "P0004") else "a statement"
    where = "source" if step == "reading the source" else "target"
    if state == "25P04":  # Postgres 17's transaction_timeout, told by its code in any language
        return (f"terminating connection due to transaction timeout (SQLSTATE 25P04): the transaction_timeout of the "
                f"role in the {where} ended it; to let a run take longer, ALTER ROLE <its role> IN DATABASE <its "
                "database> SET transaction_timeout = 0")
    language = (f"; the {where}'s server writes its messages in a language other than English, which rowvioli cannot "
                "read: ALTER ROLE " + ("<the worker's role>" if where == "target" else "<its role>") + " SET "
                "lc_messages = 'C', by a superuser, brings the precise reasons back") if foreign else ""
    # a right the worker's role lacks, which the English words tell reason_line; outside a consumer's function only
    if foreign and state == "42501" and where == "target" and not step.startswith("running ") and not details.get(
            "PG_DIAG_CONTEXT"):
        to = pasted(ROLE) if ROLE else "<the worker's role>"
        return ("a statement was refused a right in the target (SQLSTATE 42501): the worker's role lacks one in "
                "_rowvioli, as docs/operation.md \"The target\" lists them (GRANT <the right> ON _rowvioli.<the "
                f"table> TO {to}), or USAGE and CREATE on the mirror's schema (GRANT USAGE, CREATE ON SCHEMA <it> TO {to})"
                f", or a right on the mirror or its change log, which the worker's role is to own (ALTER TABLE <it> "
                f"OWNER TO {to}){language}")
    if state == "57014":  # in English only the words tell the statement_timeout from a cancel
        return (f"a statement in the {where} was canceled (SQLSTATE 57014): the statement_timeout of the role in the "
                f"{where} ended it, or a cancel (pg_cancel_backend); to let a run take longer, ALTER ROLE <its role> IN "
                f"DATABASE <its database> SET statement_timeout = 0{language}")
    if state in MISSING and where == "source" and not function:  # the program's own words, which hold no value
        return (f"an object the statement reading {source} names does not exist (SQLSTATE {state}): the table itself, "
                f"a column, or one a view of it reads; rowvioli list {name} shows the tables, and a table renamed or "
                "moved in the source keeps its mirror and history when the definition names it anew and keeps its "
                "target_table")
    # the run's session has the path of target.connect: a consumer's function that names no schema finds nothing
    path = ("; if the function names a table, a function or a type without its schema: the run's session has "
            "search_path = pg_catalog, pg_temp, so name the schema there, or give the function a path of its own "
            "(ALTER FUNCTION <it> SET search_path = <its schemas>)"
            ) if function and where == "target" and state in ("42P01", "42883", "42704") else ""
    return (f"{who} raised an error{f' (SQLSTATE {state})' if state and state.isalnum() else ''} in the {where}"
            f"{f', reading {source}' if source and where == 'source' else ''}; its message may hold a row's values, "
            f"so it is left out here: the {where}'s server log{' or a trace' if where == 'source' else ''} has it"
            f"{path}{language}")


def scrub(values, text):
    """`text` with each of `values` replaced by `***`: as written, stripped, and as repr writes it in quotes. One of
    up to three letters or digits only where it is a word of its own, so that it leaves the words it is part of; a
    percent escape before it (`%3A` of an encoded URL) is none."""
    values = [w for v in values if v for w in (v, v.strip(), repr(v)[1:-1], repr(v.strip())[1:-1])]
    for value in sorted(filter(None, values), key=len, reverse=True):  # a whole URL before its parts
        text = re.sub(rf"(?:(?<!\w)|(?<=%[0-9A-Fa-f]{{2}})){value}(?!\w)", "***", text) \
            if re.fullmatch(r"\w{1,3}", value) else text.replace(value, "***")
    return text


def lost(e):
    """Whether Postgres ended the connection (a restart, pg_terminate_backend), which a reason says in our words. The
    driver gives no SQLSTATE where the server ended it between two statements, only libpq's words."""
    return getattr(e, "sqlstate", None) in ("57P01", "57P02") or not getattr(e, "sqlstate", None) and bool(re.search(
        r"terminating connection due to administrator command|server closed the connection unexpectedly"
        r"|no connection to the server", str(e)))
