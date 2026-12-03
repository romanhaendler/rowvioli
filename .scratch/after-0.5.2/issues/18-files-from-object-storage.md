# 18: A `file` source may lie in object storage

**Blocked by:** 10, 17

**Status:** resolved

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 79 to 87, section "Files from object storage", testing decision 15. Build on the answer of ticket 17. Blocked by 10 only for the order of the releases.

## Acceptance criteria

- [x] Testing decision 15 passes against the store in a container; the tests skip with their reason where the image is missing; the containers are removed after the session.
- [x] No secret in any reason; `path` stays readable.
- [x] A new decision beside decision 38 on `httpfs`; `docs/connectors.md` (limits, story 87), `docs/package.md` (story 86) and `docs/definition.md` say it.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

- Deviation from the spec, decided by assumption (the owner was asked and has not objected): `region` and `endpoint` stay readable in reasons beside `path`; `key_id` and `secret` are scrubbed. Ticket 17 found that `endpoint` and `region` would otherwise be cut out of DuckDB's own words (`auto_detect`). Written in decision 56.
- The decision is number 56; another ticket of the release that adds a decision may need renumbering at the merge.

Resolved on branch `after-0.5.2`, from t-18 (40a7f86); in 0.6.0.
