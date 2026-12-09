-- the mirror m of experiment 12: the 16 columns of experiment 03's t, no key, no index; needs :n and :dup
\set ON_ERROR_STOP on
CREATE TABLE m (id bigint, linenr int, part bigint, supp bigint, qty numeric(12,2), price numeric(12,2),
  disc numeric(4,2), tax numeric(4,2), flag text, status text, ship date, commitd date, receipt date, instr text, mode text, comment text);
INSERT INTO m SELECT g, g%7, g*3, g*5, (g%50)::numeric, (g%100000)/100.0, 0.05, 0.08, 'N','O',
  date '2020-01-01'+(g%2000)::int, date '2020-01-01'+(g%1900)::int,
  CASE WHEN g%17=0 THEN NULL ELSE date '2020-01-01'+(g%2100)::int END,
  CASE WHEN g%13=0 THEN NULL ELSE 'DELIVER IN PERSON' END,
  'TRUCK', md5(g::text) FROM generate_series(1,:n) g;
-- identical copies of the rows with id % 100 < dup
INSERT INTO m SELECT * FROM m WHERE id % 100 < :dup;
VACUUM ANALYZE m;
