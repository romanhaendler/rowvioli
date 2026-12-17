"""The reason line from real driver messages, without a database."""
import datetime
import decimal
import ipaddress
import json
import uuid
import zoneinfo

import pyarrow as pa
import pytest

from rowvioli.reason import missing_value, reason_line
from test_checks import MISSING

TRACEBACK = ('. Detail: Python exception: Traceback (most recent call last):\n'
             '  File "/long/path/src/rowvioli/connectors/postgres.py", line 21, in batches\n'
             '    yield pa.record_batch(...)\n    raise convert_status(status)\n')
GET_NEXT = ("IO: nanoarrow call failed: ArrowArrayStreamGetNext(&bind.value, &current.value, &na_error) = (22) "
            "Invalid argument. ")


def reason(message, values=()):
    # a driver's own type, as ADBC's errors are: a plain Exception is the program's own reason
    return reason_line(list(values), RuntimeError(message), "reading the source")


def test_a_cut_message_with_a_traceback_gives_the_cause_before_it():
    assert reason(GET_NEXT + "Unknown error: cannot read the page" + TRACEBACK + "RuntimeError: cannot read the "
                  "page") == "cannot read the page."
    # a type ADBC cut away may be one whose message holds a value: withheld whole
    for cut in ("pyarrow.lib.", "pyarrow.lib.Arro"):
        assert reason(GET_NEXT + "Invalid: Rescaling Decimal value would cause data loss" + TRACEBACK + cut) == \
            WITHHELD_DATA.format("an exception")


def test_a_connector_exception_inside_a_traceback_is_scrubbed_first():
    message = GET_NEXT + "Unknown error: cannot connect as geheim" + TRACEBACK + "RuntimeError: cannot connect as geheim"
    assert reason(message, ["geheim"]) == "cannot connect as ***."


def test_a_bare_traceback_gives_its_last_line():
    assert reason("Traceback (most recent call last):\n  File \"x.py\", line 1\nOSError: bad") == "OSError: bad"


# the reason of a message Python or Arrow builds from a value (decision 54, item 8), with the type named
WITHHELD_DATA = ("{} while reading the source: Python or Arrow write its message from a value they could not take, "
                 "which may be a row's, so it is left out here; look in the source for a value its column's type "
                 "cannot take, or, in a connector of one's own, raise the connector's own exception where no value is "
                 "at fault (docs/connector-guide.md, \"A row's values in your errors\")")
AGAIN = "; the connection is the one the last apply stored: after changing a variable it reads, run apply again"


def test_a_line_ending_in_a_colon_is_joined_with_the_next():
    message = ("ODBC emitted an error calling 'SQLDriverConnect':\nState: 08001, Native error: 101, Message: FATAL:  "
               "password authentication failed for user \"reader\"\nmore")
    assert reason(message) == ("ODBC emitted an error calling 'SQLDriverConnect': State: 08001, Native error: 101, "
                               "Message: FATAL:  password authentication failed for user \"reader\"" + AGAIN)


def test_the_wrapper_of_a_failed_statement_goes_whatever_its_sql_holds():
    sql = "INSERT INTO t SELECT * FROM _diff\nWHERE _op IN ('I', 'U')"
    assert reason(f"ALREADY_EXISTS: [libpq] Failed to execute query '{sql}': ERROR:  duplicate key value\nDETAIL: x") \
        == "duplicate key value"
    assert reason("IO: [libpq] Failed to execute prepared statement: PGRES_FATAL_ERROR ERROR:  value too long\n") \
        == "value too long"


@pytest.mark.parametrize("password", ["x", "query", "Failed", "ERROR"])
def test_a_password_that_occurs_in_the_wrapper_does_not_keep_the_wrapper_in_the_reason(password):
    message = "IO: [libpq] Failed to execute query 'SELECT a FROM t': ERROR:  boom at x\nDETAIL: more"
    assert reason(message, [password]) == "boom at x".replace(password, "***")


def test_a_password_of_up_to_three_letters_is_hidden_as_a_word_of_its_own_and_leaves_the_words_it_is_part_of():
    assert reason("max_delete_share: x at 'x' and x@h with xx, permission denied", ["x"]) == (
        "max_delete_share: *** at '***' and ***@h with xx, permission denied")
    assert reason("no access for de: denied", ["de"]) == "no access for ***: denied"
    assert reason("as ab+, ++ and ++c", ["ab+", "++"]) == "as ***, *** and ***c"  # not only letters: everywhere
    # a percent escape before it is no part of a word: a URL in a URL, a query string
    assert reason("url=postgresql%3A%2F%2Fu%3Aab1%40h%2Fdb, next=%2Fx%3Fpw%3Dab1", ["ab1"]) == (
        "url=postgresql%3A%2F%2Fu%3A***%40h%2Fdb, next=%2Fx%3Fpw%3D***")
    assert reason("as u%3Aa%2F1%40h", ["a/1", "a%2F1"]) == "as u%3A***%40h"  # encoded, as a longer one


def test_a_password_without_a_host_after_it_is_hidden_where_the_driver_quotes_it_as_the_port():
    from rowvioli.reason import connection_values  # stored by a version that let such a url through
    values = connection_values({"url": "postgresql://postgres:Secr3tPassX/erp"})
    assert reason('invalid integer value "Secr3tPassX" for connection option "port"', values) == (
        'invalid integer value "***" for connection option "port"')
    for url, password in [("postgresql://postgres:Secr3tPassX:5432/erp", "Secr3tPassX:5432"),
                          ("postgresql://postgres:１２３４/erp", "１２３４")]:
        assert password in connection_values({"url": url})
    for url in ("postgresql://h1:5432,h2:5433/erp", "postgresql://localhost/erp", "postgresql://[::1]:5432/erp",
                "postgresql://h:/erp", "postgresql://[::1]/erp", "postgresql:///erp?host=/var/run/postgresql",
                "postgresql://%2Fvar%2Frun%2Fpostgresql/erp", "postgresql://[::1]:5432,h2/erp"):
        assert connection_values({"url": url}) == [url]


def test_a_password_with_a_line_break_is_scrubbed_before_the_reason_is_cut_there():
    assert reason("cannot connect as Ge'he\nim, sorry", ["Ge'he\nim"]) == "cannot connect as ***, sorry"


def test_a_connections_values_never_appear_in_a_reason_a_whole_url_before_its_parts():
    url = "https://u:pw@h"
    assert reason(f"cannot reach {url}/x as pw, with {{'t': 'tok'}}", [url, "pw", "tok"]) == (
        "cannot reach ***/x as ***, with {'t': '***'}")


def test_a_plain_exception_of_a_connector_of_ones_own_gives_its_first_line_as_a_drivers_does():
    try:  # raised outside the program, as a connector of one's own raises it; the next line may quote a row
        raise Exception("cannot read customers: duplicate key value\nDETAIL:  Key (id)=(42) already exists.")
    except Exception as e:
        assert reason_line([], e, "reading the source") == "cannot read customers: duplicate key value"


def test_a_source_table_named_columns_that_may_not_be_read_is_not_said_to_be_the_columns_table():
    assert reason("ERROR:  permission denied for table columns") == "permission denied for table columns"


WITHHELD = " raised an error in the source; its message may hold a row's values, so it is left out here: the source's " \
           "server log or a trace has it"


@pytest.mark.parametrize("message, function", [
    # the language's frames as Postgres writes them; neither image of the tests has PL/Python or PL/Perl
    ('plpy.Error: bad row Anna\nCONTEXT:  Traceback (most recent call last):\n  PL/Python function "check", line 3, '
     "in <module>\n    plpy.error('bad row ' + n)\nPL/Python function \"check\"", '"check"'),
    ('bad row Anna at line 2.\nCONTEXT:  PL/Perl function "check"', '"check"'),
    ('invalid input syntax for type integer: "Anna"\nCONTEXT:  SQL function "f" statement 1', '"f"'),
    ('relation "Anna" does not exist\nCONTEXT:  SQL statement "select from "Anna""\nPL/pgSQL function '
     'reporting.check_name(character varying) line 1 at EXECUTE', "reporting.check_name(character varying)")])
def test_a_message_under_a_consumers_function_is_withheld_whatever_its_language(message, function):
    assert reason("IO: [libpq] Execution error [PGRES_FATAL_ERROR]: ERROR:  " + message) == f"function {function}" \
        + WITHHELD


def test_a_message_of_a_violated_constraint_under_a_function_is_withheld_since_its_code_may_have_written_it():
    assert reason('IO: [libpq] Execution error [PGRES_FATAL_ERROR]: ERROR:  duplicate key value violates unique '
                  'constraint "u"\nDETAIL:  Key (id)=(1) already exists.\nCONTEXT:  SQL function "f" statement 1') \
        == ('function "f" raised an error in the source; its message may hold a row\'s values, so it is left out here: '
            "the source's server log or a trace has it")


ODBC = "ODBC emitted an error calling 'SQLFetch': State: {}, Native error: {}, Message: "


@pytest.mark.parametrize("state, message, shown", [
    # a value as SQL Server, MySQL and a driver that tells nothing write it: withheld by the class, whatever the words
    ("22018", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Conversion failed when converting the varchar "
              "value 'Secret' to data type int.", None),
    ("HY000", "[MySQL][ODBC 9.1(w) Driver][mysqld-9.1.0]Incorrect integer value: 'Secret' for column 'n' at row 1", None),
    ("\0\0\0\0\0", "Secret is no number", None),
    ("P0001", "ERROR: bad row Secret;\nError while executing the query", None),
    # a table or column that is not there: the program's own words (ticket 17, L2)
    ("42S02", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Invalid object name 'dbo.orders'.", "missing"),
    ("42S22", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Invalid column name 'Secret'.", "missing"),
    # names alone: a refused login, a missing right
    ("28000", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Login failed for user 'reader'.", True),
    ("42501", "ERROR: permission denied for table orders", True),
    # a missing right shares 42000 with syntax errors (SQL Server's, Informix's): told by the native error, 229, 230 or -272
    ("42000/229", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]The SELECT permission was denied on the object "
                  "'orders', database 'erp', schema 'dbo'.", True),
    ("42000/230", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]The SELECT permission was denied on the column "
                  "'n' of the object 'orders', database 'erp', schema 'dbo'.", True),
    ("42000/-272", "[Informix][Informix ODBC Driver][Informix]No SELECT permission for tablexyz.", True),
    ("42000/-201", "[Informix][Informix ODBC Driver][Informix]A syntax error has occurred.", None),
    ("HY000/-272", "[Some][ODBC Driver]Secret", None),  # the native error counts with its SQLSTATE only
    ("42000/102", "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Incorrect syntax near 'Secret'.", None),
    # whatever its SQLSTATE, a failure to connect, before any row: the driver manager's own (ticket 15, D2)
    ("IM002", "[unixODBC][Driver Manager]Data source name not found and no default driver specified", "connect"),
    ("01000", "[unixODBC][Driver Manager]Can't open lib 'NoSuchDriver' : file not found", "connect")])
def test_an_odbc_drivers_message_is_shown_by_its_sqlstate_or_with_it_a_native_error(state, message, shown):  # decision 54, item 8
    odbc = ODBC.replace("SQLFetch", "SQLDriverConnect") if shown == "connect" else ODBC
    state, _, native = state.partition("/")
    odbc = odbc.format("{}", native or 1)
    said = reason_line([], RuntimeError(odbc.format(state) + message), "reading the source", "dbo.orders", "erp")
    if shown == "connect":  # ticket 17, L1
        assert said == odbc.format(state) + message + AGAIN
    elif shown == "missing":
        assert said == MISSING.format(table="dbo.orders", state=state)
    elif shown:
        assert said == odbc.format(state) + message
    else:
        assert said == (f"a{' function' if state == 'P0001' else ' statement'} raised an error"
                        f"{f' (SQLSTATE {state})' if state.isalnum() else ''} in the source, reading dbo.orders; its "
                        "message may hold a row's values, so it is left out here: the source's server log or a trace has it")


@pytest.mark.parametrize("message", [  # as the driver gives them, without a SQLSTATE (ticket 15, R1: tried by hand)
    "IO: Failed to prepare query: FATAL:  terminating connection due to administrator command\nserver closed the "
    "connection unexpectedly\n\tThis probably means the server terminated abnormally",
    "IO: Failed to describe prepared statement: FATAL:  terminating connection due to administrator command",
    "IO: Failed to prepare query: server closed the connection unexpectedly",
    "IO: Failed to prepare query: no connection to the server\n\nQuery was: select 2"])
def test_a_connection_the_target_ended_is_known_without_a_sqlstate(message):
    from rowvioli.reason import lost
    assert lost(RuntimeError(message))
    assert not lost(RuntimeError("IO: Failed to prepare query: ERROR:  relation \"x\" does not exist"))


def test_a_source_ended_while_it_is_read_says_so_without_the_severity():
    assert reason("IO: [libpq] Execution error [PGRES_FATAL_ERROR]: FATAL:  terminating connection due to "
                  "administrator command\n. SQLSTATE: 57P01") == "terminating connection due to administrator command"


class Grpc(Exception):  # grpc's RpcError: details is a method
    def details(self):
        return "Anna"


class ApiCore(Exception):  # google.api_core's GoogleAPICallError: a list of objects
    details = [{"reason": "bad", "value": "Anna"}]


@pytest.mark.parametrize("error", [Grpc, ApiCore])
def test_an_exception_of_a_connector_of_ones_own_with_details_of_another_shape_gives_its_message(error):
    assert reason_line([], error("permission denied"), "reading the source") == "permission denied"


def test_a_long_message_is_cut_after_its_secrets_are_scrubbed_and_in_linear_time():
    import json
    import time
    body = json.dumps({"error": "bad request", "items": [{"name": f"n{i}", "city": "Berlin"} for i in range(4000)]})
    started = time.perf_counter()
    said = reason(f"the API answered 400: {body}")
    assert time.perf_counter() - started < 0.5 and said.startswith("the API answered 400: {") and len(said) <= 1000
    said = reason("x" * 990 + "Geheim-Passwort" + "y" * 200, ["Geheim-Passwort"])
    assert "Geh" not in said and said.startswith("x" * 990 + "***")


@pytest.mark.parametrize("message, said", [
    ('value "Anna Example" is out of range for type integer', 'value "***" is out of range for type integer'),
    ('"1e400" is out of range for type double precision', '"***" is out of range for type double precision'),
    ('invalid input syntax for type integer: "Anna Example"', 'invalid input syntax for type integer: "***"'),
    ('invalid input syntax for type integer: "Anna Example"\r\nCONTEXT:  COPY t, line 1',  # a driver on Windows
     'invalid input syntax for type integer: "***"'),
    # a connector's own words in single quotes are its author's (decision 54, item 8); a system's path stays
    ("invalid input syntax for type integer: 'Anna Example'", "invalid input syntax for type integer: 'Anna Example'"),
    ("[Errno 2] No such file or directory: '/data/in'", "[Errno 2] No such file or directory: '/data/in'"),
    ('permission denied: "pg_class" is a system catalog', 'permission denied: "pg_class" is a system catalog')])
def test_a_short_message_hides_the_value_it_quotes_and_keeps_a_name(message, said):
    assert reason(message) == said


def test_a_message_is_cut_after_its_thousandth_character():
    assert reason("a" * 1000) == "a" * 1000 and reason("a" * 1000 + "Z") == "a" * 1000


VALUES = ['Anna "the boss" Example, ', 'Anna"s ', 'table ""Anna"" ', 'Anna\\"s ', "'Anna \"x' ", 'a: "Anna ',
          "O'Brien "]


@pytest.mark.parametrize("value", VALUES)
def test_a_value_whose_closing_quote_is_the_first_character_cut_away_is_hidden(value):
    head = 'value "'  # the cut falls right before the quote that closes the value
    said = reason(head + (value * 1000)[:1000 - len(head)] + '" is out of range for type integer')
    assert said == 'value "***" is out of range for type integer', said


@pytest.mark.parametrize("value", VALUES)
def test_a_long_value_on_a_line_that_ends_in_a_carriage_return_is_hidden_whole(value):
    said = reason(f'invalid input syntax for type integer: "{value * 100}"\r\nCONTEXT:  COPY t, line 1')
    assert said == 'invalid input syntax for type integer: "***"', said


@pytest.mark.parametrize("message", ['invalid input syntax for type integer: "{}"', 'value "{}" is out of range for '
                                     'type integer', 'cannot parse row: "{}"'])
@pytest.mark.parametrize("value", VALUES)
def test_a_quoted_value_longer_than_the_cut_is_hidden_whole_whatever_quotes_of_its_own_it_holds(message, value):
    # a count of quotes before the cut told whether the cut fell inside the value: a quote of its own broke it
    for pad in range(len(value)):  # the cut after each of its characters
        said = reason(message.format("x" * pad + (value + "IBAN DE02120300000000202051 ") * 40))
        assert said == message.format("***"), said  # and the words after the value stay


@pytest.mark.parametrize("message", ['invalid input syntax for type integer: "{}"', 'value "{}" is out of range for '
                                     'type integer', 'cannot parse row: "{}"'])
@pytest.mark.parametrize("value", ["Anna\nExample", "Anna\r\nExample", "\nAnna Example", 'Anna"\nExample',
                                   'Anna\nEx"ample', "An\nna\nExample", "Anna Example\n"])
@pytest.mark.parametrize("around", [
    "{}", "IO: [libpq] Failed to execute query: ERROR:  {}", "{}\nDETAIL:  more",
    GET_NEXT + "Unknown error: {}" + TRACEBACK + "RuntimeError: {}",
    'Traceback (most recent call last):\n  File "x.py", line 1\n    f()\nRuntimeError: {}'])
def test_a_quoted_value_with_a_line_break_is_hidden_whole_though_the_line_kept_ends_inside_it(message, value, around):
    # the first line kept ended inside the value, which VALUE, ending at the line's last quote, did not take
    said = reason(around.replace("{}", message.replace("{}", value)))
    # and the words after it, with the full stop ADBC puts after them
    assert said.removeprefix("RuntimeError: ") == message.format("***") + (
        "." if around.startswith(GET_NEXT) and " is out" in message else ""), said


@pytest.mark.parametrize("message, said", [
    ('value "123" is out of range for type integer\nCONTEXT:  COPY t, line 1, column a: "123"',
     'value "***" is out of range for type integer'),
    ('cannot write row of relation "orders"\nDETAIL:  value "x" is out of range for type integer',
     'cannot write row of relation "orders"'),
    ('invalid input syntax for type integer: "abc"\nCONTEXT:  COPY t, line 1, column a: "abc"',
     'invalid input syntax for type integer: "***"')])
def test_a_value_whose_quote_closes_on_the_line_kept_is_hidden_and_the_words_around_it_stay(message, said):
    # a regression: the line's end counted as a cut inside the value wherever the next lines held its form
    assert reason(message) == said


# Arrow's own messages and Python's, which a connector of one's own may let through, as pyarrow 21 and Python write them
ARROW = ["Failed to parse string: '{}' as a scalar of type int64", "The string '{}' is not a valid decimal256 number",
         "Could not convert '{}' with type str: tried to convert to int64",
         "In CSV column #0: CSV conversion error to int64: invalid value '{}'", "Failed to parse value: {}",
         "invalid literal for int() with base 10: '{}'", "could not convert string to float: '{}'",
         "time data '{}' does not match format '%Y-%m-%d'", "unconverted data remains: {}",
         "{} has host bits set", "Cannot convert {} to Decimal128", "Could not convert {{'a': '{}'}} with type dict"]


@pytest.mark.parametrize("message", ARROW)
@pytest.mark.parametrize("value", ["SECRET VAL", "O'Brien", "a: 'b'", "Anna\nMeier", "Anna Example, IBAN " * 60])
def test_a_message_of_arrow_or_python_is_withheld_whole_as_their_type_or_relayed_by_adbc_and_a_connectors_is_shown(
        message, value):
    text = message.replace("{}", value)
    for e, kind in [(ValueError(text), "ValueError"), (pa.ArrowInvalid(text), "ArrowInvalid"),
                    (pa.ArrowTypeError(text), "ArrowTypeError"),
                    (RuntimeError(GET_NEXT + f"Invalid: {text}" + TRACEBACK + f"pyarrow.lib.ArrowInvalid: {text}"),
                     "ArrowInvalid")]:
        assert reason_line([], e, "reading the source") == WITHHELD_DATA.format(kind)
    # the same words raised by a connector of one's own as its own exception are its author's (decision 54, item 8);
    # one cut, or with a line break, is cut as a driver's message is
    if "\n" not in text and len(text) <= 1000:
        assert reason(text) == text


@pytest.mark.parametrize("message, said", [
    ("cannot parse 'Anna\nMeier' in column name", "cannot parse '***'"),
    ("bad row (1, 'Anna\nMeier', 'x')", "bad row (1, '***'"),
    ('cannot parse "a"b"c"d\n…"', 'cannot parse "***"'),
    ("cannot parse 'O'Brien\nx' in column name", "cannot parse '***'"),
    ("cannot read '" + "Anna Example " * 100 + "'", "cannot read '***'")])
def test_a_quoted_text_that_runs_over_the_line_kept_is_hidden_from_its_quote_in_either_quote(message, said):
    assert reason(message) == said


@pytest.mark.parametrize("message", [
    "can't open lib 'odbc.so' : file not found\nmore", 'relation "orders" does not exist\nLINE 1: select',
    "syntax error at or near \"'\"\nLINE 1: select", "column \"x\" of type 'inet' is not known\nmore",
    "cannot parse value 'Müller, Anna'", "[Errno 2] No such file or directory: '/data/in'"])  # a quoted text on one line: no rule tells a name from a value
def test_names_and_a_quoted_text_that_closes_on_the_line_kept_stay_readable(message):
    assert reason(message) == message.partition("\n")[0]


# what Python and Arrow raise for a value they were given, which a connector of one's own may let through
GIVEN = [int, float, decimal.Decimal, datetime.date.fromisoformat, datetime.datetime.fromisoformat,
         datetime.time.fromisoformat, uuid.UUID, ipaddress.ip_address, ipaddress.IPv4Address, json.loads,
         zoneinfo.ZoneInfo, lambda v: (v + "\xff").encode("latin-1").decode(), lambda v: [][len(v):][0],
         lambda v: datetime.datetime.strptime("2020-01-01" + v, "%Y-%m-%d"), ipaddress.ip_network,
         *(lambda v, t=t: pa.array([v]).cast(t) for t in (pa.int64(), pa.float64(), pa.date32(),
                                                           pa.decimal128(10, 2), pa.timestamp("us")))]


def raised(given, value):
    try:
        given(value)
    except Exception as e:
        return e


def through_adbc(e):
    """The exception as ADBC gives it when a connector raised it while the driver read its batches."""
    name = type(e).__qualname__ if type(e).__module__ == "builtins" else f"{type(e).__module__}.{type(e).__qualname__}"
    return RuntimeError(GET_NEXT + f"Unknown error: {e}" + TRACEBACK + f"{name}: {e}")


@pytest.mark.parametrize("given", GIVEN)
@pytest.mark.parametrize("value", [*VALUES, "Anna Secret", "Anna\nSecret", "Anna Secret " * 30])
def test_no_message_of_python_or_arrow_about_a_value_it_was_given_holds_a_piece_of_it(given, value):
    if (e := raised(given, value)) is None:
        return
    for said in (reason_line([], e, "reading the source"), reason_line([], through_adbc(e), "reading the source")):
        assert not any(value[i:i + 6] in said for i in range(len(value) - 5)), said


@pytest.mark.parametrize("error, said", [
    (lambda: datetime.date.fromisoformat("Anna Secret"), WITHHELD_DATA.format("ValueError")),
    (lambda: pa.array([987654]).cast(pa.int16()), WITHHELD_DATA.format("ArrowInvalid")),
    (lambda: pa.array([{"a": "Anna Secret"}], type=pa.list_(pa.int64())), WITHHELD_DATA.format("ArrowTypeError")),
    (lambda: zoneinfo.ZoneInfo("Anna Secret"), WITHHELD_DATA.format("ZoneInfoNotFoundError")),
    (lambda: datetime.datetime(98765, 1, 1), WITHHELD_DATA.format("ValueError")),
    (lambda: decimal.Context(Emax=9, traps=[decimal.Overflow]).create_decimal("1e99"),
     WITHHELD_DATA.format("Overflow")),
    (lambda: "Ä".encode("ascii"), WITHHELD_DATA.format("UnicodeEncodeError")),
    # a field's name, the common slip in a connector, and fixed words: shown
    (lambda: {}["city"], "KeyError: 'city'"), (lambda: [][0], "IndexError: list index out of range"),
    (lambda: open("/nonexistent/in.csv"), "[Errno 2] No such file or directory: '/nonexistent/in.csv'"),
    (lambda: "x".codec_that_is_none, "'str' object has no attribute 'codec_that_is_none'"),
    (lambda: __import__("no_such_module_here"), "No module named 'no_such_module_here'")])
def test_a_message_python_or_arrow_builds_from_a_value_is_withheld_with_its_type_and_any_other_is_shown(error, said):
    assert reason_line([], raised(lambda _: error(), None), "reading the source") == said


def test_a_key_error_is_a_value_the_connection_or_the_options_lack_only_where_they_raised_it():
    from rowvioli.reason import Connection, Options
    for given, said in [(Connection({"host": "x"}), "the connection of source erp has no url: it belongs in the "
                                                    "source's connection block, which apply stores"),
                        (Options({"rows": "x"}), "public.t: the table has no option url, which the connector reads: it "
                                                 "belongs in its definition")]:
        with pytest.raises(KeyError) as e:  # a connector that catches KeyError still catches it
            given["url"]
        assert missing_value(e.value, "erp", "public.t") == said
        assert given.get("url") is None and dict(given) == {k: v for k, v in given.items()}
    # a shakedown's: a connector's own {"city": 1}[a row's value] was taken for the connection's, with the value
    for error in [KeyError("Anna Example"), KeyError("url"), KeyError(1), ValueError("url")]:
        assert missing_value(error, "erp", "public.t") is None
    # a field's name, the common slip of a connector of one's own: shown (decision 54, item 8)
    assert reason_line([], KeyError("city"), "reading the source", "public.t", "erp") == "KeyError: 'city'"


def test_a_drivers_message_shows_a_control_or_format_character_as_a_question_mark():  # psql and a dashboard read it
    assert reason("cannot read t\x1b]0;owned\x07: no\u202eway") == "cannot read t?]0;owned?: no?way"


@pytest.mark.parametrize("message, again", [  # as the driver gives them (tried against a server)
    ('connection to server at "127.0.0.1", port 5432 failed: FATAL:  password authentication failed for user "r"', True),
    ('connection to server at "127.0.0.1", port 5432 failed: FATAL:  database "erp" does not exist', True),
    ('could not translate host name "db.invalid" to address: nodename nor servname provided, or not known', False),
    ('connection to server at "127.0.0.1", port 1 failed: Connection refused\n\tIs the server running on that host '
     'and accepting TCP/IP connections?', False),
    ('connection to server at "10.255.255.1", port 5432 failed: timeout expired', False),
    ('connection to server at "10.0.0.1", port 5432 failed: Network is unreachable', False),
    ('connection to server at "10.0.0.1", port 5432 failed: No route to host', False)])
def test_a_failed_connection_to_a_source_points_to_apply_only_where_apply_can_cure_it(message, again):
    # ticket 17, L1: a variable changed since apply; a network that is down is not cured by it
    said = reason("IO: [libpq] Failed to connect: " + message + "\n")
    assert said == "Failed to connect: " + message.partition("\n")[0] + (AGAIN if again else ""), said


def test_a_full_disk_says_the_way_out_and_keeps_the_file_postgres_names():
    message = 'could not extend file "base/16384/16385": No space left on device'
    said = reason_line([], RuntimeError(f"IO: [libpq] Failed to execute query: ERROR:  {message}\nHINT:  Check free "
                                        "disk space.\n"), "publishing")
    assert said == message + (": the target's disk is full: free space there or enlarge it, and the next run tries "
                              "again"), said


@pytest.mark.parametrize("e", [OSError(24, "Too many open files"), OSError(24, "Too many open files", "/data/a.csv")])
def test_a_limit_of_open_files_is_named_with_the_way_to_raise_it(e):
    assert reason_line([], e, "reading the source").endswith(
        "Too many open files" + (": '/data/a.csv'" if e.filename else "") + ": a limit of open files stopped the run "
        "process; raise it (ulimit -n, LimitNOFILE of a systemd unit, a container's nofile ulimit)")


def test_a_limit_of_processes_or_threads_is_named_with_the_way_to_raise_it():  # a run process under a pids limit
    said = reason_line([], RuntimeError("can't start new thread"), "reading the source")
    assert said == ("can't start new thread: a limit of processes or threads stopped the run process; raise it (a "
                    "container's pids limit, TasksMax of a systemd unit, ulimit -u)"), said


def test_a_missing_right_of_the_worker_on_a_server_not_in_english_still_gives_the_grant(monkeypatch):
    # a review's: the hint hung on the English words, so a German server's worker read only the lc_messages sentence
    from test_settings_load import german
    monkeypatch.setattr("rowvioli.reason.ROLE", "etl")
    assert reason_line([], german("42501", "keine Berechtigung für Tabelle runs"), "publishing") == (
        "a statement was refused a right in the target (SQLSTATE 42501): the worker's role lacks one in _rowvioli, as "
        'docs/operation.md "The target" lists them (GRANT <the right> ON _rowvioli.<the table> TO "etl"), or USAGE and '
        'CREATE on the mirror\'s schema (GRANT USAGE, CREATE ON SCHEMA <it> TO "etl"), or a right on the mirror or its '
        'change log, which the worker\'s role is to own (ALTER TABLE <it> OWNER TO "etl"); the target\'s server writes '
        "its messages in a language other than English, which rowvioli cannot read: ALTER ROLE <the worker's role> SET "
        "lc_messages = 'C', by a superuser, brings the precise reasons back")
    # in English its words tell which right, as before
    from test_settings_load import UPDATE, Driver
    english = Driver(f"{UPDATE}ERROR:  permission denied for table runs", "42501", "permission denied for table runs")
    assert reason_line([], english, "publishing") == (
        'permission denied for table runs: the worker\'s role lacks a right in _rowvioli, as docs/operation.md "The '
        'target" lists them: GRANT SELECT, INSERT, UPDATE ON _rowvioli.runs TO "etl"')
