-- One case of experiment 12: a table without a key, replaced as a whole against changed by the difference of two bags.
-- psql variables, all required: n, pct (0..100), dup (0 or 10), replace (0/1), verify (0/1), shape (array or min).
-- Run it in a database of its own; 12_keyless.sh does.
\set ON_ERROR_STOP on
SELECT (:dup > 0) AS dupy, (:replace = 1) AS doreplace, (:verify = 1) AS doverify, (:pct > 0) AS changed \gset
\echo == mirror m
\ir 12_keyless_mirror.sql
\echo == staging _stage (TEMP)
CREATE TEMP TABLE _stage (LIKE m);
INSERT INTO _stage SELECT id, linenr, part, supp, qty, price, disc, tax, flag, status, ship, commitd, receipt, instr, mode,
  CASE WHEN id%100 < :pct THEN 'changed' ELSE comment END FROM m WHERE :pct = 0 OR id%1000 <> 1;
\if :changed
INSERT INTO _stage SELECT g, 1, 1, 1, 1, 1, 0, 0, 'N','O', current_date, current_date, current_date, 'x','y','new'
  FROM generate_series(:n+1, :n+:n/1000) g;
\endif
ANALYZE _stage;
SELECT pg_relation_size('m') AS m_bytes, (SELECT count(*) FROM m) AS m_rows, (SELECT count(*) FROM _stage) AS stage_rows;
\set stg _stage
\set label diff_before
\ir 12_keyless_load.sql
\ir 12_keyless_diff.sql
\set label diff_after
\ir 12_keyless_load.sql
\if :dupy
\echo == keyed diff, for reference: skipped (duplicates: no key)
\else
\echo == keyed diff, for reference
SET max_parallel_workers_per_gather = 0;
\set label keyed_before
\ir 12_keyless_load.sql
\timing on
CREATE TEMP TABLE _kd AS
  SELECT 'D' AS _op, m.* FROM m WHERE NOT EXISTS (SELECT 1 FROM _stage s WHERE s.id=m.id)
  UNION ALL
  SELECT CASE WHEN m.id IS NULL THEN 'I' ELSE 'U' END, s.* FROM _stage s LEFT JOIN m ON m.id=s.id WHERE m.id IS NULL OR ROW(s.*) IS DISTINCT FROM ROW(m.*);
\timing off
\set label keyed_after
\ir 12_keyless_load.sql
DROP TABLE _kd;
\endif
CHECKPOINT;
\echo == bag publish
\set label publish_before
\ir 12_keyless_load.sql
\ir 12_keyless_publish.sql
\set label publish_after
\ir 12_keyless_load.sql
CHECKPOINT;
\set label publish_ckpt
\ir 12_keyless_load.sql
\if :doverify
\echo == verify: both counts must be 0
SELECT (SELECT count(*) FROM (SELECT * FROM m EXCEPT ALL SELECT * FROM _stage) a) AS only_in_m,
       (SELECT count(*) FROM (SELECT * FROM _stage EXCEPT ALL SELECT * FROM m) b) AS only_in_stage \gset
\echo only_in_m=:only_in_m only_in_stage=:only_in_stage
SELECT (:only_in_m + :only_in_stage > 0) AS bad \gset
\if :bad
\echo FAIL: the mirror differs from the staging after the bag publish
DO $$ BEGIN RAISE EXCEPTION 'FAIL: verify'; END $$;
\else
\echo verify ok
\endif
\endif
\if :doreplace
CHECKPOINT;
\echo == replace as today
\set label replace_before
\ir 12_keyless_load.sql
SELECT pg_current_wal_insert_lsn() AS lsn0 \gset
\timing on
BEGIN;
DELETE FROM ONLY m;
INSERT INTO m SELECT * FROM _stage;
COMMIT;
\timing off
SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), :'lsn0') AS wal_bytes, pg_relation_size('m') AS m_bytes;
\set label replace_after
\ir 12_keyless_load.sql
CHECKPOINT;
\set label replace_ckpt
\ir 12_keyless_load.sql
\echo == vacuum after replace
\set label vacuum_before
\ir 12_keyless_load.sql
SELECT pg_current_wal_insert_lsn() AS lsn0 \gset
\timing on
VACUUM m;
\timing off
SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), :'lsn0') AS wal_bytes, pg_relation_size('m') AS m_bytes;
\set label vacuum_after
\ir 12_keyless_load.sql
\endif
\echo RESULT n=:n pct=:pct dup=:dup shape=:shape replace=:replace verify=:verify
SELECT pg_relation_size('m') AS m_bytes, (SELECT count(*) FROM m) AS m_rows;
