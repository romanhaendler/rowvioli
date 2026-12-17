"""The reason line from real driver messages, without a database."""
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
    assert reason(GET_NEXT + "Invalid: The string 'nan' is not a valid decimal256 number" + TRACEBACK
                  + "pyarrow.lib.") == "The string 'nan' is not a valid decimal256 number."
    assert reason(GET_NEXT + "Invalid: Rescaling Decimal value would cause data loss" + TRACEBACK
                  + "pyarrow.lib.Arro") == "Rescaling Decimal value would cause data loss."


def test_a_connector_exception_inside_a_traceback_is_scrubbed_first():
    message = GET_NEXT + "Unknown error: cannot connect as geheim" + TRACEBACK + "RuntimeError: cannot connect as geheim"
    assert reason(message, ["geheim"]) == "cannot connect as ***."


def test_a_bare_traceback_gives_its_last_line():
    assert reason("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad") == "ValueError: bad"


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


@pytest.mark.parametrize("message", ['invalid input syntax for type integer: "{}"', 'value "{}" is out of range for '
                                     'type integer', 'cannot parse row: "{}"'])
def test_a_quoted_value_longer_than_the_cut_is_hidden_whole_though_the_cut_took_its_closing_quote(message):
    said = reason(message.format("Anna Example, IBAN DE02120300000000202051 " * 40))
    assert said == message.format("***").partition(" is out")[0], said


@pytest.mark.parametrize("message", ['invalid input syntax for type integer: "{}"', 'value "{}" is out of range for '
                                     'type integer', 'cannot parse row: "{}"'])
@pytest.mark.parametrize("value", ['Anna "the boss" Example, ', 'Anna"s ', 'table ""Anna"" ', 'Anna\\"s ',
                                   "'Anna \"x' ", 'a: "Anna ', "O'Brien "])
def test_a_quoted_value_longer_than_the_cut_is_hidden_whole_whatever_quotes_of_its_own_it_holds(message, value):
    # a count of quotes before the cut told whether the cut fell inside the value: a quote of its own broke it
    for pad in range(len(value)):  # the cut after each of its characters
        said = reason(message.format("x" * pad + (value + "IBAN DE02120300000000202051 ") * 40))
        assert said == message.format("***").partition(" is out")[0], said


@pytest.mark.parametrize("message", ['invalid input syntax for type integer: "{}"', 'value "{}" is out of range for '
                                     'type integer', 'cannot parse row: "{}"'])
@pytest.mark.parametrize("value", ["Anna\nExample", "Anna\r\nExample", "\nAnna Example", 'Anna"\nExample',
                                   'Anna\nEx"ample', "An\nna\nExample", "Anna Example\n"])
@pytest.mark.parametrize("around", [
    "{}", "IO: [libpq] Failed to execute query: ERROR:  {}", "{}\nDETAIL:  more",
    GET_NEXT + "Unknown error: {}" + TRACEBACK + "RuntimeError: {}",
    'Traceback (most recent call last):\n  File "x.py", line 1\n    f()\nValueError: {}'])
def test_a_quoted_value_with_a_line_break_is_hidden_whole_though_the_line_kept_ends_inside_it(message, value, around):
    # the first line kept ended inside the value, which VALUE, ending at the line's last quote, did not take
    said = reason(around.replace("{}", message.replace("{}", value)))
    assert said.removeprefix("ValueError: ") == message.format("***").partition(" is out")[0], said


def test_a_key_error_is_a_value_the_connection_lacks_only_where_the_connection_lacks_that_key():
    assert missing_value(KeyError("url"), {"host": "x"}, "erp") == (
        "the connection of source erp has no url: it belongs in the source's connection block, which apply stores")
    # a connector's own row["url"], a key that is no text, none: an ordinary error
    for error, connection in [(KeyError("url"), {"url": "x"}), (KeyError(1), {}), (KeyError(), {}),
                              (ValueError("url"), {})]:
        assert missing_value(error, connection, "erp") is None
    assert reason_line([], KeyError("city"), "reading the source", "public.t", "erp") == "'city'"


def test_a_drivers_message_shows_a_control_or_format_character_as_a_question_mark():  # psql and a dashboard read it
    assert reason("cannot read t\x1b]0;owned\x07: no\u202eway") == "cannot read t?]0;owned?: no?way"
