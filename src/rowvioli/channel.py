"""What a run process tells its worker, one JSON object per line (docs/loading.md "A run")."""
import contextlib
import json
import sys

CHANNEL = sys.stdout  # the line to the worker; main takes it away from fd 1


def say(**line):
    print(json.dumps(line), file=CHANNEL, flush=True)


@contextlib.contextmanager
def long(what):
    """Decision 54: a step of a change that may outlast max_seconds, said to the worker, which names it if it ends the
    run meanwhile, and its end; nothing for None."""
    if what:
        say(long=what)
    try:
        yield
    finally:
        if what:
            say(long=None)
