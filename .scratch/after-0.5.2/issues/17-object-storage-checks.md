# 17: Object storage: how the checks of a directory carry over

**Blocked by:** none

**Status:** resolved

**Model:** Opus

**Release:** 0.6.0

Spec: `.scratch/after-0.5.2/spec.md`. Behaviour reference: `README.md`, `GLOSSARY.md`, `docs/decisions.md`. Tests: the existing seam (`tests/conftest.py`), real processes against PostgreSQL in Docker, no import of the program. Every text in the repository is English. The benchmarks in `bench/` are not run.

## What to build

A look, no change to `src/`. Spec section "Files from object storage". Read `src/rowvioli/connectors/file.py` and its tests and say for each check (a table inside its `path`, the kind by extension, empty files, patterns expanded so that each object is checked, `tables` for `list`, the scrubbing of reasons) by which means it holds for `s3://`, tried against an S3-compatible store in a container with the installed DuckDB. Also: what DuckDB fetches at the first read and how a worker without internet access gets it; how the secret stays in the run's process; which store image the harness should start and how the tests skip without it (prior art: the pooler's tests).

## Acceptance criteria

- [x] The answer stands under `## Answer` here, per check, with the DuckDB statements that were tried and what they returned.
- [x] Anything the spec assumes that DuckDB does not do is named, with the smallest way out.
- [ ] The whole suite passes (`uv run pytest`); `CHANGELOG.md` has the change under its release where a user can notice it.
  Not run: this ticket changes no code, and a user notices nothing, so `CHANGELOG.md` has no line for it.

## Answer

Tried on 2026-12-02 with the installed DuckDB 2.0.0 (macOS, arm64) against `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`
in a container, objects written with DuckDB's `COPY ... TO 's3://...'`. The secret used for all of it:
`CREATE SECRET s (TYPE s3, KEY_ID ?, SECRET ?, ENDPOINT ?, URL_STYLE 'path')`. Bucket `exports` holds `daily/`
(`orders_1.csv`, `orders_2.csv`, `orders_3.parquet`, `empty.csv` of 0 bytes, `note.txt`, `a[1].csv`, `star*.csv`,
`sub/deep.csv`) and `daily2/leak.csv`; bucket `other` holds `secret.csv`.

**`pathlib` does not carry over.** `Path("s3://exports/daily") / "orders_1.csv"` is `s3:/exports/daily/orders_1.csv`,
and `.resolve()` puts the working directory in front. Every check below works on the address as a string
(`posixpath` for the suffix and the parent).

### A table inside its `path`

`resolve()` and `is_relative_to` have nothing to resolve: S3 has no `..`, a key is a string.

- `read_csv('s3://exports/daily/../../other/secret.csv')` and `.../daily/../daily2/leak.csv`: HTTP 403
  `SignatureDoesNotMatch`. MinIO refuses, but by accident and with a reason that blames the key; another store may
  read the key literally or normalize it. `glob('s3://exports/daily/../daily2/*')`: 400 `XMinioInvalidResourceName`.
  `.../daily/./orders_1.csv`: 403; `.../daily//orders_1.csv`: 400.
- `glob('s3://exports/daily*/*.csv')` lists `daily2/leak.csv` too: a check by prefix without the slash lets a sibling
  in.

The smallest way: refuse a table whose `/`-separated parts include an empty one, `.` or `..` (this covers a leading
`/` and `//`), with today's reason; and keep the check that every listed object starts with `path` + `/`. `path`
itself is escaped (`glob.escape`) where it goes into a pattern.

### The kind by extension

Unchanged in substance: `posixpath.splitext(name)[1].lower()` against `READERS`. `parquet_schema('s3://...')` (the
check for decimals of more than 38 digits) works on an object: `[('duckdb_schema', None), ('id', None), ('v', None)]`.

### Empty files

`read_csv('s3://exports/daily/empty.csv')` returns `[]` without an error (locally DuckDB reads such a file as one
column), so the check is needed as much as on disk.
`SELECT filename, size FROM read_blob([...'empty.csv', ...'orders_1.csv'])` gives `0` and `9`, and it does not read
the content: for an object of 62 MB `size` took 0.014 s, `octet_length(content)` 0.84 s. For 1100 objects of a
pattern `read_blob` gave all sizes in 0.3 s.

### Patterns expanded so that each object is checked

`glob.glob(table, root_dir=base)` becomes `SELECT file FROM glob(?)` with `path + "/" + table`.

- `glob('s3://exports/daily/orders_*.csv')`: the two CSVs. `*` does not cross a `/`: `daily/*` lists no
  `sub/deep.csv`, as Python's glob. A listing of 1100 objects (past S3's page of 1000) came whole, in 0.24 s.
- **`?` is not a wildcard in DuckDB's S3 glob**, which the spec assumes it is (the connector takes `*` or `?` as a
  pattern). `glob('s3://exports/daily/?rders_1.csv')` returns that string itself. `[1]` is a class:
  `read_csv('s3://exports/daily/a[1].csv')` finds nothing. Smallest way out: list with every `?` replaced by `*`, then
  keep the names `fnmatch.fnmatchcase(name, table)` matches: a pattern then means what it means for a directory.
- **`glob` of a name without a wildcard returns it unchecked**: `glob('s3://exports/daily/missing.csv')` gives
  `missing.csv` back. A single name is checked by `read_blob`'s size (the HEAD), whose 404 becomes today's
  `no such file in <path>`; or by the same listing as a pattern, which also gives the bucket's refusal in one place.
- Escaped names read: `read_csv(?)` with `glob.escape('s3://exports/daily/a[1].csv')` gives `[(7,)]`, with
  `star*.csv` gives `[(8,)]`, also within a list. So `paths = [glob.escape(...)]` carries over as it is.
- The readers take objects as they take files: `read_csv([...orders_1.csv, ...orders_2.csv], all_varchar = true,
  skip = 0)` gives `[('1', 'a'), ('2', 'b')]`; `read_parquet` gives `[(3, 'c')]`. Each file of a pattern is still
  opened once alone for its shape (`shapes`): over S3 that is at least one request per object before the read.

### `tables` for `list`

`SELECT file FROM glob('s3://exports/daily/*')` gives the seven objects of the prefix and no `sub/deep.csv`; filtered
by `READERS` and cut to the name after `path + "/"`, that is `tables`. It returns only the column `file`.

### Scrubbing of reasons

What `load.reason_line` makes of DuckDB's errors (tried by calling it with the connection's values):

| Case | Reason |
|---|---|
| Wrong secret (`SignatureDoesNotMatch`) or key id (`InvalidAccessKeyId`) | `HTTP Error: HTTP GET error reading 's3://exports/daily/orders_1.csv' (HTTP 403 Forbidden)` |
| No such object | `HTTP Error: HTTP HEAD error checking 's3://exports/daily/missing.csv' (HTTP 404 Not Found)` |
| No such bucket, at the listing | `HTTP Error: HTTP GET error listing 's3://nobucket/daily/' (HTTP 404 Not Found)` |
| Endpoint not reachable | `IO Error: Could not connect to server error for HTTP GET to 'http://127.0.0.1:1/exports/?encoding-type=url&list-type=2&prefix=daily%2F'` |
| Host unknown | `IO Error: Could not resolve hostname error for HTTP GET to 'http://no-such-host.invalid:9000/exports/?...'` |

No message held the key id or the secret; each names the bucket. The S3 code (`InvalidAccessKeyId`, `NoSuchBucket`)
stands on the third line and is cut. With `readable = ("path",)` (`load.py`, `connection_values`):

- **`endpoint` is scrubbed** out of the unreachable line: `GET to '***/exports/...'`.
- **`region` is scrubbed wherever its text occurs.** R2's region is `auto`: DuckDB's CSV messages say `auto_detect`,
  which would read `***_detect`.

Smallest way out: `region` and `endpoint` readable beside `path` (neither is secret); this overturns "every other
value is scrubbed" of the spec in one word, so the owner decides. A reason of the connector's own for a 403 (`the
store refused <path>`) would say more than `HTTP 403 Forbidden`; not needed for story 84.

### The values of the connection

The spec's four values are not enough for MinIO:

- DuckDB's default is the virtual-host style: `ENDPOINT '127.0.0.1:<port>'` without `URL_STYLE` asks
  `http://exports.127.0.0.1:<port>/...` (`Could not resolve hostname`); with `localhost` it even reaches MinIO and
  reads the wrong bucket (404).
- Without a scheme the endpoint is HTTPS (`SSL connect error`). DuckDB 2.0.0 takes the scheme in the value:
  `ENDPOINT 'http://127.0.0.1:<port>'` reads.

Smallest way out, no fifth value: `endpoint` is written with its scheme, and with an `endpoint` the connector sets
`URL_STYLE 'path'` (MinIO, R2 and Google's interface take it; S3 itself needs no endpoint).

### What DuckDB fetches at the first read, and a worker without internet

`httpfs` is not installed with the package (`duckdb_extensions()`: `NOT_INSTALLED`). The first `CREATE SECRET (TYPE
s3 ...)` or the first `s3://` address installs and loads it by itself (`autoinstall_known_extensions` and
`autoload_known_extensions` are on), 1.4 s here, from
`http://extensions.duckdb.org/v2.0.0/<platform>/httpfs.duckdb_extension.gz` into
`~/.duckdb/extensions/v2.0.0/<platform>/`: 19.7 MB on `osx_arm64`. A connection without a key
(`PROVIDER credential_chain`) fetches `aws` as well: 51.8 MB.

Without internet (an empty extension directory, the repository not answering), the reason is
`An error occurred while trying to automatically install the required extension 'httpfs: Failed to download extension
"httpfs" at URL "http://.../v2.0.0/osx_arm64/httpfs.duckdb_extension.gz"`.

Bringing it along, tried: on a machine of the same platform and the same DuckDB version run
`python -c "import duckdb; duckdb.sql('INSTALL httpfs'); duckdb.sql('INSTALL aws')"`, copy
`~/.duckdb/extensions/v2.0.0/<platform>/` into the worker's user's home. A copy of that directory with the repository
unreachable read the object. A new DuckDB version is a new directory: an upgrade brings it again. The worker's user
needs a home it can write to, or one where the files already lie.

### How the secret stays in the run's process

`read` opens its own `duckdb.connect()` in the run's process. `CREATE SECRET` without `PERSISTENT` is temporary:
`duckdb_secrets()` says `persistent = False, storage = memory`, and nothing appeared under
`~/.duckdb/stored_secrets`. It goes with the connection (`db.close()` in `keep_open`) and the process. `CREATE SECRET`
takes its values as parameters (`KEY_ID ?, SECRET ?, ENDPOINT ?`, tried: it read), so no value is quoted into the
statement. `duckdb_secrets()` shows `secret=redacted`, the key id in clear.

Without a key, `PROVIDER credential_chain` read with `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the
environment. With nothing found, `CREATE SECRET` itself fails: `Secret Validation Failure: no profile 'default' found
in config file /Users/.../.aws/config`, a reason that comes at the read, as any other.

### The store for the harness

`pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, 199 MB, already on this machine (nothing was pulled); the trials ran on
it. `docker run -d --label rowvioli-test -e MINIO_ROOT_USER=... -e MINIO_ROOT_PASSWORD=... -p 127.0.0.1::9000 <image>
server /data`, ready within three seconds. A bucket is `docker exec <it> mkdir -p /data/<bucket>` (tried). Objects
are written by the test through DuckDB's `COPY ... TO 's3://...'`; a file put into `/data/<bucket>/` directly is no
object (listing empty, 404). As the pooler's tests (`tests/test_run_mistakes.py`, `POOLER`): `docker image inspect`
fails → `pytest.skip("docker pull <image> to run it")`; one container per session, removed with `-v` at its end. The
first session also needs `httpfs` (internet, or the directory brought along), else the read fails with the reason
above.

Not tried: S3 itself, R2, GCS; a store other than MinIO for `..`; a key with a literal `?`; Linux.

## Comments

Resolved on branch `after-0.5.2`, from t-17 (6591665); in 0.6.0.
