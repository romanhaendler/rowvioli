# Signatures: a change log that can prove nobody touched it

Status: wontfix

Not needed at present (owner, 2026-12-03): no user or auditor asks for it, it protects only against a writer of the
target without the worker key, it needs a place outside the target to hold its promise, and it costs 30 to 40 % on a
first load and new stops. The concept stays as groundwork; a concrete demand is what would revive it. Three gaps
found after this was written are not worked in: a run should stop where a table has signatures and no change log,
`sign` should show what `verify` would report before it signs, and a new major version of PostgreSQL may change a
type's text form (verify before the upgrade, sign after).

Written 2026-12-03 for the owner, who asked for a concept of "audit safety" worked out to the last pitfall. Based on
0.6.0 (`32e8ff6`). Every number and every "tried" below is from that day, against the released program in a
throwaway PostgreSQL 14, 16 and 17 on one laptop; the scripts are not in the repository. Nothing is built. A first
draft was reviewed against the code the same day, and what the review found is worked in (the two rules under
"Solution" come from it).

Companion: `.scratch/as-of/spec.md` (the table at a moment). Either can ship without the other; each needs a step of
the schema version, and shipped together they share one (see "Schema version").

The word is **signature**, not seal: connections are "sealed" in this repository (`seal.py`, decisions 15 and 50,
`docs/definition.md`), and the word stays theirs.

## Problem Statement

A change log that exists is complete (decision 40), and nothing protects it. The worker's role owns mirror and change
log, so whoever has that role, or is a superuser of the target, can change or delete an old row of
`raw_erp.customers__log`, and nothing notices: the history view then shows a past that never was. The history is a
claim, not evidence.

This matters where the mirror is the only audit trail: an Informix or SQL Server ERP without an audit module has no
record of when a customer's bank account changed; the mirror's change log has "what, and when it was seen", and its
worth depends on whether it can be trusted afterwards.

What the research of that day found and did not find:

- GoBD (Tz. 107) accepts immutability by software means and wants changes of master data in a history that cannot
  be changed itself. It speaks of the system that keeps the books. No source said that auditors ask this of a
  reporting copy. The demand is the owner's judgement, not a finding, and nothing here is legal advice.
- SQL Server Ledger is the reference for "tamper-evident": hashes per transaction, chained, digests kept outside the
  database, a verification that recomputes. Microsoft says of it what holds here too: it does not prevent tampering,
  it shows it, and without a digest kept outside an administrator can rewrite everything.
- No small loading tool has anything like it (absence of evidence, not proof).

## Solution

**A run signs what it writes into a change log, and `rowvioli verify` shows whether a change log is still what the
runs wrote.** In the publishing transaction the run computes a digest of the rows it writes, signs a small record
with a key derived from the worker key, and appends it to `_rowvioli.signatures`. Each signature names the one
before it.

Two rules carry everything else:

1. **A run signs only what runs wrote.** Before a run rewrites old rows (pruning, a widened type) it checks them
   against their signatures, and it compares the change log's columns with the last signature before it changes
   them. What it finds changed, it does not sign over: it stops, nothing is published, and the reason says so.
2. **What a run did not do, a person signs.** `rowvioli sign <source> <table>` signs a change log as it is. That
   signature stays in the chain and in every answer of `verify`.

```
$ rowvioli verify
target             state  rows       signatures  head              vouched for
raw_erp.customers  ok     1,204,331  4,212       9c1f0e6a77b2d410  since 2026-01-03 07:58 (first signature)
raw_erp.orders     ok     8,330,912  9,100       03ab5519c2e07f6d  since 2026-01-03 07:59 (first signature), pruned 2026-12-02 03:00
raw_crm.leads      ok       310,008    771       7be20c11a09d4f35  since 2026-11-20 14:02 (signed by hand)
raw_crm.contacts   run 3118 (2026-11-02 10:15:04+00): the change log has 211 rows of this run, its signature says 212
raw_files.prices   no change log
$ echo $?
1
```

- No setting. A table with a change log is signed; one without has nothing to sign.
- One new table (`_rowvioli.signatures`), one new public file (`signing.pub`), three new commands (`verify`; `sign`
  for what a person must decide; `key signing`, which prints the public key), one word more in the lines a run
  prints.
- Whoever can write the target and does not hold `worker.key` can forge no signature. Whoever holds `signing.pub`,
  which is public, can verify.
- **What `ok` says**: every row of the change log written since the moment under "vouched for" is the row a run
  wrote, none is missing, none was added, and the columns are the ones the runs left. For rows older than that
  moment it says that they are as they were found then, by a first signature or by a person.
- **What it shows only with a head kept outside the target** (`--known`): the newest runs removed together with
  their signatures, and a target put back to an older state.
- **What it never shows**: that the source was right, who changed something in the source, a change of the mirror
  (the change log is what is signed), or anything forged by a holder of `worker.key`.

## User Stories

### Signing

1. As an auditor, I want every run that writes rows into a change log to sign exactly those rows in the transaction that publishes them, so that no published row is without a signature and no signature without its rows.
2. As an auditor, I want each signature to name the one before it of the same table, so that one removed from the middle, or two swapped, show.
3. As an auditor, I want the signature made with a key that only a holder of `worker.key` has, so that write access to the target is not enough to forge one.
4. As an operator, I want no setting and no step: the first successful run of a table after the upgrade signs the change log as it is, so that every table with a change log is signed after one round.
5. As an operator, I want a run that neither writes nor removes a row of the change log nor changes its columns to write no signature, so that `_rowvioli.signatures` grows with the changes, not with the runs.
6. As an auditor, I want a run that prunes under `log_keep` or widens a type in the change log to check the rows it is about to rewrite against their signatures first, and to sign the change log afterwards only when they fit, so that the program's own rewriting can never sign over a change somebody made.
7. As an auditor, I want a run that finds the columns of a change log (names, types, the comments that say its keys and retired columns) other than its last signature says to stop before it publishes, so that two columns swapped by renaming are not signed by the next run.
8. As an operator, I want that stop to say what differs and both ways out: put it back, or `rowvioli sign` to sign it as it is.
9. As an operator, I want renames, retired columns, new columns, columns that go and a changed key, done by a run, to need no reading of the old rows, so that a change of columns costs what it costs today.
10. As an operator, I want a run that cannot sign (no right on `_rowvioli.signatures`) to fail before it publishes, with the grant in its reason, so that there is no state "published but not signed".
11. As an operator, I want the worker's line, the run's answer and the notification to carry the short id of the signature, so that my logs hold a trace outside the target without my doing anything.
12. As an operator, I want the first signing of a long change log, and the check before a pruning, named as the cause when a run outlasts `max_seconds`, as pruning is.

### Verifying

13. As an auditor, I want `rowvioli verify` to check every table that has a signature or a change log and print one line per table.
14. As an auditor, I want it to need the target's address and `signing.pub` and nothing else: no worker key, no connector, no source, and a role that only reads.
15. As an auditor, I want it to refuse to run without `signing.pub` and say where the file comes from, so that a verification against a key taken from the target, which proves nothing, cannot happen.
16. As an auditor, I want a failure named with the run, its moment and what differs.
17. As an auditor, I want a table that somebody disabled, or whose change log somebody dropped, still listed and never `ok` by default, so that taking a table out of sight is itself visible.
18. As an auditor, I want each `ok` to say since when the rows are vouched for by runs alone, and to name a signing by hand, a pruning and a widening with their moments, so that `ok` never promises more than it holds.
19. As an operator, I want exit code 0 when every table is `ok`, `no change log` or `not signed yet`, and 1 otherwise or when the target could not be asked.
20. As an operator, I want `verify` to take a source and a table as `status` does.
21. As an operator, I want it to run beside loading workers without a false report, and the page to say the one way it can get in a run's way (a change of columns that cannot get its lock within ten seconds fails once and goes on with the next run, as during `pg_dump`).
22. As an operator, I want its duration predictable: one pass over each change log, about two seconds per million rows.
23. As an auditor, I want `rowvioli verify --known last-month.txt` to check that every head in a saved output of `verify` is still in a chain, so that newest runs removed with their signatures, and a target put back, show.

### Keys

24. As an operator, I want `rowvioli key signing` to print the public signing key of every private key in my key file, so that `rowvioli key signing > signing.pub` is the one way to the file, for a new target and an old one.
25. As an operator, I want key rotation to stay the four steps it is, with one line added to `signing.pub`, and signatures of the old key to stay verifiable while its line is kept.
26. As a security officer, I want `signing.pub` kept next to the definition, where `worker.pub` is, and never read from the target (the reason of decision 15 and `docs/connections.md` for the public key).
27. As a security officer, I want the page to name every place that holds `worker.key` (the workers, the place `key new` was run, every machine where `list` reads from the target) as a place that can sign, in the table of `docs/connections.md`.

### By hand

28. As an operator who changed a change log by hand in a way the pages allow, I want `rowvioli sign <source> <table>` to sign it as it is now, so that the table loads again and `verify` does not report my own doing for ever.
29. As an auditor, I want such a signing to be a signature like any other: in the chain, with who and when, and shown by `verify` in the line of the table from then on.
30. As an operator, I want mirror, change log and view renamed or moved by hand (a changed target name) to stay signed without a step.
31. As an operator who restored the target from `pg_dump`, I want every signature to hold (tried).
32. As an operator who built `_rowvioli` anew, I want the next run of each table to sign its change log as a first signature, and `verify` to say `vouched for since` that day, so that the loss of the old signatures is visible and not fatal.

## Implementation Decisions

### What is signed

- **The rows of the change log, as they are stored.** A row's digest is SHA-256 over the UTF-8 bytes of the row's text
  form with trailing empty fields removed:
  `sha256(convert_to(rtrim(left(l::text, -1), ',') || ')', 'UTF8'))` for a row `l` of `ONLY <change log>`
  (decision 55).
  - The text form is by position, so a rename of a column, a retired column (a rename in the change log) and a
    dropped `NOT NULL` change no digest.
  - A trailing empty field is a NULL in a last column; removing them makes a column that is appended later, NULL in
    every older row, change no digest. It is unambiguous: Postgres quotes a field that holds a comma or a
    parenthesis, and writes an empty string as `""`. The one thing it equates is "NULL in the last columns" with
    "those columns do not exist", which is meant.
  - Tried on a log taken through eleven real runs (15 columns of every type a mirror can hold): unchanged after a
    new column, a rename through `renamed`, a column gone from the source, a retirement, a change of key by the
    definition; and equal on PostgreSQL 14, 16, 17 and after `pg_dump | psql`, also for a log with a dropped column
    (the text form skips it, before and after the restore). The program itself never drops a column of a change log.
  - The text form depends on five settings of the session: `TimeZone`, `DateStyle`, `IntervalStyle`,
    `extra_float_digits`, `bytea_output`. Every statement that computes a digest runs under
    `timezone = 'UTC', datestyle = 'ISO, YMD', intervalstyle = 'postgres', extra_float_digits = 1,
    bytea_output = 'hex'`. Tried: hostile settings change the digests, the pins bring them back. `lc_monetary` does
    not matter (no mirror holds `money`), nor does `client_encoding` (`convert_to` works in the server).
  - In a run the pins are set with `SET LOCAL` immediately before each statement that computes a digest and put back
    to what they were immediately after it, so that a consumer's trigger or check function that runs later in the
    publishing transaction finds the run's own settings. One thing sees the pins: a row trigger a person put on the
    change log itself fires inside the signing `INSERT`. The page says so. `verify` has a session of its own. A
    helper function carrying the settings was tried and rejected: it cannot be inlined and cost 1.6 s more per
    million rows.
- **A set of rows** has the digest `sha256(coalesce(string_agg(d, ''::bytea ORDER BY d), ''::bytea))` over its row
  digests `d`: it does not depend on the order of the rows, and it is an ordinary hash of an ordered list. The
  empty set has the digest of the empty string (`string_agg` over no row is NULL, hence the `coalesce`).
  `string_agg` holds 1 GB, 33 million rows; a set that could be larger (the count is known before) is computed in
  two levels: grouped by the first byte of `d`, then the 256 digests in order. The signature says which form it
  used (`"form"`). This is inside the program; no user sees it.
  - Rejected: a sum or XOR of the row digests (no sort, but forgeable with many chosen rows: the generalised
    birthday attack); a keyed sum (the verifier would need the secret); rows ordered by key (collations differ
    between servers, as decision 2 says of a sorted merge).
- **The columns of the change log**: SHA-256 over the JSON list of `[position, name, type, comment]` of its columns
  in order, positions counted without dropped columns, types as `format_type` gives them under an empty
  `search_path`. The comments are in it because they are how a change log says its keys, its retired columns
  (decision 54) and, with as-of, from when it answers.

### A signature

One row of `_rowvioli.signatures`:

| Column | Content |
|---|---|
| `signature` | `bigint GENERATED ALWAYS AS IDENTITY`, primary key. `ALWAYS`, because with `BY DEFAULT` a role that may insert chooses the number (tried). Nothing relies on its order: the chain is followed by `prev` |
| `"table"` | the table's id in `_rowvioli.tables`, for finding the chain; not trusted |
| `signed` | `text`: the exact text that was signed, never parsed and written again; ASCII only (`ensure_ascii`), since a target may be LATIN1 |
| `signature_bytes` | `bytea`, 64 bytes |

and an index on `"table"`. `signed` is one line of JSON, keys sorted, no spaces:

```json
{"at":"2026-12-03T09:15:04.113845+00:00","before":null,"columns":"5d0c…","form":1,"key":"3f9a1c07e2b4d655",
 "prev":"9c1f0e6a77b2d410…","rows":212,"rows_digest":"a41b…","run":3118,"target":"raw_crm.contacts","v":1}
```

- `at` is the `now()` of the publishing transaction, the `_loaded_at` of the rows the run wrote.
- `rows`, `rows_digest`: the rows of the change log with this `_run` and this `_loaded_at` (the run's **group**). A
  run that wrote none has 0 and the digest of the empty set.
- `before` is null, or `{"rows": n, "digest": "…", "why": ["…"]}`: every row of the change log outside the run's
  own group, as it is after this run. `why` lists what applies of `first signature`, `new change log`, `pruned`,
  `widened`, `by hand`. A signature with `before` is where verification of the older rows begins: they are checked
  as one set against it.
- `columns`: the digest of the change log's columns after this run.
- `prev`: the SHA-256, hex, of the `signed` text of the table's signature before, or null for its first.
- `key`: the id of the signing key, the first 16 hex digits of the SHA-256 of the public signing key.
- `target`: schema and table as they were. `verify` prints it where it is not the table's name today.
- `by` (only with `by hand`): `<user>@<host>`, as a run names its worker.
- `v`: 1. Another digest or another field is another number, and `verify` names what it does not know.
- The **id** of a signature is the SHA-256 of `signed`, hex; its **short id** the first 16 digits. The **head** of a
  table is the id of its newest signature: the one no other names in `prev`.

Rows are grouped by `_run` and `_loaded_at` together, never by `_run` alone: run numbers start again when
`_rowvioli` is built anew (decision 40). A row belongs to a signature's group when a signature names its `_run` and
`_loaded_at`; `before` is defined by "outside the group", not by an earlier moment, so that a clock set back between
two runs (an open point of today) gives no false report.

### What a run does, in order

In the check before publishing:

1. Where the table has a signature and a change log: the digest of the change log's columns as the run finds them
   must equal the newest signature's `columns`. Otherwise the run fails: `the columns of the change log
   raw_erp.customers__log are not the ones its last signature names (run 3110, 2026-11-01 10:00:02+00), so they
   were changed outside a run: put them back, or sign the change log as it is with \`rowvioli sign erp
   public.customers\`; nothing was published`. The stops of `docs/loading.md` whose way out is a change of the
   change log by hand (`ALTER TABLE … __log RENAME COLUMN`, a `COMMENT` put back in other words) get
   `, then \`rowvioli sign …\`` in their reason. A comment put back as it was needs nothing.

In `publish`, after `carry_out`, the mirror, `write_log` and `prune` as today, with these additions:

2. **Before `carry_out` alters a type of the change log** (a widening for values of the source, or one that follows
   a person's widening of the mirror): the run checks the whole change log against its signatures, the check of
   `verify`. A mismatch fails the run with what `verify` would say and both ways out. Tried, which widenings change
   the text of old rows: `real` to `double precision`, `date` to `timestamp`, an integer to a `numeric` with a
   scale, a larger scale; and which do not: integers among themselves, a larger precision, `numeric(p,s)` to plain
   `numeric`. The rule is "every `ALTER TYPE` of the change log", because it is one rule.
3. **The rows the run writes** are signed without reading the change log again:
   `WITH ins AS (INSERT INTO <log> … RETURNING *) SELECT count(*), <set digest over ins> FROM ins`. Tried: the
   plan of the insert is unchanged; the cost is the sort of the digests. Where the run writes a second set of rows
   (`closed`, the columns a person dropped from the mirror), which is rare, the digest is computed afterwards by one
   pass over the run's group.
4. **A pruning that removes rows** keeps their digests: `DELETE … RETURNING` gives the row digest, `_run` and
   `_loaded_at` of every removed row into a temporary table. One pass over what remains, together with these, gives
   the change log as it was before the pruning, which is checked against the signatures, and in the same pass the
   digest of what remains, which becomes `before`. A mismatch fails the run, and the pruning with it. A pruning
   that removes nothing reads nothing and signs nothing.
5. **The signature.** The run signs when the table has a change log and at least one holds: the table has no
   signature yet (`before` with `first signature`: one pass, nothing to check against); the run created the change
   log (`new change log`; `before` is the empty set, and `prev` names the old head where the table had signatures:
   a change log dropped and begun again, a key or a change log given back, a changed target name); it wrote rows;
   it pruned rows (`pruned`); it altered a type (`widened`: a second pass after the `ALTER`); the columns' digest
   differs from the newest signature's through what this run did. Otherwise it writes none.
6. The run signs in its own process: it has the key file (`ROWVIOLI_KEY_FILE`, as `stage` reads it) and uses the
   private key whose `key_id` is the source's.
7. With as-of in the same release, the order after `write_log` and `prune` is: the comment on `_loaded_at`, then
   the signature (whose `columns` then holds the comment), then the function `__at`; then `record_columns`, the
   check of the target name, the run's row, the notification and the COMMIT, as today.
8. The short id goes into the notification (`"signature": "9c1f0e6a77b2d410"`, absent when the run did not sign),
   into the run's answer and to the end of the worker's line for `ok`
   (`✔ raw_crm.contacts ok 0.4s +1 ~2 -0  signed 9c1f0e6a77b2d410`). `_rowvioli.runs` gets no column: it is
   bookkeeping that may be cleaned up. A worker that did not hear its run finish reads the run's row (decision 58)
   and so prints the line without the id; the signature is there all the same.
9. The passes are named as pruning is (`long`): `ended after max_seconds = … while signing the change log
   raw_erp.orders__log for the first time; raise max_seconds once, until a run has signed it`, and
   `while checking … before pruning`, `before widening`.
10. A failure of any of this fails the run like any statement of the publish, and nothing is published. No right:
    `the change log raw_erp.orders__log is to be signed, which needs INSERT on _rowvioli.signatures, and the
    worker's role lacks it: GRANT SELECT, INSERT ON _rowvioli.signatures TO <the worker's role>; nothing was
    published`.

A table without a key or with `log = false` is not signed.

### The key

- The **signing key** is an Ed25519 key whose seed is derived from a worker's private key with libsodium's keyed
  BLAKE2b and a personalisation: `nacl.hash.blake2b(b"", digest_size=32, key=bytes(private_key),
  person=b"rowvioli signing")`, then `nacl.signing.SigningKey(seed)` (PyNaCl, already a dependency; tried). A keyed
  hash with a personalisation is the construction libsodium offers for deriving one key from another, so nothing is
  assembled by hand (decision 15). One secret file stays one secret file. The worker key itself (X25519) cannot
  sign.
- **`signing.pub`** holds public signing keys, base64, one per line. `rowvioli key signing` prints one line for every
  private key of the key file (`worker.key` here, or the file `ROWVIOLI_KEY_FILE` names). `key new` stays as it is
  and names the command in its answer.
- `verify` reads `signing.pub` in the working directory, or the file `ROWVIOLI_SIGNING_FILE` names, the same rule
  as `worker.key`. Without it: `verify needs the public signing keys: signing.pub here, or the file
  ROWVIOLI_SIGNING_FILE names; \`rowvioli key signing\`, run where worker.key is, prints them`. It never takes a key
  from the target and never derives one from a `worker.key` it finds: one way.
- **Rotation** gets one step: the new pair's line is added to `signing.pub`; the old line stays as long as its
  signatures are to be verified. A chain goes on across keys.
- A **lost** private key loses nothing here: its public signing key still verifies. A **stolen** one, with write
  access to the target, can forge every signature, older ones too.

### `rowvioli verify [source [table]] [--known <file>]`

Needs `ROWVIOLI_TARGET_URL` and `signing.pub`. Rights: `USAGE` on `_rowvioli`, `SELECT` on `_rowvioli.meta` (every
command reads the schema version), `_rowvioli.signatures` and `_rowvioli.tables`, and `SELECT` on the change logs in
scope. The page gives the grants for an auditor's role.

**Scope**: every table that has a signature, whatever `_rowvioli.tables` says of it today (disabled, without key,
`log = false`), and every enabled table. A source and a table narrow it as for `status`.

Per table, in one `REPEATABLE READ, READ ONLY` transaction (change log and signatures of one moment; a run that
publishes meanwhile changes nothing it sees):

1. The chain: from the head back through `prev`. Each signature against the key its `key` names (`signed with a
   key that signing.pub does not hold: <id>` otherwise); every signature of the table must be on the chain, the
   chain must end in a `prev` of null, and `v` must be known.
2. B, the newest signature with `before`. One pass over the change log gives, under the pins, the digest and count
   of each group that a signature from B on names, and of all other rows together. The others must equal
   `B.before`; every group must equal its signature; every signature from B on with `rows > 0` must have its group.
3. The columns of the change log against the head's `columns`.
4. With `--known <file>`: each line of the file names a head. A signature with that id must exist, and the head of
   its chain today must reach it through `prev`. The file is a saved output of `verify`; heads are looked up by
   what was signed, never by a name in `_rowvioli.tables`.

One line per table: `target`, `state`, `rows` (of the change log), `signatures`, `head` (short id), `vouched for`:
`since <moment> (<why>)` of the newest signature whose `why` holds `first signature`, `new change log` or
`by hand` (rows from then on are what runs wrote; a pruning or a widening does not move it, because the run checked
before it rewrote), followed by the newest `pruned`, `widened` with their moments, and `signed as <target>` where
the head's `target` is not the table's name. `state` is `ok`, `no change log` (and no signature), `not signed yet`
(a change log and no signature: no run has succeeded since the upgrade), or the first thing that failed:

- `signature 4100: the signature does not fit its text` / `… names no signature before it that exists` /
  `… is of a version this program does not know (v 2)` / `2 signatures of this table are not in its chain`
- `run 3118 (<moment>): the change log has 211 rows of this run, its signature says 212`
- `run 3118 (<moment>): the rows of this run are not the rows that were signed`
- `the rows written before <moment of B> are not the rows that were signed (1,204,330 rows, signed 1,204,331)`,
  with `; 40 of them are of run 3120 (<moment>), which no signature names` where a group stands out
- `the columns of the change log are not the ones its last signature names`
- `its change log is gone; it was signed until <moment>` (signatures and no change log, whatever the definition
  says: after `log = false` or a key taken away a person signs that too, below)
- `it is disabled; …` is no state of its own: a disabled table is verified like any other and its line ends in
  `, not in the definition`
- `the head 9c1f0e6a77b2d410 of <file> is not in a chain` / `… is not reached from the head of its chain`

Each failure is followed once, under the table, by the way out: `if a person did this, \`rowvioli sign <source>
<table>\` signs the change log as it is; otherwise the change log was changed outside a run`. Exit code 0 when every
state is `ok`, `no change log` or `not signed yet`; 1 otherwise, and when the target could not be asked.

Beside workers: `verify` only reads, so no run waits for it, with one exception the page names. Its pass holds a
reading lock on the change log; a run that has to change columns takes its lock without waiting, tries for ten
seconds, fails with the reason it has for that, and the next run goes on (`docs/operation.md` says the same of
`pg_dump`).

Tried: one million rows of a seven-column change log in 1,000 runs verified in 2.1 s, one run of a million rows in
2.0 s; 100,000 rows of 300 columns in 4.0 s (the text form of 300 fields is what costs). The pass sorts the digests
and spills to disk under the default `work_mem`.

### `rowvioli sign <source> <table>`

For what a run did not do. Needs the key file and the worker's role, no connector. It takes the table lock a run
takes, without waiting (`raw_erp.customers is loading; try again when its run has ended`); while it holds it,
`status` shows the table as `loading`, for the second or the minutes of one pass. It computes `before` over every
row of the change log with `why: ["by hand"]`, `rows` 0, `run` null, `at` its `now()`, `by` user and host, the
columns as they are, signs with the key the source names (for a source that left the definition, whose key id
`apply` emptied, with the first key of the file), inserts, and prints
`signed raw_erp.customers as it is: 1,204,331 rows, 9c1f0e6a77b2d410`. For a table whose change log is gone it
signs that (`before` the empty set), and `verify` then says `no change log; signed until <moment>, ended by hand
<moment>` and counts it as fine. It does not verify first and does not ask: the person who runs it says that the
change log is right. It is the only way a stop of rule 1 ends other than putting things back, and it stays in the
chain for ever.

### Schema version

One step by the mechanism of decision 54: `_rowvioli.signatures` with its index. `init` prints
`GRANT SELECT, INSERT ON _rowvioli.signatures TO worker;`, as `columns__log` has it: a worker never updates or
deletes a signature. An identity column needs no grant on a sequence (tried). Shipped with as-of, the two share the
step (5 to 6); shipped after it, this is 6 to 7. Every worker is updated with the release, and an older one refuses
the target, which matters here: a worker of 0.6.0 would write rows no signature names.

### Every case a page already names

| Case | What happens |
|---|---|
| New column, rename, retired column, column gone from the source, changed key, done by a run | Old rows untouched; the run's signature has the new `columns` |
| Type widened in the change log, by the source or following a person | Checked before, `before` with `widened` after |
| Pruning under `log_keep` that removes rows, also by a run that writes none | Checked and `before` with `pruned`, in one pass |
| Pruning that removes nothing; a run that finds nothing | No signature |
| First run of a new table | `new change log`, `prev` null |
| A failed run, a run killed in the publish | Nothing: the signature is in the publishing transaction |
| A table disabled and enabled again | Its chain goes on; `verify` lists it meanwhile |
| A source removed from the definition | Its tables are verified as before; `sign` uses the first key of the file |
| Changed target name (decisions 46 and 53): a new mirror and change log under the new name | `new change log`, `prev` the old head; the old change log is no longer the table's, and nothing verifies it |
| Mirror, change log and view renamed or moved by hand to follow a changed name | Nothing: digests do not hold the name; `signed as <old name>` until the next signature |
| `log = false` set or the key taken away, the change log dropped | `verify`: `its change log is gone …` until `rowvioli sign` |
| The change log dropped and the table keeps key and log; or key and log given back | The next run begins a new one: `new change log`, shown for ever under "vouched for" |
| A column dropped from the change log by hand; a column of it renamed by hand (a way out of two stops) | The next run stops (rule 1); `rowvioli sign` |
| A comment on `_op` or on a retired column dropped and put back as it was | Nothing |
| A column dropped from, or added to, the mirror by hand; a row of the mirror deleted | Nothing here: the mirror is not signed. A dropped column's `U` rows are a run's rows |
| A type widened by hand in the mirror | The run that follows it in the change log checks first |
| A row of the change log changed, added or removed by hand | `verify` reports it; a run that prunes or widens stops |
| `pruned_at` set to null by somebody to force a pruning | The pruning checks first: nothing is gained |
| Restore from `pg_dump` | Everything holds (tried) |
| The target put back to an older moment | Holds, and is older: `--known` reports the heads that are gone |
| `_rowvioli` built anew | `not signed yet`, then `first signature`; `--known` reports the old heads |
| Rows of `_rowvioli.runs` deleted | Nothing |
| A table of one's own that inherits from the change log | Not read (`ONLY`) |
| A change log owned by another role | Nothing more is needed than today |
| A clock set back between two runs | No false report (groups, not moments); the open point about the history's order stands |
| Two workers, `run` and `work` | The same: one run per table (the table lock), so `prev` needs no other guard |
| A worker of an older version | Refuses the target (schema version) |
| A failover of the target | A signature is in the publishing transaction: there or not with it |
| Logical replication of change logs to another database | Verifies there if `_rowvioli.signatures` and `_rowvioli.tables` come along; not tried |
| TOAST, long rows | The digest reads every value of a row: cost grows with the row's width (4 s for 100,000 rows of 300 columns) |

### What it costs

Measured on one laptop, PostgreSQL 16, default `work_mem`:

- A run signs the rows it writes: about 2.5 s more per million rows written into the change log (0.5 s of it the
  row digests, the rest their sort). A follow-up run that changes 1 % of a million rows: about 25 ms, under 1 % of
  the run. A first load of a million narrow rows: 6.4 to 8.3 s today (`docs/measurements.md`), 30 to 40 % more.
  100,000 rows of 300 columns: 1.4 s for the insert alone, 5.8 s with the digest, on a run of about 11 s.
- A first signature, and a pruning that removes rows: one pass, about 2 s per million rows of the change log. A
  widening: two.
- Not measured: more than a million rows in one statement (a run of 5 million was not tried), and a real network
  between worker and target (the digest is computed in the target, so none is expected). `bench/` gets a case when
  the owner asks for it.

### Decisions and pages

- A new decision, "A run signs what it writes into a change log, and only that": the sentence, the two rules, why,
  the price (30 to 40 % on a first load; a change by hand of a change log now ends in a command; one pass on a day
  a pruning removes rows; a third command family), and the rejected: signing only on request (a setting, and an
  unsigned table looks like a signed one to a reader); a signature per run also where nothing changed (grows with
  the runs, proves nothing more); one chain over all tables (every publish of the target would wait for one lock);
  the public key in the target; rights in place of signatures (Postgres never restricts the owner of a table, and
  the worker must own what it alters); a digest stored in each row (changes the change log's columns for every
  reader); signing over what a run finds (the first draft: a pruning would have signed yesterday's tampering);
  comparing the mirror with its change log in `verify` (a consumer's trigger on the mirror, which `docs/target.md`
  allows, and a row deleted by hand would report for ever; the replay query of `docs/target.md` is there for who
  wants it).
- The glossary gets **Signature**, **Signing key**, **Head**, **Group** (the rows of one run in a change log);
  under "Terms deliberately avoided": `Seal (of a change log)` with "signature: connections are sealed", and the
  entry `Hash` says that rows are compared column by column and that a signature's digest is no comparison.
- `docs/target.md`: `_rowvioli.signatures`, what a signature holds, the query that finds one by its short id, the
  pins and the trigger on a change log. `docs/operation.md`: `verify`, `sign`, the grants, the upgrade, a `cron`
  line that keeps last month's output for `--known`, the worker's line. `docs/connections.md`: `signing.pub`, the
  rotation step, the rows in "What this protects against" (write access without the key: yes; a holder of
  `worker.key`: no; the newest runs removed: only with `--known`). `docs/loading.md`: the stops that now end in
  `rowvioli sign`, and the new stop of rule 1 in the table of stops. `docs/commands.md`, `docs/open-points.md`,
  `README.md` (one sentence under "Operation and security"), `CHANGELOG.md`.

### Who implements

| Work | Model |
|---|---|
| Ticket 1, an experiment and no change: the digest statements as the program would issue them on every case of `.scratch/schema-changes/cases.md` (each must leave old digests alone or be a `before`); 5 and 35 million rows in one run and the two-level form; the pruning pass with the removed rows' digests | Opus |
| The schema step with its fixture, `key signing`, `signing.pub` | Sonnet |
| Signing in `check`, `publish`, `write_log`, `prune`, `carry_out`; the pins put back; the lines | Opus |
| `verify` | Opus for the pass and the order of the checks, Sonnet for the output |
| `rowvioli sign` | Sonnet |
| Pages, glossary | Sonnet; the decision's text Opus |
| Review at the end, and a shakedown narrowed to tampering | Opus |

## Testing Decisions

The existing seam: the program as a process against PostgreSQL in Docker through the `rv` fixture; a test looks at
stdout, exit codes and the target, and imports nothing. A test tampers with plain SQL, as the worker's role and as a
superuser, which is what a signature is against.

1. Three runs, then `verify`: `ok`, the counts, exit 0. (`tests/test_run.py`, `tests/test_history.py`)
2. Each tampering makes `verify` exit 1 and name it: an old row updated, deleted, a row inserted under an old run
   and under a new one, a signature's text changed, one removed from the middle, two swapped, one signed with
   another key, one inserted with a chosen number (refused by `ALWAYS`), a table set to disabled, a change log
   dropped with `log` set to false in `_rowvioli.tables`.
3. Rule 1: an old row changed, then a pruning is due (also forced by `pruned_at = NULL`): the run fails, names the
   cause and both ways out, nothing is pruned or published. The same before a widening. A column of the change log
   renamed by hand, a comment changed: the next run stops in the check; put back, it runs.
4. The newest run removed with its signature: `ok` without `--known`, reported with the output saved before.
5. Every case of the table above that says "nothing" or names a `before`: after it `verify` says `ok` with the
   right "vouched for". (`tests/test_columns_go_and_come.py`, `tests/test_renames.py`, `tests/test_keys.py`,
   `tests/test_numeric.py`, `tests/test_types.py`, the `log_keep` tests of `tests/test_history.py`)
6. A session default of the worker's role with hostile settings changes no digest: signed under them, verified
   without, and the other way round. A consumer's trigger on the mirror sees the run's settings after the signing
   statement.
7. `pg_dump` and restore, then `verify`: `ok`. (`tests/test_dump.py`)
8. The upgrade: `not signed yet` for every table, then after one run each `ok` with `since` that run and
   `first signature`; a worker of 0.6.0 is refused; the released 0.6.0 is the fixture. (`tests/test_upgrade.py`)
9. A worker without the right on `_rowvioli.signatures`: the run fails with the grant, nothing published.
10. `key signing` prints one line per private key; `verify` without `signing.pub` refuses; after a rotation both
    keys verify, and without the old line the old signatures are named. (`tests/test_key.py`)
11. `rowvioli sign`: after a column dropped from the change log by hand the run stops and `verify` reports; after
    `sign` the run loads and `verify` says `ok` with `signed by hand`; while a run holds the table it refuses; on a
    table whose change log is gone it ends the chain.
12. The lines: the worker's line, the answer and the notification carry the short id for a run that signed and
    nothing for one that did not. (the test of `rowvioli_published`, `tests/test_run.py`)
13. `verify` beside a worker that loads the same tables in a loop: never a false report.
14. A clock set back (rows with fixed dates written by the test, a later run with an earlier `_loaded_at`): `ok`.

Not tested: 35 million rows in one run (ticket 1 tries it once, then `bench/`), logical replication, Windows.

## Out of Scope

- The mirror. It is the program's working copy and may be changed by a consumer's trigger; what is evidence is the
  change log. With as-of, a read at a moment comes from the change log.
- Signing mirrors without a change log, `_rowvioli.runs`, `_rowvioli.columns__log` (the last is the natural next
  step and costs one more chain; "tamper evidence for the columns table's log" was out of scope in
  `.scratch/schema-changes/spec.md`).
- A digest kept outside by the program itself (mail, object storage, a transparency log). The lines a worker prints
  and a saved output of `verify` are what other tools attach to.
- Preventing a change: Postgres cannot keep the owner of a table from it.
- Who changed a value in the source.
- Forgetting a person (GDPR): removing or blanking rows of a change log on request would be a `before` with a `why`
  of its own, checked and signed like a pruning. A feature of its own, legally unexamined.
- A setting to switch signing off.

## Further Notes

- **Decided here by assumption**, each one sentence to overturn:
  - Always on, no setting.
  - A run that finds a change log changed stops loading that table until a person acts (rule 1). The other choice
    is to load on and leave the finding to `verify`; then a pruning cannot be allowed to sign, and `log_keep` and
    signatures would exclude each other.
  - A signing by hand does not verify first.
  - `not signed yet` exits 0.
  - A change log begun anew by a run is `ok` and named under "vouched for", not a failure.
  - `key new` writes no third file.
  - The mirror is not compared.
- **Simplicity, weighed.** What a user meets: one command to run (`verify`), one to answer a stop (`sign`), one file.
  `form`, `v`, `why`, groups and the two passes are inside. The lesson of the dropped `group` (a word that promises
  more than the mechanism holds, `.scratch/after-0.5.2/spec.md`) is why `ok` is printed with "vouched for since"
  and why a pruning checks before it signs. If building it needs a setting, that is the sign to stop and ask.
- **Order of work**: ticket 1 first; it can still overturn the row digest. Then the schema step and key, signing
  with rule 1, `verify`, `sign`, pages.
- **What to tell users plainly**: a signature is worth what the place is worth where the heads are kept. A team that
  never keeps an output of `verify` or its workers' logs outside the target still gets: no forged row without the
  worker key, and every change of an old row found.
