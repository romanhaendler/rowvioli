# 09: The pages say what is true: open points, `.scratch` status lines, CI matrix

**Blocked by:** none

**Status:** resolved

**Model:** Sonnet

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 25, 27 and 28, implementation decision "Pages and housekeeping". Text and configuration only. Story 26 belongs to ticket 10.

For story 28, find which released CPython versions all dependencies (with the extras `file`, `odbc`, `rest`) ship wheels for, on PyPI today; the matrix and the classifiers name exactly those.

## Acceptance criteria

- [x] `docs/open-points.md`: the first line names the release, no empty section, the migration described as built.
- [x] Each `.scratch` file the spec names says `resolved` and where its work went (find the commit or branch in `git log`); `migration/spec.md` keeps what is truly not built.
- [x] `.github/workflows/tests.yml` and the classifiers in `pyproject.toml` agree; `uv lock` still resolves.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-09 (8f74901); in 0.6.0.
