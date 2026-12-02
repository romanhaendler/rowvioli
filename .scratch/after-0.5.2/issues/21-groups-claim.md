# 21: Groups: a group is claimed as one

**Blocked by:** 20

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 69 and 70, the point "Claim". Build on the answer of ticket 19.

Recut after ticket 19: the process that claims a group loads all its tables, one after the other, and publishes each in its own transaction as today. The one publishing transaction is ticket 22.

## Acceptance criteria

- [ ] A request for one table of a group (`rowvioli run erp public.orders`, `requested_at`) claims the group.
- [ ] A group takes one slot of a worker and counts with all its tables against `parallel` and the total limit; under concurrent workers the limits are never exceeded (test).
- [ ] A run in flight finishes as it was claimed.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
