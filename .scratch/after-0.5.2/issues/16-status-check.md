# 16: `rowvioli status --check`

**Blocked by:** 14

**Status:** ready-for-agent

**Model:** Sonnet

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 54 to 60, section "The check", testing decision 13.

## Acceptance criteria

- [ ] Testing decision 13 passes.
- [ ] An unreachable target exits 1 with the message on stderr; plain `status` exits 0 whatever the state.
- [ ] `docs/commands.md` and `docs/operation.md` describe the check with a cron example.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
