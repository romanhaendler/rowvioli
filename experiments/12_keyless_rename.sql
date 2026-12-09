-- Experiment 12, M7: a view follows a renamed table, and DROP of the renamed table is refused while the view exists.
\set ON_ERROR_STOP on
CREATE TABLE r (a int);
INSERT INTO r VALUES (1);
CREATE VIEW rv AS SELECT * FROM r;
ALTER TABLE r RENAME TO r_old;
CREATE TABLE r (a int);
INSERT INTO r VALUES (2);
SELECT a AS view_reads FROM rv;
DO $$
BEGIN
  IF (SELECT a FROM rv) = 1 THEN RAISE NOTICE 'ok: the view still reads the renamed table';
  ELSE RAISE NOTICE 'FAIL: the view reads the new table'; END IF;
  BEGIN
    DROP TABLE r_old;
    RAISE NOTICE 'FAIL: DROP TABLE of the renamed table was allowed';
  EXCEPTION WHEN dependent_objects_still_exist THEN
    RAISE NOTICE 'ok: DROP TABLE of the renamed table is refused';
  END;
END $$;
