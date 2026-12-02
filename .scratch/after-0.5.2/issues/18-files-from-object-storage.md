# 18: A `file` source may lie in object storage

**Blocked by:** 10, 17

**Status:** ready-for-agent

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 79 to 87, section "Files from object storage", testing decision 15. Build on the answer of ticket 17. Blocked by 10 only for the order of the releases.

## Acceptance criteria

- [ ] Testing decision 15 passes against the store in a container; the tests skip with their reason where the image is missing; the containers are removed after the session.
- [ ] No secret in any reason; `path` stays readable.
- [ ] A new decision beside decision 38 on `httpfs`; `docs/connectors.md` (limits, story 87), `docs/package.md` (story 86) and `docs/definition.md` say it.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
