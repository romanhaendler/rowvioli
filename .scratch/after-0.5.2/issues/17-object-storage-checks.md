# 17: Object storage: how the checks of a directory carry over

**Blocked by:** none

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

A look, no change to `src/`. Spec section "Files from object storage". Read `src/rowvioli/connectors/file.py` and its tests and say for each check (a table inside its `path`, the kind by extension, empty files, patterns expanded so that each object is checked, `tables` for `list`, the scrubbing of reasons) by which means it holds for `s3://`, tried against an S3-compatible store in a container with the installed DuckDB. Also: what DuckDB fetches at the first read and how a worker without internet access gets it; how the secret stays in the run's process; which store image the harness should start and how the tests skip without it (prior art: the pooler's tests).

## Acceptance criteria

- [ ] The answer stands under `## Answer` here, per check, with the DuckDB statements that were tried and what they returned.
- [ ] Anything the spec assumes that DuckDB does not do is named, with the smallest way out.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
