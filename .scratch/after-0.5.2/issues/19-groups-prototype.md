# 19: Groups: prototype of the connector contract and the claim

**Blocked by:** 04

**Status:** ready-for-agent

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

A prototype, nothing merged into `src/`. Spec section "Groups", the points "Claim" and "One moment of the source". Find the shape of (a) the optional addition to the connector contract that gives one moment for several reads, tried with the `postgres` connector (one transaction, one snapshot), and (b) the claim of a group under the counting lock, tried with concurrent workers (prior art: `experiments/05_claim.*`). Say how tickets 20 to 23 should be cut if this cut does not fit; if a ticket seems to need more than Opus, cut it smaller.

## Acceptance criteria

- [ ] The answer stands under `## Answer` here: the contract's addition as a signature with its semantics, the claim as SQL, both with what was run and observed.
- [ ] The price in run time and in held locks is stated in numbers from the prototype.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments
