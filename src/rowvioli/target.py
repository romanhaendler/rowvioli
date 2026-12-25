"""The control connection to the target: keepalive, schema version, SQL (decision 28: ADBC only)."""
import contextlib
import os
import re
from datetime import datetime
from importlib.resources import files

import adbc_driver_postgresql.dbapi as adbc
from adbc_driver_postgresql import StatementOptions

SCHEMA_VERSION = 9
# schema.sql is version 3; the step at index i brings version 3 + i to 3 + i + 1 (decision 54), with what a worker's
# role needs on the objects it creates: the program grants nothing, so init prints it
MIGRATIONS = [("sql/migrate_3_4.sql", "GRANT SELECT, INSERT, UPDATE, DELETE ON _rowvioli.columns TO worker;\n"
                                      "GRANT SELECT, INSERT ON _rowvioli.columns__log TO worker;"),
              # the new columns of tables and the index need no right of their own; status shows kept with this one
              ("sql/migrate_4_5.sql", "GRANT SELECT ON _rowvioli.freshness TO worker;"),
              # new columns of tables and the views replaced in place: no new object, no new right
              ("sql/migrate_5_6.sql", ""),
              ("sql/migrate_6_7.sql", ""),
              # the status view replaced in place: no new object, no new right
              ("sql/migrate_7_8.sql", ""),
              # a worker deletes the old runs of its table (decision 63); without the right they stay
              ("sql/migrate_8_9.sql", "GRANT DELETE ON _rowvioli.runs TO worker;")]

# docs/target.md "Failures": a dead client or network is noticed by Postgres within seconds to a minute. The URL's
# keepalive is libpq's, so the worker notices a dead server; SESSION is the server's, so Postgres notices a dead worker
# and frees its locks (measured: 62 s after the network was cut, without it still held after 240 s). SESSION holds
# the other settings of the session as well
KEEPALIVE = "keepalives_idle=30&keepalives_interval=10&keepalives_count=3&tcp_user_timeout=60000"
SESSION = {"client_connection_check_interval": "2s", "tcp_keepalives_idle": "30", "tcp_keepalives_interval": "10",
           "tcp_keepalives_count": "3", "tcp_user_timeout": "60000",
           # the driver reads and writes text as UTF8: in a LATIN1 database Müller was stored as MÃ¼ller
           "client_encoding": "UTF8",
           # Postgres 18 with jit on ran the hash comparison of a table without a key in quadratic time; no statement
           # of rowvioli gains from JIT (docs/measurements.md 19)
           "jit": "off",
           # the program's own names win over a role's: with the default path another role's public.col_description or
           # public.generate_series ran as the worker, and a public._diff shadowed a temp table (what Postgres does
           # for maintenance commands since 17). set_config reads it as a list; SET with a quoted string would not
           "search_path": "pg_catalog, pg_temp",
           # what a database or role may have set differently and the program depends on
           "quote_all_identifiers": "off", "standard_conforming_strings": "on", "exit_on_error": "off",
           "default_transaction_isolation": "read committed", "idle_session_timeout": "0",
           # the ANALYZE of _stage's key: unthrottled, and a sample of the size Postgres ships (30,000 rows)
           "vacuum_cost_delay": "0", "default_statistics_target": "100",
           **{f"enable_{plan}": "on" for plan in ("hashjoin", "mergejoin", "nestloop", "sort", "hashagg", "tidscan",
                                                   "seqscan", "indexscan", "indexonlyscan", "bitmapscan", "material")}}

# what a worker may start and a run may claim, asked with the same counts by both (decision 34)
CLAIMABLE = files(__package__).joinpath("sql/claimable.sql").read_text()


NO_SCHEMA = "the target has no schema _rowvioli: run `rowvioli init` first"
VERSION = "the target has schema version {}, this program works with version {}"
NOT_OWNER = "_rowvioli belongs to the role {0}: run rowvioli init as {0} or as a superuser; nothing was changed"


def check_address(url, name="ROWVIOLI_TARGET_URL", way=""):
    """Fails before connecting for an address that is no postgres URL, or has a second @, which the driver would
    read as part of the host, or, without an @, a port that is no number of ASCII digits or a second colon outside
    brackets, which it would quote with the password before it. Never prints the address: it may hold a password.
    `name` says where it is written, `way` another way to write the password (a source's URL, ticket 17)."""
    if not url.startswith(("postgresql://", "postgres://")):
        raise SystemExit(f"{name} must start with postgresql:// or postgres://")
    if url.split("://", 1)[-1].split("?", 1)[0].count("@") > 1:
        raise SystemExit(f"{name} has more than one @ after the scheme: a password with @, / or : "
                         f"must be percent-encoded{way}")
    rest = url.split("://", 1)[1]
    authority = re.split(r"[/?]", rest, maxsplit=1)[0]  # not at #: the driver takes a # in a password as it is
    host = authority.rsplit("]", 1)[-1]  # after an IPv6 host's bracket, so its colons are no user info
    port = host.rsplit(":", 1)[-1]
    # a password holding / or ? ends the authority early: what is left looks like host:word with an @ further on.
    # Several hosts (a comma) and an empty port are the driver's to judge.
    if ":" in host and "@" not in authority and "," not in authority and (
            port and not re.fullmatch("[0-9]+", port) or host.count(":") > 1):
        if "@" in rest[len(authority):]:
            raise SystemExit(f"{name}: the password holds a / or ?, which must be percent-encoded (%2F, %3F){way}")
        # the driver would quote it as the port it cannot read
        raise SystemExit(f"{name}: its port is not a number, as where user:password has no @host after it: "
                         f"postgresql://user:password@host:port/database{way}")


def unquoted(url, **options):
    """A connection to Postgres, a target or a source, with quote_all_identifiers off from its start: on, it breaks
    the driver's type lookup, which runs before any SET, and every column arrived as bytea. A connection with options
    of its own keeps them, and one that fails with the startup option is tried without: a pooler may refuse it, but
    not for a refused login or a connect timeout."""
    if re.search(r"options\s*=", url):
        return adbc.connect(url, **options)
    option = ("&" if "?" in url else "?") + "options=-c%20quote_all_identifiers%3Doff"
    try:
        return adbc.connect(url + option, **options)
    except adbc.Error as e:
        if re.search(r"authentication failed|timeout expired", str(e)):  # a second try would count against a lockout
            raise  # or wait out the timeout again
        return adbc.connect(url, **options)  # its error is the one to show: the connection as it was given


# a wait for one of the program's own advisory locks is not the role's lock_timeout to end: with one on the server
# all but one run process of `run --slots N` ended before they claimed anything (local: gone with the transaction)
UNBOUNDED = "set_config('lock_timeout', '0', true)"
SERVER_VERSION = 0  # the target's server_version_num, which connect() reads with the session's settings


def connect(init=False, versioned=True, pooler=True):
    """Opens the control connection and refuses a target without `_rowvioli` or with another schema version.
    With init=True a missing `_rowvioli` is created instead. With versioned=False only the status view must
    exist: a role that may only read it cannot read `meta` (docs/operation.md "The target"). With pooler=False the
    check for a pooler in transaction mode is left out: a run process's worker has made it (decision 55)."""
    url = os.environ.get("ROWVIOLI_TARGET_URL")
    if not url:
        raise SystemExit("ROWVIOLI_TARGET_URL is not set")
    check_address(url)
    url += ("&" if "?" in url else "?") + KEEPALIVE
    conn = unquoted(url, autocommit=True)
    pooled = False
    try:
        # one statement for all settings; transaction_timeout only exists since Postgres 17 (CASE skips the call)
        calls = ", ".join(f"set_config('{name}', '{value}', false)" for name, value in SESSION.items())
        # the first two columns say whether the next two settings differ (the calls do not touch them)
        row = sql(conn, f"SELECT current_setting('lc_messages') <> 'C', current_setting('session_replication_role') "
                        f"<> 'origin', {calls}, CASE WHEN current_setting('server_version_num')::int >= 170000 "
                        "THEN set_config('transaction_timeout', '0', false) END, "
                        "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
                        "current_setting('server_version_num')::int, current_user")[0]
        from . import reason  # here: reason imports definition, which imports this module
        reason.ROLE = row[-1]
        global SERVER_VERSION
        SERVER_VERSION = row[-2]
        # a role may not be allowed to set these two: messages in another language only cost the readable errors
        # (which fail closed elsewhere), but a replica role hides a run's writes from a consumer's keys and triggers
        # asked first: a set the role may not make writes an error into the server log, at every connection. Before
        # Postgres 15 only a superuser may set it; has_parameter_privilege does not exist there
        if row[0] and (row[-3] or SERVER_VERSION >= 150000 and sql(
                conn, "SELECT has_parameter_privilege(current_user, 'lc_messages', 'SET')")[0][0]):
            with contextlib.suppress(adbc.Error):
                sql(conn, "SELECT set_config('lc_messages', 'C', false)")
        if row[1]:
            try:
                sql(conn, "SELECT set_config('session_replication_role', 'origin', false)")
            except adbc.Error:
                raise SystemExit("session_replication_role is not origin for this role and cannot be set: under "
                                 "replica a consumer's foreign keys and triggers on a mirror would not see what a run "
                                 "writes; ALTER ROLE <role> RESET session_replication_role (or IN DATABASE) lifts "
                                 "it") from None
        if pooler:
            # Postgres gives every connection a server process of its own for its life. A pooler in transaction mode
            # hands one to whichever client asks next: an idle one hands this connection's to the next client too, a
            # busy one moves this connection between two transactions (decision 55)
            [(pid,)] = sql(conn, "SELECT pg_backend_pid()")  # one transaction each (autocommit)
            try:
                other = unquoted(url, autocommit=True)
            except adbc.Error:  # a server or pooler with no connection to spare, which one command needs: not asked
                other = None
            if other:
                with other:
                    pooled = sql(other, "SELECT pg_backend_pid()") == [(pid,)]
            pooled = pooled or sql(conn, "SELECT pg_backend_pid()") != [(pid,)]
    except adbc.Error as e:  # a very busy one gives the driver's statement to another client's transaction
        if not pooler or e.sqlstate not in ("26000", "08P01"):  # invalid_sql_statement_name, protocol_violation
            raise
        pooled = True
    if pooled:
        raise SystemExit("a connection pooler in transaction mode is in front of the target; use session mode or "
                         "connect directly")
    if not versioned:
        try:
            exists = sql(conn, "SELECT to_regclass('_rowvioli.status') IS NOT NULL")[0][0]
        except adbc.Error as e:
            if e.sqlstate != "42501":
                raise
            raise SystemExit("permission denied for schema _rowvioli: a role reads the status with GRANT USAGE ON "
                             "SCHEMA _rowvioli TO <its role>; GRANT SELECT ON _rowvioli.status TO <its role>") from None
        if not exists:
            raise SystemExit(NO_SCHEMA)
        return conn
    # a second init waits for the first and reads the version it left (init containers on replicas); a claim waits
    # for both, until after the step's COMMIT (load.claim)
    if init:
        sql(conn, f"SELECT {UNBOUNDED}, pg_advisory_lock(hashtext('_rowvioli'))")
    version = None
    try:
        if sql(conn, "SELECT to_regclass('_rowvioli.meta') IS NOT NULL")[0][0]:
            version = sql(conn, "SELECT schema_version FROM _rowvioli.meta")[0][0]
    except adbc.Error as e:  # init by a role without USAGE on _rowvioli: who owns it can run it
        if not init or e.sqlstate != "42501":
            raise
        [(owner,)] = sql(conn, "SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = '_rowvioli'")
        raise SystemExit(NOT_OWNER.format(owner)) from None
    if init and (version is None or 3 <= version < SCHEMA_VERSION):  # below 3 there is no step: refused below
        steps = [step for step, _ in MIGRATIONS[0 if version is None else version - 3:]]
        steps = ["sql/schema.sql", *steps] if version is None else steps
        role, kept = "", ""
        if version is not None:  # the new objects get the owner of the old ones, also when a superuser runs the step
            [(owner, member)] = sql(conn, "SELECT relowner::regrole::text, pg_has_role(relowner, 'MEMBER') "
                                          "FROM pg_class WHERE oid = '_rowvioli.runs'::regclass")
            if not member:
                raise SystemExit(NOT_OWNER.format(owner))
            role = f"SET LOCAL ROLE {owner};\n"
            # the options a person gave a view (security_invoker, for a consumer's row-level security), which a view
            # replaced without them loses: set again after the steps, in their transaction
            kept = "".join(f"ALTER VIEW {view} SET ({options});\n" for view, options in sql(
                conn, "SELECT oid::regclass::text, array_to_string(reloptions, ', ') FROM pg_class "
                      "WHERE relnamespace = '_rowvioli'::regnamespace AND relkind = 'v' AND reloptions IS NOT NULL"))
        transaction(conn, role + "".join(files(__package__).joinpath(step).read_text() for step in steps) + kept)
        if version is not None:
            grants = "\n".join(grants for _, grants in MIGRATIONS[version - 3:] if grants)
            print(f"the schema _rowvioli is brought from version {version} to {SCHEMA_VERSION}" + (
                  "; a worker's role needs these rights, which the program does not grant (worker "
                  "stands for that role):\n" + grants if grants else ""))
        version = SCHEMA_VERSION
    if init:
        sql(conn, "SELECT pg_advisory_unlock(hashtext('_rowvioli'))")
    if version is None:
        raise SystemExit(NO_SCHEMA)
    if version != SCHEMA_VERSION:
        raise SystemExit(other_version(version))
    return conn


def other_version(version):
    """What a program says of a target whose schema has another version, and the way out (also load.claim)."""
    return VERSION.format(version, SCHEMA_VERSION) + (
        f"; rowvioli init brings it to {SCHEMA_VERSION}" if 3 <= version < SCHEMA_VERSION else
        "; a newer rowvioli brought it there: install it here too (rowvioli --version shows the one installed "
        "here)" if version > SCHEMA_VERSION else "")


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def literal(text):
    """`text` as a string constant. One with a backslash in the escape form, which reads alike whatever the session's
    standard_conforming_strings, also where a person pastes a statement a reason gives; the program's own sessions
    set it on (SESSION)."""
    return ("E'" + text.replace("\\", "\\\\").replace("'", "''") + "'") if "\\" in text else \
        "'" + text.replace("'", "''") + "'"


# a $1 of a statement, or what may hold one that is none: a string, a quoted name, a comment
PARAMETER = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\$(\d+)""")


def typed(value):
    """A parameter as a literal of the type the driver binds it with."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return f"({value})::bigint"
    return literal(value.isoformat()) + "::timestamptz" if isinstance(value, datetime) else literal(value) + "::text"


def execute(cursor, query, params=()):
    """Sends a statement of the program in one round trip: the driver takes three for one it reads through COPY, its
    default, and two for one with parameters, which a target far away makes seconds of a run (docs/measurements.md 22)."""
    if params:
        query = PARAMETER.sub(lambda m: typed(params[int(m[1]) - 1]) if m[1] else m[0], query)
    cursor.adbc_statement.set_options(**{StatementOptions.USE_COPY.value: "false"})
    try:
        cursor.execute(query)
    except adbc.Error as e:  # its message quotes the statement, whole and the line at fault, and with it the values
        e.args = (re.sub(r"\nLINE \d+: .*\n *\^", "", str(e).replace(f" '{query}'", "", 1)),)
        raise


def sql(conn, query, params=()):
    """Runs one statement. Returns all rows, or None for a statement without a result."""
    with conn.cursor() as c:
        execute(c, query, params)
        return c.fetchall() if c.description else None


# the columns of a table by name and type as Postgres shows them; none for a table that does not exist
COLUMNS = """SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute
              WHERE attrelid = to_regclass($1) AND attnum > 0 AND NOT attisdropped ORDER BY attnum"""

PRIMARY_KEY = """SELECT a.attname FROM pg_index i, unnest(i.indkey) WITH ORDINALITY k(attnum, n), pg_attribute a
                  WHERE i.indrelid = $1::regclass AND i.indisprimary AND a.attrelid = i.indrelid
                    AND a.attnum = k.attnum ORDER BY k.n"""


def transaction(conn, script, params=None):
    """Runs the statements of a script (separated by `;` at a line end) in one transaction, each with params."""
    sql(conn, "BEGIN")
    try:
        for statement in script.split(";\n"):
            if statement.strip():
                with conn.cursor() as c:  # the definition stays a parameter: as text a refused statement logs it whole
                    c.execute(statement, params)
        sql(conn, "COMMIT")
    except BaseException:
        sql(conn, "ROLLBACK")
        raise
