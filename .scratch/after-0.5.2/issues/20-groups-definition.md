# 20: Groups: `group` in the definition and what `apply` refuses

**Blocked by:** 10, 19

**Status:** wontfix

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 64 to 68 and 75, the points "`group`" and "`apply` checks". The setting reaches `_rowvioli.tables`; nothing loads differently yet.

## Acceptance criteria

- [ ] Every refusal of `apply` of the spec passes as a test, naming the two tables and the setting, or the way out for `parallel`.
- [ ] A group of one table is allowed; a table joins or leaves a group at the `apply` that says it.
- [ ] `GLOSSARY.md` has **Group**; `docs/definition.md` has the setting.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Left out of 0.6.0 by the owner on 2026-12-02: as long as only a `postgres` source can give one moment and every other group promises no more than one `_loaded_at`, the risk that a user reads more into `group` than it gives is too high. What was found stays in ticket 19 (`experiments/11_groups.py`).
