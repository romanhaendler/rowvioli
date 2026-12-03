# 06: The key file is checked at the start; `key new` says what not to commit

**Blocked by:** none

**Status:** resolved

**Model:** Sonnet

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 15 to 17, implementation decisions "The key file is read at the start" and "`key new` says more, writes nothing more", testing decision 5.

## Acceptance criteria

- [x] Testing decision 5 passes for garbage, a wrong length and an empty file, each for `run`, `work` and `list`: the path, what is wrong, where the right file comes from; no `Incorrect padding`.
- [x] `key new` names that `worker.key` is not to be committed and writes no `.gitignore`; the README says the same where `key new` is introduced, with the `.gitignore` line.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-06 (90f5806); in 0.6.0.
