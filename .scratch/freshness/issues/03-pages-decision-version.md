# 03: Glossary, decision 60, the pages, the changelog, version 0.8.0

Status: ready-for-agent
Model: Sonnet
Blocked by: 01

Spec: `../spec.md`. Stories 33 to 38 and "What this changes in what 0.6.0 built".

## What to build

- `GLOSSARY.md`: Maximum age, Age, Due, Promise as the program is now; new terms Late and Usual run time.
- `docs/decisions.md`: decision 60 with its price and the rejected alternatives of the spec; decisions 20 and 22
  marked "Changed by decision 60", their text unchanged; the list of rounds at the top.
- `docs/loading.md` (the table of facts, the due rule), `docs/target.md` (schema version 6, the columns of
  `status`, "Freshness" no longer strict), `docs/definition.md`, `docs/operation.md` (`late`, the two warnings and
  the way out of each, `--check`), `README.md` (the sentence about freshness, the examples of `status` with the
  column `late`).
- `CHANGELOG.md`: 0.8.0, with what a working set-up can notice (the age counts from the read, tables load somewhat
  more often, schema version 6 and every worker updated with it, `--check` breaks on a late table).
- `pyproject.toml`: version 0.8.0 (and the lock file, if it names it).

Every text is English. Read the code of ticket 01 on the integration branch for what is true; do not copy the spec
where the code differs, and say in the report where it does.

## Acceptance

- The tests that read the pages (`tests/test_guide.py`, `tests/test_try_it.py`, `tests/test_licences.py`) are green.
- No page says "never older than" without the two conditions, and none explains "about 91 %".
