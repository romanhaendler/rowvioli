# 23: Groups: one moment of the source, the contract, the decision

**Blocked by:** 22

**Status:** wontfix

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 63, 77 and 78, the point "One moment of the source" and "A new decision". Build on the answer of ticket 19.

## Acceptance criteria

- [ ] The tables of a group from a `postgres` source are read in one snapshot (test: the source changes both tables in one transaction between the reads).
- [ ] The addition to the contract is optional: the connector under `tests/connector` and `file`, `rest`, `odbc` work unchanged; `docs/connector-guide.md` describes it.
- [ ] A new decision in `docs/decisions.md` takes up decision 8 with its price; `docs/definition.md` says that only a connector that can gives one moment; `CHANGELOG.md` has the groups.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Left out of 0.6.0 by the owner on 2026-12-02: as long as only a `postgres` source can give one moment and every other group promises no more than one `_loaded_at`, the risk that a user reads more into `group` than it gives is too high. What was found stays in ticket 19 (`experiments/11_groups.py`).
