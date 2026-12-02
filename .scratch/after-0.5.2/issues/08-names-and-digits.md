# 08: Control and format characters in names; the digits of a duration

**Blocked by:** none

**Status:** resolved

**Model:** Sonnet

**Release:** 0.5.3

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

Spec stories 20 to 24, implementation decision "Names", testing decision 7.

## Acceptance criteria

- [x] Testing decision 7 passes: a control character in a connector option's name and in `type`, and a format character (category Cf) in a source name, `target_schema` and `target_table` are refused by `apply` with the character as an escape; `sep = "\t"` keeps working.
- [x] Every line and cell the program prints shows a format character as `?` (a CSV header that carries U+202E is the test).
- [x] `max_age = "1٣h"` gets a message that says the digits 0 to 9.
- [x] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.

## Comments

Resolved on branch `after-0.5.2`, from t-08 (4c593fc); in 0.6.0.
