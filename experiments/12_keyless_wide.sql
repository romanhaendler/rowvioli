-- Experiment 12, the wide case: the 900-column table of experiment 02 without a key, a TEMP staging copy with 1 % changed, the timed bag diff.
-- Optional psql variable: rows (default 100000).
\set ON_ERROR_STOP on
\if :{?rows}
\else
\set rows 100000
\endif
SELECT format('CREATE TABLE m (id bigint, %s)', string_agg(format('c%s %s', i, CASE i%3 WHEN 0 THEN 'int' WHEN 1 THEN 'numeric(12,2)' ELSE 'text' END), ', ')) FROM generate_series(1,899) i \gexec
SELECT format('INSERT INTO m SELECT g, %s FROM generate_series(1,%s) g', string_agg(CASE i%3 WHEN 0 THEN format('g+%s', i) WHEN 1 THEN format('(g%%1000+%s)/100.0', i) ELSE format('substr(md5((g+%s)::text),1,8)', i) END, ', '), :rows) FROM generate_series(1,899) i \gexec
VACUUM ANALYZE m;
CREATE TEMP TABLE _stage AS SELECT * FROM m;
UPDATE _stage SET c899 = 'different' WHERE id%100=0;
ANALYZE _stage;
SELECT pg_size_pretty(pg_relation_size('m')) AS size_mirror, count(*) AS rows FROM m;
SELECT string_agg(c, ', ') AS cols FROM (SELECT 'id' AS c UNION ALL SELECT 'c' || i FROM generate_series(1,899) i) x \gset
\set stg _stage
\set shape min
\ir 12_keyless_diff.sql
