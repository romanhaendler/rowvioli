-- the publishing transaction on the bag diff of 12_keyless_diff.sql (same session)
\set ON_ERROR_STOP on
SELECT pg_current_wal_insert_lsn() AS lsn0 \gset
\timing on
BEGIN;
\if :{?tidscan}
SET LOCAL enable_hashjoin = off;
SET LOCAL enable_mergejoin = off;
\endif
\if :isarray
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
DELETE FROM ONLY m USING (SELECT :cols, unnest(_ctids[1:(-_n)::int]) AS _ctid FROM _diff WHERE _n < 0) d
 WHERE m.ctid = d._ctid AND ROW(m.*) IS NOT DISTINCT FROM ROW(:dcols);
\else
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
DELETE FROM ONLY m USING (SELECT :cols, _ctid1 AS _ctid FROM _diff WHERE _n = -1
                          UNION ALL
                          SELECT :cols, unnest(_ctids[1:(-_n)::int]) FROM _more) d
 WHERE m.ctid = d._ctid AND ROW(m.*) IS NOT DISTINCT FROM ROW(:dcols);
\endif
INSERT INTO m (:cols) SELECT :cols FROM _diff, generate_series(1, _n) WHERE _n > 0;
COMMIT;
\timing off
SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(), :'lsn0') AS wal_bytes, pg_relation_size('m') AS m_bytes;
