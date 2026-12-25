"""rowvioli.toml, what holds for the target as a whole (decision 63)."""
import pytest

from test_apply import ready  # noqa: F401 (a fixture)

SOURCE = '[erp]\ntype = "file"\nmax_age = "1h"\nconnection = { path = "in" }\n[erp.tables]\n"t.csv" = {}\n'


def apply(rv, settings, *args):
    rv.definition({"erp.toml": SOURCE, **({"rowvioli.toml": settings} if settings is not None else {})})
    return rv.run("apply", *args, "sources")


def meta(rv):
    return rv.target("select max_running, extract(day from runs_keep)::int from _rowvioli.meta")[0]


def test_apply_writes_the_settings_and_says_what_changes_and_one_left_out_has_its_default(ready):
    r = apply(ready, 'max_running = 5\nruns_keep = "31d"\n')
    assert r.returncode == 0, r.stderr
    assert meta(ready) == (5, 31)
    assert "max_running changes from 20 to 5\nruns_keep changes from 90d to 31d\n" in r.stdout
    assert "changes" not in apply(ready, 'max_running = 5\nruns_keep = "31d"\n').stdout
    assert "runs_keep changes from 31d to 90d\n" in apply(ready, "max_running = 5\n").stdout
    assert meta(ready) == (5, 90)


def test_without_the_file_apply_leaves_what_somebody_set_by_sql(ready):
    ready.target("update _rowvioli.meta set max_running = 7")
    r = apply(ready, None)
    assert r.returncode == 0 and "changes" not in r.stdout, r.stderr
    assert meta(ready) == (7, 90)


def test_a_source_file_that_has_always_had_the_name_sets_nothing(ready):
    ready.target("update _rowvioli.meta set max_running = 7")
    ready.definition({"rowvioli.toml": SOURCE})
    r = ready.run("apply", "sources")
    assert r.returncode == 0 and "changes" not in r.stdout and "1 sources" in r.stdout, r.stderr
    assert meta(ready) == (7, 90)


@pytest.mark.parametrize("settings, says", [
    ("max_running = 0\n", "rowvioli.toml: max_running must be between 1 and 10000"),
    ("max_running = 99999999999\n", "rowvioli.toml: max_running must be between 1 and 10000"),
    ('max_running = "5"\n', "rowvioli.toml: max_running must be a whole number"),
    ('runs_keep = "30d"\n', "rowvioli.toml: runs_keep must be at least 31d: the freshness view reads the runs of a month"),
    ('runs_keep = "x"\n', "rowvioli.toml: runs_keep 'x' is not a whole number above 0"),
    ("max_runing = 5\n", "rowvioli.toml: max_runing is not a setting; it knows max_running and runs_keep")])
def test_a_wrong_setting_is_refused_before_the_target_is_asked(ready, settings, says):
    r = apply(ready, settings, "--check")
    assert r.returncode == 1 and says in r.stderr, r.stdout + r.stderr


def test_a_setting_in_a_source_file_names_where_it_belongs(ready):
    ready.definition({"erp.toml": "max_running = 5\n" + SOURCE})
    assert ("erp.toml: max_running belongs in rowvioli.toml, directly in the directory of the definition"
            in ready.run("apply", "--check", "sources").stderr)


def test_the_settings_alone_are_no_definition_which_would_disable_every_table(ready):
    ready.definition({"rowvioli.toml": "max_running = 5\n"})
    assert "holds no source" in ready.run("apply", "--check", "sources").stderr
