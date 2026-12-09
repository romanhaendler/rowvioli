-- the bag diff of m against :stg into TEMP _diff; needs :stg and :shape (array or min); :cols is set here unless the caller has set it
\set ON_ERROR_STOP on
\if :{?cols}
\else
\set cols 'id, linenr, part, supp, qty, price, disc, tax, flag, status, ship, commitd, receipt, instr, mode, comment'
\endif
SELECT string_agg('d.' || c, ', ') AS dcols, string_agg(format('m.%1$s IS NOT DISTINCT FROM d.%1$s', c), ' AND ') AS joinon
  FROM unnest(string_to_array(:'cols', ', ')) c \gset
SELECT (:'shape' = 'array') AS isarray \gset
\echo == bag diff (max_parallel_workers_per_gather = 0: a TEMP table cannot be read in parallel anyway)
SET max_parallel_workers_per_gather = 0;
\timing on
\if :isarray
CREATE TEMP TABLE _diff AS
SELECT :cols, sum(side) AS _n, array_agg(_ctid) FILTER (WHERE side < 0) AS _ctids
  FROM (SELECT :cols, 1 AS side, NULL::tid AS _ctid FROM :stg
        UNION ALL
        SELECT :cols, -1, ctid FROM ONLY m) b
 GROUP BY :cols
HAVING sum(side) <> 0;
\else
CREATE TEMP TABLE _diff AS
SELECT :cols, sum(side) AS _n, min(_ctid) FILTER (WHERE side < 0) AS _ctid1
  FROM (SELECT :cols, 1 AS side, NULL::tid AS _ctid FROM :stg
        UNION ALL
        SELECT :cols, -1, ctid FROM ONLY m) b
 GROUP BY :cols
HAVING sum(side) <> 0;
\echo == bag diff, second pass: the ctids of the groups with more than one copy to take away
CREATE TEMP TABLE _more AS
SELECT :dcols, d._n, array_agg(m.ctid) AS _ctids
  FROM (SELECT * FROM _diff WHERE _n < -1) d JOIN ONLY m ON :joinon
 GROUP BY :dcols, d._n;
\endif
\timing off
SELECT count(*) AS groups, sum(_n) FILTER (WHERE _n > 0) AS to_insert, -sum(_n) FILTER (WHERE _n < 0) AS to_delete FROM _diff;
