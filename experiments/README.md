# Experiments

The scripts behind the numbers in `docs/measurements.md`. Each runs in a throwaway Postgres and needs only Docker.

## Running them

```sh
cd rowvioli/experiments
docker run -d --name rowvioli-exp --cpus 2 --memory 4g --shm-size 1g \
  -e POSTGRES_PASSWORD=x -v "$PWD":/exp:ro postgres:16-alpine -c work_mem=256MB
sleep 6

docker exec rowvioli-exp psql -U postgres -q -v n=1000000 -f /exp/01_publish.sql
docker exec rowvioli-exp psql -U postgres -q -f /exp/02_wide_table.sql
docker exec rowvioli-exp psql -U postgres -q -v n=10000000 -f /exp/03_diff_upfront.sql
docker exec rowvioli-exp sh /exp/04_hard_kill.sh
docker exec rowvioli-exp psql -U postgres -q -f /exp/05_claim.sql && docker exec rowvioli-exp sh /exp/05_claim.sh
docker exec rowvioli-exp psql -U postgres -q -v n=10000000 -f /exp/06_temp_staging.sql
docker exec rowvioli-exp psql -U postgres -q -f /exp/09_schema_changes.sql

docker rm -f rowvioli-exp

uv run --with pynacl python 07_secrets.py     # needs no database

docker run -d --name rowvioli-exp8 -e POSTGRES_PASSWORD=x -p 54408:5432 postgres:16-alpine
sleep 6
uv run --with adbc-driver-postgresql --with pyarrow --with "psycopg[binary]" --with pgpq python 08_drivers.py
docker rm -f rowvioli-exp8

docker run -d --name rowvioli-exp10 -e POSTGRES_PASSWORD=x -p 54410:5432 postgres:16-alpine
sleep 6
uv run python 10_interrupt.py                 # every case; odbc only where unixODBC has psqlODBC
cd .. && docker build -q -t rowvioli-odbc-test tests/odbc   # the image of tests/odbc/run.sh, which has both
docker run --rm --add-host=host.docker.internal:host-gateway -v "$PWD:/repo" -w /repo rowvioli-odbc-test \
  uv run --locked python -u experiments/10_interrupt.py host.docker.internal   # every case, odbc too, on Linux
docker rm -f rowvioli-exp10

docker run -d --name rowvioli-exp11 -e POSTGRES_PASSWORD=x -p 54411:5432 postgres:16-alpine
sleep 6
uv run python 11_groups.py
docker rm -f rowvioli-exp11

bash 12_keyless.sh smoke > 12_smoke.log     # every case at tiny sizes, to prove the scripts run
bash 12_keyless.sh big > 12_big.log         # only the five 10^7 cases (shape array), each with LOAD lines (CPU, disk I/O, temp files, memory, WAL of the container) before and after every step; needs 15 GB free in Docker's disk
bash 12_keyless.sh full > 12_full.log       # 25 min with BIG=0 (no 10^7 rows), as measured: MIN_MB=2500 BIG=0 WROWS=30000; the driver runs on the host, starts and removes its own container and aborts (exit 3) when the disk runs low
```

Several scripts create tables and schemas with the same names. Restart the container or create a fresh database before each script.

## What each script shows

| Script | Question | Result |
|---|---|---|
| `01_publish.sql` | How long do compare and apply take in one transaction? | 1.9 s at 10⁶ rows, 59 s at 10⁷ |
| `02_wide_table.sql` | Does the row comparison hold up at 900 columns? | 5.7 s for 100,000 rows |
| `03_diff_upfront.sql` | What is gained by computing the diff before the transaction? | 26 to 40 s compare, 15 s transaction |
| `04_hard_kill.sh` | When does Postgres release the lock of a client ended with `kill -9`? | at once, or when the running statement ends |
| `05_claim.sql`, `05_claim.sh` | Does the per-source limit hold with 12 concurrent workers? Is a dead run retried? | yes, yes |
| `06_temp_staging.sql` | What does a TEMP staging table cost? Does `ROW(...)` compare by position or by name? | no multi-core compare; by position |
| `07_secrets.py` | Does sealed-box encryption have the properties the encrypted connections rely on? | yes, all six |
| `08_drivers.py` | Can ADBC alone carry the control connection, or is a second Postgres driver needed? | ADBC alone can |
| `09_schema_changes.sql` | Does the design of schema changes (`.scratch/schema-changes/strategy.md`) hold in Postgres 16: column goes and comes, widening, key change, rename proof, locks, `pg_notify`, the ledger? | each claim prints `ok` or `FAIL: ...`; all `ok`, with the caveats in the notes it prints |
| `10_interrupt.py` | What does a run process do on SIGINT, on SIGTERM and when its worker dies, while it reads each kind of source, waits in the target, or is inside COMMIT? | SIGINT ends it at once where it waits in an ADBC call (a postgres source before its first batch, the diff, COMMIT) or in Python (the first page of an API); not while the target's COPY waits for a slow source, nor inside arrow-odbc. SIGTERM ends it at once and leaves a postgres source's query running. Findings: `.scratch/after-0.5.2/issues/01-experiment-interrupting-a-run.md` |
| `11_groups.py` | What shape does a group take: an optional `moment()` of a connector that gives several reads one moment of the source, tried with `postgres`, and the claim of a group under the counting lock? | Both ways of `moment()` (one transaction, one exported snapshot) read orders and their lines consistent 10 of 10 times, plain reads 0 of 10; the claim keeps both limits and every group whole; a group that does not fit holds back what ranks after it, else it starves (2 claims against 23 in 20 s). Findings: `.scratch/after-0.5.2/issues/19-groups-prototype.md` |
| `12_keyless.sh`, `12_keyless*.sql` | A table without a key: how much do WAL, dead tuples and time change when it is changed by the difference of two bags of rows instead of replaced (`.scratch/keyless-bloat/research.md`)? | at 10⁶ rows and 1 % changed: 21 % of the WAL, the table keeps its size, the transaction takes 0.1 s instead of 1.1 s, the run 1.9 s instead of 1.1 s; at 100 % changed the run takes 6 times as long. At 10⁷ rows and 1 %: twice the CPU, 41 % of the bytes written, 21 % of the WAL, a transaction of 2.6 s instead of 16.3 s |

## Known quirks

- `01` was measured with the default `work_mem = 4MB`, without the `-c work_mem=256MB` switch from the call above.
- `02` ends with a shared-memory error when the container runs without `--shm-size 1g`. The numbers before it are valid.
- `03` fails at its final equality check without `--shm-size 1g`. The same check passes in `06`.
- `05_claim.sh` writes many syntax errors to `/tmp/err*`. They come from idle rounds in which a worker got nothing and are harmless.
- `05` shows the claim of the first round: waiting runs and one counting lock per source. The concept now claims due tables with one counting lock for the whole target.
- `06` ends with an error on purpose: the last query shows that `ROW(b.*)` does not work when the column order differs.
- `08` connects from the host to port 54408 and takes the number of rows as an optional argument, one million by default.
- `09` runs in seconds, needs no `--shm-size`, and connects to itself with `dblink` (`host=127.0.0.1`, password `x`) to play a second session in P8 and P9. It prints `ERROR:  division by zero` in P9 on purpose: that is the transaction that fails after `pg_notify`.
- `10` plays the worker: it starts `python -m rowvioli.load` itself and watches each case for 15 s, then kills what is left. It turns on `synchronous_standby_names = 'nobody'` with `synchronous_commit = 'local'` for the whole server while it runs, so that only the transaction it marks waits after its commit point; it resets both at the end. The file case writes a CSV of 20 million rows (about 400 MB) to a temporary directory; run uninterrupted, that table filled the 23 GB disk of Docker Desktop, interrupted it stages for about 10 s. The password `x` is scrubbed from reasons, so a trigger named `exp_at_commit` reads `e***p_at_commit`.
- `11` connects from the host to port 54411 and runs in about 80 s: three 20-second runs of 8 claimers, one per rule of the claim. It adds the column `"group"` to `_rowvioli.tables` itself, since schema version 4 has none. Its source timings swing with the writer that changes the source alongside. The line `today` shows no group claims and groups partly held: today's claim knows no groups.
