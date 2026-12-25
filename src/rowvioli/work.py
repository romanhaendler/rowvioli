"""The worker loop of `run` and `work`: ask what is claimable, start a fresh process per run."""
import contextlib
import errno
import json
import math
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime

import adbc_driver_postgresql.dbapi as adbc

from . import definition, reason, target
from .target import CLAIMABLE, sql

SCOPE = "($1::text = '' OR source = $1::text) AND ($2::text = '' OR source_table = $2::text)"
# how many runs may start now, whether anything in scope is due or loading and not tried since a `run` began ($3: a
# table somebody claimed since does not keep the `run`, its own runs it waits for anyway; one loading when it began
# does), and how many wait out their pause after a failure, until when the first
CLAIMABLE_AND_BUSY = f"""SELECT (SELECT count(*) FROM ({CLAIMABLE}) c),
                                count(*) FILTER (WHERE (status = 'loading' OR due_at <= now())
                                                 AND coalesce(attempted_at < nullif($3::text, '')::timestamptz, true)),
                                coalesce(max(length(target_table)), 0),
                                count(*) FILTER (WHERE status = 'failed' AND due_at > now()),
                                min(due_at) FILTER (WHERE status = 'failed' AND due_at > now())
                           FROM _rowvioli.status WHERE {SCOPE}"""
# what in scope is due and was not tried since a `run` began, when it stops starting runs at a crash before a claim
UNTRIED = f"""SELECT target_table FROM _rowvioli.status WHERE {SCOPE} AND status <> 'loading' AND due_at <= now()
                  AND coalesce(attempted_at < nullif($3::text, '')::timestamptz, true) ORDER BY target_table"""
# of the given runs, those whose table is no longer loading: their lock went with their connection (decision 7); one
# whose row the run closed itself has ended on its own and its answer is on its way, unless a claim closed it as lost
LOST = """SELECT r.run FROM _rowvioli.runs r JOIN _rowvioli.status s ON s.id = r."table"
           WHERE r.run = ANY(string_to_array($1, ',')::bigint[]) AND s.status <> 'loading'
             AND (r.status = 'running' OR r.reason = 'worker lost')"""

# an init under way holds its lock (target.connect), for which a claim waits (load.claim); the key in pg_locks is the
# lock's bigint in two halves
INIT = """SELECT EXISTS (SELECT FROM pg_locks WHERE locktype = 'advisory' AND mode = 'ExclusiveLock' AND granted
                           AND objsubid = 1 AND (classid::bigint << 32 | objid::bigint) = hashtext('_rowvioli')
                           AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))"""

MASCOT = """\
.----.     .~~~~~~~.     .~~~~~~~.     .~~~~~~~.     .----.
|####|     { o   o }     { o   o }     { o   o }     |    |
|####|-[#]-{   v   }-[#]-{   v   }-[#]-{   v   }-[#]-|    |
|####|     '~~~~~~~'     '~~~~~~~'     '~~~~~~~'     |####|
'----'       |   |         |   |         |   |       '----'"""


COLOURS = {"✔": "32", "✘": "31", "⚠": "33"}
WIDTH = 0  # the longest target table name in scope, so every run line's columns stand under each other; it only grows
BOUND = 60  # seconds a question of the worker to the target may wait for its answer (the keepalive's minute)
# the signals the loop has heard, (name, exit code) or None for SIGTERM to `work`: a question to the target stops
# waiting at a new one
HEARD = []


class Silent(Exception):
    """A question to the target ended without its answer: with a text past BOUND, without one at a signal."""


def ask(call, *args):
    """call(*args) in a thread of its own, so that the main thread sees signals while the driver waits inside C, and
    its result or its error. Past BOUND seconds, or at a signal, raises Silent and leaves the thread to the driver, with
    the connection it holds: the caller asks no more on that connection."""
    answer, heard = [], len(HEARD)

    def asking():
        try:
            answer.append((call(*args), None))
        except BaseException as e:
            answer.append((None, e))
    asker = threading.Thread(target=asking, daemon=True)
    try:
        asker.start()
    except RuntimeError as e:  # a pids limit: `work` asks again in two seconds, `run` ends with it
        raise Silent(f"no answer: no thread to ask it could start: {e}") from None
    end = time.monotonic() + BOUND
    while asker.is_alive():
        asker.join(0.1)  # a signal is handled within this tenth
        if len(HEARD) > heard and not answer:
            raise Silent()
        if time.monotonic() > end and not answer:
            # a silent host, or a statement that waits for a lock (an init under way): the client cannot tell them
            raise Silent(f"no answer for {BOUND} seconds: it cannot be reached, or a statement waits for a lock there "
                         "(pg_stat_activity shows it)")
    result, error = answer[0]
    if error:
        raise error
    return result


def colour():
    """Whether the lines are coloured: wherever stderr goes, a pipe or a file too, unless NO_COLOR is set,
    TERM is dumb, or stderr is the systemd journal."""
    # shortcut: the legacy Windows console prints escape codes as text (NO_COLOR=1 helps), upgrade if someone asks
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    try:  # JOURNAL_STREAM is inherited by children, so only stderr's own device and inode mean the journal
        s = os.fstat(sys.stderr.fileno())
    except (AttributeError, OSError, ValueError):
        return False
    return os.environ.get("JOURNAL_STREAM") != f"{s.st_dev}:{s.st_ino}"


def out(text):
    """Writes to stderr. Output never ends the worker: without a stderr, or with a closed one, the text is lost,
    and a write that fails (a broken pipe, a full disk) loses only its own text, so the next is tried again. A mark
    stderr cannot encode comes out as \\u2714: Python writes stderr with backslashreplace."""
    try:
        data = text.encode(sys.stderr.encoding, sys.stderr.errors)
        # past Python's buffer, where a failed text would stay and fail again at shutdown: exit code 120.
        # With -u, or under pytest, there is no buffer in between
        raw = getattr(sys.stderr.buffer, "raw", sys.stderr.buffer)
        while data and (written := raw.write(data)):  # None: a non-blocking stderr is full, the rest is lost
            data = data[written:]
    except (AttributeError, OSError, TypeError, ValueError):  # TypeError: a stream without an encoding, a StringIO
        pass


def say(text, mark=""):
    """One line on stderr: local date and time to the second, a mark or a space, the text. Nothing but scrubbed
    text. The same line everywhere; colour() adds colour."""
    when, body = time.strftime("%Y-%m-%d %H:%M:%S"), f"{mark or ' '} {reason.plain(text)}"
    if colour():
        when, body = f"\033[2m{when}\033[0m", f"\033[{COLOURS[mark]}m{body}\033[0m" if mark in COLOURS else body
    out(f"{when} {body}\n")


def loop(slots, source="", table="", once=False):
    """Every two seconds, or as soon as a run process ends, asks what in scope is claimable and starts a run
    process for each, up to `slots` at a time. With `once` it returns ({target table: answer}, crashed) when
    nothing in scope is due or loading, a table tried since it began counting as not due: each is tried once. `crashed`:
    the cause of a run process that could not start or died before it claimed anything; `once` then starts no more, so
    it cannot start processes forever, and answers the tables it did not try with that cause. Without `once`, SIGTERM
    (Ctrl+Break on Windows) makes it start nothing new and return once its runs have ended (decision 33). SIGINT
    (Ctrl+C), with or without `once`, and SIGTERM with `once`, kill the run processes, say so in one line and exit with
    130 (143 for SIGTERM); nothing is recorded, the tables close as `worker lost` (decision 7). A question to the target
    waits at most BOUND seconds, and not past a signal (ask)."""
    global WIDTH
    worker = f"{socket.gethostname()}:{os.getpid()}"
    answers, runs, crashed = {}, {}, None  # runs: process -> what it said after its claim, None until then
    # the causes said of starts that failed and of run processes that died before their claim: each said once, until
    # a round without either in which no run process waits for its claim, after a start since the last
    spell, proven = set(), False
    ended = []  # runs that ended without an answer the worker takes: their row is read, the worker's reason recorded
    signal.signal(signal.SIGINT, lambda *_: HEARD.append(("Ctrl+C", 130)))
    lines = queue.Queue()  # what the run processes say, from one reader thread each
    if once:  # `run` answers SIGTERM as Ctrl+C
        signal.signal(signal.SIGTERM, lambda *_: HEARD.append(("SIGTERM", 143)))
    else:
        for name in ("SIGTERM", "SIGBREAK"):  # Windows never delivers SIGTERM; Ctrl+Break is its stop signal
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), lambda *_: HEARD.append(None))
    conn, started, requesting, untried = None, once, bool(source), []
    since = ""  # when a `run` began, as the target's clock says: it tries each table once (decision 20)
    stopped, down, held = False, None, False  # down: when the target became unreachable; held: an init's lock, said
    while True:
        # signals first: the next question may wait a minute for a silent target
        stopping, interrupted = None in HEARD, [h for h in HEARD if h]  # None: SIGTERM to `work`
        if interrupted:
            for p in runs:
                p.kill()
                p.wait()
            say(f"stopped by {interrupted[0][0]}, {len(runs)} run{'' if len(runs) == 1 else 's'} ended")
            raise SystemExit(interrupted[0][1])
        if stopping and not stopped:
            stopped = True
            say(f"stopping, {len(runs)} run{' finishes' if len(runs) == 1 else 's finish'}")
        if stopping and not runs and not ended and not conn:  # the target was lost: nothing is left to ask it
            return answers, crashed
        try:
            conn = conn or ask(target.connect)
            # `run <source>` requests before it begins: the other way round, a worker's claim in between served the
            # request and the run skipped the table
            if requesting:
                ask(request, conn, source, table)
                requesting = False
            if once and not since:
                # in UTC and ISO, so the run processes read it back whatever DateStyle and TimeZone their session has
                since = ask(sql, conn, """SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')""")[0][0]
            if not started:
                if sys.stderr and sys.stderr.isatty():
                    out(MASCOT + "\n")
                say(f"worker {worker} started with {slots} slots on "
                    f"{ask(sql, conn, 'SELECT current_database()')[0][0]}")
                started = True
            while ended:
                answers[ended[0]["claimed"]] = record(conn, ended[0])
                ended.pop(0)
            # before the status view, which a step of init may lock too: the claims wait without a word otherwise
            if held != (None in runs.values() and ask(sql, conn, INIT)[0][0]):
                held = not held
                if held:
                    say("run processes are waiting for an init under way, which holds the schema _rowvioli: they claim "
                        "once it has finished")
            claimable, busy, width, pausing, first = ask(sql, conn, CLAIMABLE_AND_BUSY, [source, table, since])[0]
            WIDTH = max(WIDTH, width)
            end_lost(conn, runs)
            # here, so that a signal or a silent target while it is read ends `run` as at any question
            untried = ask(sql, conn, UNTRIED, [source, table, since]) if once and crashed and not runs else []
            if down:
                say(f"the target is reachable again after {time.monotonic() - down:.0f}s", "✔")
                down = None
        except (adbc.Error, Silent) as e:  # the target is unreachable: try again in two seconds (open point E11)
            if isinstance(e, Silent) and not e.args:  # a signal, handled above; the connection is left to its asker
                conn = None
                continue
            elif once or not started:  # at the start the target's message, as every command gives it
                cause = f"the target gave {e.args[0]}" if isinstance(e, Silent) else "connection to the target lost"
                lost = isinstance(e, Silent)
                if conn and not lost:  # a connection that still answers had another failure, said as the target says it
                    try:
                        ask(sql, conn, "SELECT 1")
                    except (adbc.Error, Silent):  # the driver says it in Postgres's words, `FATAL:  terminating ...`
                        lost = True
                if not lost:
                    raise
                if not (once and since):
                    raise SystemExit(cause) from None
                # `run` that began answers what it knows without the target: its runs in flight, and those whose row
                # it could not read, failed with the cause; their run processes end with it, as `worker lost`
                for claim in [*ended, *filter(None, runs.values())]:
                    if "answer" not in claim:
                        answers[claim["claimed"]] = {"status": "failed", "reason": claim.get("reason", cause)}
                        say_answer(claim, answers[claim["claimed"]])
                say(cause, "✘")
                return answers, cause
            else:
                if conn:
                    down = time.monotonic()
                    say("the target is unreachable, connecting again every two seconds: " + (
                        f"it gave {e.args[0]}" if isinstance(e, Silent)
                        else reason.reason_line(reason.target_secrets(), e, "asking the target")), "⚠")
                conn, claimable = None, 0
        if (once and not runs and (crashed or not busy)) or (stopping and not runs):
            for (name,) in untried:
                answers[name] = {"status": "failed", "reason": crashed}
                say_answer({"claimed": name, "started": time.monotonic()}, answers[name])
            if conn:
                conn.close()
            if once and not source and not answers and pausing:
                say_waiting(pausing, first)
            return answers, crashed
        # a signal heard since the top, between two questions, starts nothing new either
        failed = None
        for _ in range(starts := 0 if HEARD or (once and crashed) else min(claimable, slots - len(runs))):
            p = None
            try:
                p = subprocess.Popen([sys.executable, "-m", "rowvioli.load", worker, source, table, since],
                                     # nothing unscrubbed on stderr: a driver may print a connection value there
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                     stdin=subprocess.PIPE,  # ends with the worker: the run's sign of its death
                                     # out of the terminal's foreground group, so Ctrl+C reaches the worker alone and
                                     # the driver's SIGINT handler in the run cannot cancel its statement. Windows
                                     # ignores it: its console gives Ctrl+C to every process, and a run may record the
                                     # interrupt as its reason before the worker ends it
                                     process_group=0)
                threading.Thread(target=pump, args=(p, lines), daemon=True).start()
            except (OSError, RuntimeError) as e:  # EAGAIN under a pids limit, EMFILE, ENOMEM: a crash before the claim
                if p:  # nobody would read it: it ends before it claims, or as `worker lost`
                    with p:
                        p.kill()
                # by its errno: the file the system names (`: '/dev/null'`) or not, one limit is one cause
                failed = "a run process could not start: " + (f"[Errno {e.errno}] {e.strerror}"
                                                               if getattr(e, "errno", None) else str(e))
                # EAGAIN (its words alike on Linux and macOS, its number not), or a thread of its pump
                if re.search(r"Resource temporarily unavailable$|can't start new thread$", failed):
                    failed += ": " + reason.LIMIT
                elif getattr(e, "errno", None) == errno.EMFILE:
                    failed += ": " + reason.NOFILE
                break
            runs[p] = None
        # always: while a run process cannot start, those that run still speak, end and reach max_seconds
        heard = listen(runs, answers, ended, 2, lines)
        # a cause that stays is said once, not with every run process. A limit that fails only some starts lets claims
        # through: they do not end its spell. One limit is one cause, in the words of the process's start, of its
        # thread's, or of a run process a signal ended before its claim while the limit holds (SIGABRT is said so)
        for text, died in ((failed, False), (heard, True)):
            cause = text and (reason.LIMIT if text.endswith(reason.LIMIT) or died and reason.LIMIT in spell
                              and text.startswith("a run process ended by SIG") else text)
            if cause and cause not in spell:
                say(text, "✘")
                spell.add(cause)
        proven = not (failed or heard) and (proven or bool(starts))
        if proven and None not in runs.values():
            spell.clear()
        crashed = crashed or failed or heard  # the first: `run` starts no more from there
        if (failed or heard) and not once:  # and the next run process starts after the usual two seconds
            time.sleep(2)


def pump(p, lines):
    """Hands every line a run process says to `lines`, then "" at its end. select() cannot wait on pipes on Windows."""
    try:
        for line in p.stdout:
            lines.put((p, line))
    finally:
        lines.put((p, ""))  # without the end marker the run would hold its slot for good


def say_run(claim, outcome, text):
    """A run's line: its target table padded to WIDTH, `started`, `ok` or `failed`, the time since its claim, the text."""
    # shortcut: len() counts characters, so a name in wide (CJK) characters is padded too little, use the display width if someone asks
    secs = round(time.monotonic() - claim["started"], 1)
    secs = "" if outcome == "started" else f"{secs:.1f}s" if secs < 60 else definition.duration(int(secs))
    say(f"{claim['claimed']:<{WIDTH}} {outcome:<7} {secs:>8}  {text}", {"started": "▶", "ok": "✔"}.get(outcome, "✘"))


def say_answer(claim, answer):
    """A run's line for its answer: the counts of an `ok`, the reason of a failure."""
    if answer["status"] == "ok":
        # shortcut: a count of more than 8 digits pushes its line, widen when a run changes 100 million rows
        say_run(claim, "ok", " ".join(f"{sign + format(answer[k], ','):>11}" for sign, k in zip("+~-", ("inserted", "updated", "deleted")))
                + (f"  what changed since {answer['read_from']}" if answer.get("read_from") else ""))
    else:
        say_run(claim, "failed", answer["reason"])


def listen(runs, answers, ended, seconds, lines):
    """Reads what the run processes say, for `seconds` or until one ends, and asks a run that exceeds its
    `max_seconds` to end; one that has answered gets 5 seconds to end, then it is killed. A run that ended without an
    answer the worker takes (it was asked, lost its target connection, or died) goes to `ended`, whose row tells; one
    a signal ended, with the signal as its reason. Returns the line to say if one died before it claimed anything,
    with the cause it said."""
    end = time.monotonic() + seconds
    while (now := time.monotonic()) < end:
        for p, claim in runs.items():
            if claim and claim["deadline"] <= now:
                if "reason" in claim or "answer" in claim:  # asked the grace ago, or answered, and not ended
                    p.kill()
                    claim["deadline"] = math.inf
                    continue
                interrupt(p, claim, f"ended after max_seconds = {claim['max_seconds']}" + (
                    f" while {claim['long']}" if claim.get("long") else ""))
        wake = min([end] + [c["deadline"] for c in runs.values() if c])
        try:
            p, line = lines.get(timeout=max(0, wake - now))
        except queue.Empty:
            continue
        if line:
            # a library's print(..., end="") before the run took fd 1 glues its text to it, braces too: from the last
            # `{"` that reads, since inside the run's JSON a quote after a brace only opens an object
            says = None
            for start in reversed([m.start() for m in re.finditer(r'\{"', line)]):
                with contextlib.suppress(ValueError):
                    says = json.loads(line[start:])
                    break
            # a line the worker does not know is skipped: a library's before the run took fd 1, a newer program's
            known = {"long", "status"} if runs[p] else {"error", "claimed"}  # after its claim, before it
            if not isinstance(says, dict) or not says.keys() & known:
                continue
            try:  # a known key without a field the worker reads, a later format's, is skipped too: read before kept
                if "error" in says and not runs[p]:  # before its claim
                    p.error = says["error"]
                elif "claimed" in says and not runs[p]:  # the clock for max_seconds starts here
                    # one it cannot read, a later format's, bounds the run by the default rather than not at all
                    bound = says.get("max_seconds")
                    bound = bound if type(bound) in (int, float) else definition.DEFAULTS["max_seconds"]
                    claim = says | {"max_seconds": bound, "deadline": time.monotonic() + bound,
                                    "started": time.monotonic()}
                    say_run(claim, "started", f"run {says['run']}")
                    runs[p] = claim
                elif "long" in says:  # a step of a change that may outlast max_seconds, or its end (decision 54)
                    runs[p]["long"] = says["long"]
                else:  # its answer: 5 seconds to end
                    if says["status"] != "ok" and ("reason" in runs[p]
                                                   or says["reason"] == "connection to the target lost"):
                        # asked by the worker, whose reason wins, or unable to record its own: its row tells once
                        # it ended
                        runs[p].setdefault("reason", says["reason"])
                    else:
                        table = says.pop("table")
                        say_answer(runs[p], says)
                        answers[table] = runs[p]["answer"] = says
                    runs[p]["deadline"] = min(runs[p]["deadline"], time.monotonic() + 5)
            except KeyError:
                pass
            continue
        p.wait()  # end of its output: the process has ended
        claim = runs.pop(p)
        # a negative code is the signal that ended it: SIGABRT of Python that cannot start a thread, SIGKILL of the
        # system out of memory. Only the worker sees it: a claim that finds the run's lock free says `worker lost`
        how = next((f"by {s.name}" for s in signal.Signals if s == -p.returncode), f"with exit code {p.returncode}")
        why = ("; the system ends a process so when memory runs out: give the worker more memory, or fewer slots"
               if -p.returncode == getattr(signal, "SIGKILL", None) else "")  # none on Windows
        if claim and "answer" not in claim:  # asked, lost, or died after its claim (kill -9)
            if p.returncode < 0:  # the worker's own kill after the grace comes with its reason, which stays
                claim.setdefault("reason", f"the run process was ended {how}{why}")
            ended.append(claim)
        if claim is None and p.returncode != 0:
            said = f"a run process ended {how} before it claimed anything" + (
                f": {p.error}" if hasattr(p, "error") else "") + why
            return said + (f"; likely {reason.LIMIT}" if p.returncode == -signal.SIGABRT
                           and not said.endswith(reason.LIMIT) else "")
        return None
    return None


def interrupt(p, claim, reason):
    """docs/target.md "Order when finishing": asks a run to end, as SIGINT does, which its driver turns into a cancel
    of what it waits for, the read of its source too; listen kills it after 5 seconds of grace, and once it has ended
    record() reads its row and writes the reason. Windows cannot send SIGINT to a process (Python's documentation): it kills at once."""
    claim["reason"], claim["deadline"] = reason, time.monotonic() + 5
    p.kill() if os.name == "nt" else p.send_signal(signal.SIGINT)


def end_lost(conn, runs):
    """Asks a run whose connection to the target is gone to end: it notices only at its next statement, which may
    come after a long read of its source, and it can never publish. One that already answered is left to end."""
    waiting = {c["run"]: p for p, c in runs.items() if c and "answer" not in c and "reason" not in c}
    for (run,) in ask(sql, conn, LOST, [",".join(map(str, waiting))]) if waiting else []:
        # polled after the question: a process that died (kill -9) let go of its lock only by dying, and is `worker lost`
        if waiting[run].poll() is None:
            interrupt(waiting[run], runs[waiting[run]], "connection to the target lost")  # said once it has ended


def record(conn, claim):
    """The answer and line of a run the worker did not hear finish (it ended it, lost it, or saw it die): its row is the
    truth, since the publishing transaction writes the `ok`. The worker's reason goes on the run, unless it published,
    and on its table, unless a later claim owns it: the reason the run wrote when asked, or the `worker lost` of a claim
    that found its lock free, gives way to it. A run that died without one keeps `worker lost` from the view; one whose
    answer the worker did not understand, the reason it wrote."""
    if "reason" in claim:  # waits for a publish still committing, then leaves its `ok`
        ask(sql, conn, """WITH r AS (UPDATE _rowvioli.runs SET status = 'failed', reason = $2,
                                       finished_at = coalesce(finished_at, clock_timestamp())
                                 WHERE run = $1 AND status <> 'ok' RETURNING "table")
                     UPDATE _rowvioli.tables t SET reason = $2 FROM r
                      WHERE t.id = r."table" AND NOT EXISTS (SELECT FROM _rowvioli.runs n WHERE n."table" = t.id AND n.run > $1)""",
            [claim["run"], claim["reason"]])
    # FOR SHARE waits for a publish still committing (a run killed at COMMIT), as the UPDATE above does
    [(status, cause, since, *counts)] = ask(sql, conn, "SELECT status, reason, read_from, inserted, updated, deleted FROM _rowvioli.runs"
                                                " WHERE run = $1 FOR SHARE", [claim["run"]])
    answer = ({"status": "ok"} | dict(zip(("inserted", "updated", "deleted"), counts))
              | ({"read_from": since} if since else {}) if status == "ok"
              else {"status": "failed", "reason": cause or "worker lost"})
    say_answer(claim, answer)
    return answer


def request(conn, source, table):
    """The request of `run <source> [<table>]`, asked by the loop (ask), or the message for a name that is none."""
    requested = sql(conn, f"""UPDATE _rowvioli.tables SET requested_at = now()
                               WHERE id IN (SELECT id FROM _rowvioli.status WHERE {SCOPE}) RETURNING id""",
                    [source, table])
    like = [] if requested or not table else sql(
        conn, "SELECT source_table FROM _rowvioli.status WHERE source = $1 AND right(source_table, $3::int) = $2::text",
        [source, "." + table, len(table) + 1])
    # a first name that is no source: the person may have given the table, so look for the source that holds it
    is_source = requested or sql(conn, "SELECT 1 FROM _rowvioli.status WHERE source = $1", [source])
    sources = [] if is_source else [r[0] for r in sql(
        conn, "SELECT DISTINCT source FROM _rowvioli.status WHERE right(source_table, $2::int) = $1::text",
        ["." + source, len(source) + 1])]
    row = [] if is_source else sql(conn, "SELECT enabled FROM _rowvioli.sources WHERE name = $1", [source])
    if row:  # a source of the definition's past or without tables yet: not a mistake in the name
        raise SystemExit(f"{source} has no tables; `rowvioli list {source}` prints them" if row[0][0]
                         else f"{source} is not in the definition any more")
    if not is_source:
        raise SystemExit((f"{source} {table}: " if table else "") + f"{source} is no source: the first name of `run` is a source, the second a table"
                         + (f"; did you mean `rowvioli run {sources[0]} {source}`" if len(sources) == 1 else ""))
    if not requested:
        raise SystemExit(f"{source} {table}".strip() + ": no enabled table has this name"
                         + (f"; did you mean {like[0][0]}" if len(like) == 1 else ""))


def say_waiting(n, due):
    """`run` without names loaded nothing while `n` tables wait out the pause after a failure: says so on stderr."""
    due = due.astimezone()
    when = due.strftime("%H:%M:%S" if due.date() == datetime.now().date() else "%Y-%m-%d %H:%M:%S")
    say(f"{n} table{'s wait out their pause' if n > 1 else ' waits out its pause'} after a failure, the first "
        f"until {when}; `rowvioli run <source>` loads them now")
