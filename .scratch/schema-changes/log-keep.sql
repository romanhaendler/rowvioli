-- The cases J of cases.md: log_keep over a change log with changes of key. Run with
--   docker run --rm -d --name log-keep -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16-alpine
--   docker exec -i log-keep psql -U postgres -q < log-keep.sql
-- The history view is built as write_log builds it (a branch per stretch, cut at the moments of the comment on _op).
-- "Now" is 2026-12-01, log_keep 365 days, so the cut-off is 2025-12-01: a moment within log_keep is one from then on.
\pset tuples_only on
\pset format unaligned
SET client_min_messages = warning;
SET TimeZone = 'UTC';

CREATE FUNCTION make_view(s text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE keys jsonb := col_description(format('%I.log', s)::regclass, 2)::jsonb; n int := jsonb_array_length(keys);
        branches text[] := '{}'; cut text[]; k text;
BEGIN
  FOR i IN 0 .. n - 1 LOOP
    cut := '{}';
    IF i > 0 THEN cut := cut || format('(_loaded_at > %L OR _loaded_at = %L AND _op = ''I'')',
                                       keys->i->>'from', keys->i->>'from'); END IF;
    IF i < n - 1 THEN cut := cut || format('(_loaded_at < %L OR _loaded_at = %L AND _op = ''D'')',
                                           keys->(i+1)->>'from', keys->(i+1)->>'from'); END IF;
    SELECT string_agg(quote_ident(c), ', ') INTO k FROM jsonb_array_elements_text(keys->i->'key') c;
    branches := branches || format(
      'SELECT _valid_from, _valid_to, id, code, city, city__9 FROM (
         SELECT _op, _loaded_at AS _valid_from, lead(_loaded_at) OVER (PARTITION BY %s ORDER BY _loaded_at) AS _valid_to,
                id, code, city, city__9 FROM ONLY %I.log %s) h WHERE _op <> ''D''',
      k, s, CASE WHEN cardinality(cut) > 0 THEN 'WHERE ' || array_to_string(cut, ' AND ') ELSE '' END);
  END LOOP;
  EXECUTE format('CREATE OR REPLACE VIEW %I.history AS %s', s, array_to_string(branches, ' UNION ALL '));
END $$;

-- the rule within each stretch: a row goes when the version it began ended before the cut-off, a D when it is older;
-- "ended" is the _valid_to of its stretch's branch, computed before the D rows are left out
CREATE FUNCTION prune(s text, cutoff timestamptz) RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE keys jsonb := col_description(format('%I.log', s)::regclass, 2)::jsonb; n int := jsonb_array_length(keys);
        cut text[]; k text; gone bigint := 0; done bigint;
BEGIN
  FOR i IN 0 .. n - 1 LOOP
    cut := '{}';
    IF i > 0 THEN cut := cut || format('(_loaded_at > %L OR _loaded_at = %L AND _op = ''I'')',
                                       keys->i->>'from', keys->i->>'from'); END IF;
    IF i < n - 1 THEN cut := cut || format('(_loaded_at < %L OR _loaded_at = %L AND _op = ''D'')',
                                           keys->(i+1)->>'from', keys->(i+1)->>'from'); END IF;
    SELECT string_agg(quote_ident(c), ', ') INTO k FROM jsonb_array_elements_text(keys->i->'key') c;
    EXECUTE format('DELETE FROM ONLY %I.log WHERE ctid IN (SELECT ctid FROM (
                      SELECT ctid, _op, _loaded_at, lead(_loaded_at) OVER (PARTITION BY %s ORDER BY _loaded_at) AS ended
                        FROM ONLY %I.log %s) h WHERE ended < $1 OR _op = ''D'' AND _loaded_at < $1)',
                   s, k, s, CASE WHEN cardinality(cut) > 0 THEN 'WHERE ' || array_to_string(cut, ' AND ') ELSE '' END)
      USING cutoff;
    GET DIAGNOSTICS done = ROW_COUNT; gone := gone + done;
  END LOOP;
  RETURN gone;
END $$;

-- the table at every moment from the cut-off on at which the log changes, and at the cut-off and now
CREATE FUNCTION answer(s text) RETURNS TABLE (moment timestamptz, id int, code text, city text, city__9 text)
LANGUAGE plpgsql AS $$ BEGIN RETURN QUERY EXECUTE format(
  'SELECT m, h.id, h.code, h.city, h.city__9 FROM (SELECT DISTINCT _loaded_at FROM %I.log WHERE _loaded_at >= $1
     UNION SELECT $1 UNION SELECT $2) ms(m)
   JOIN %I.history h ON h._valid_from <= m AND (h._valid_to > m OR h._valid_to IS NULL)', s, s)
  USING '2025-12-01'::timestamptz, '2026-12-01'::timestamptz; END $$;

-- the newest row of every key of the last stretch, D rows left out: what the mirror holds
CREATE FUNCTION newest(s text) RETURNS TABLE (id int, code text, city text) LANGUAGE plpgsql AS $$
DECLARE keys jsonb := col_description(format('%I.log', s)::regclass, 2)::jsonb; k text;
BEGIN
  SELECT string_agg(quote_ident(c), ', ') INTO k FROM jsonb_array_elements_text(keys->-1->'key') c;
  RETURN QUERY EXECUTE format('SELECT id, code, city FROM (SELECT DISTINCT ON (%s) _op, id, code, city FROM ONLY %I.log
                                 ORDER BY %s, _loaded_at DESC, _op = ''D'') l WHERE _op <> ''D''', k, s, k);
END $$;

CREATE FUNCTION check_case(s text) RETURNS text LANGUAGE plpgsql AS $$
DECLARE before_rows bigint; gone bigint; diff bigint; mirror_diff bigint; left_rows text;
BEGIN
  PERFORM make_view(s);
  CREATE TEMP TABLE b AS SELECT * FROM answer(s);
  CREATE TEMP TABLE nb AS SELECT * FROM newest(s);
  SELECT count(*) INTO before_rows FROM ONLY pg_temp.b;
  gone := prune(s, '2025-12-01');
  SELECT count(*) INTO diff FROM ((SELECT * FROM b EXCEPT ALL SELECT * FROM answer(s))
                                   UNION ALL (SELECT * FROM answer(s) EXCEPT ALL SELECT * FROM b)) d;
  SELECT count(*) INTO mirror_diff FROM ((SELECT * FROM nb EXCEPT ALL SELECT * FROM newest(s))
                                         UNION ALL (SELECT * FROM newest(s) EXCEPT ALL SELECT * FROM nb)) d;
  EXECUTE format('SELECT string_agg(concat_ws('' '', _loaded_at::date, _op, id, code, city, city__9), ''; ''
                    ORDER BY _loaded_at, _op DESC, id) FROM ONLY %I.log', s) INTO left_rows;
  DROP TABLE b, nb;
  RETURN format('%s: %s rows pruned; history from the cut-off on %s; newest per key %s; left: %s', s, gone,
                CASE WHEN diff = 0 THEN 'the same' ELSE diff || ' rows differ' END,
                CASE WHEN mirror_diff = 0 THEN 'the same' ELSE mirror_diff || ' rows differ' END, left_rows);
END $$;

CREATE FUNCTION new_log(s text, keys text) RETURNS void LANGUAGE plpgsql AS $$ BEGIN
  EXECUTE format('CREATE SCHEMA %I', s);
  EXECUTE format('CREATE TABLE %I.log (_run bigint, _op text, _loaded_at timestamptz, id int, code text, city text,
                  city__9 text)', s);
  EXECUTE format('COMMENT ON COLUMN %I.log._op IS %L', s, keys);
END $$;

\echo == J1 key changed once (id to code), the change older than log_keep
SELECT new_log('j1', '[{"key": ["id"]}, {"from": "2025-06-01T00:00:00+00:00", "key": ["code"]}]');
INSERT INTO j1.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 1, 'a', 'Bonn'), ('I', '2024-01-01', 2, 'b', 'Ulm'),
  ('U', '2024-05-01', 1, 'a', 'Kiel'),
  ('D', '2025-06-01', 1, 'a', 'Kiel'), ('D', '2025-06-01', 2, 'b', 'Ulm'),
  ('I', '2025-06-01', 1, 'a', 'Kiel'), ('I', '2025-06-01', 2, 'b', 'Ulm'),
  ('U', '2026-02-01', 1, 'a', 'Hof');
SELECT check_case('j1');

\echo == J2 key changed once, younger than log_keep; code is new with the key, so the old rows have none (C14)
SELECT new_log('j2', '[{"key": ["id"]}, {"from": "2026-06-01T00:00:00+00:00", "key": ["code"]}]');
INSERT INTO j2.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 1, NULL, 'Bonn'), ('I', '2024-01-01', 2, NULL, 'Ulm'),
  ('U', '2025-03-01', 1, NULL, 'Kiel'),
  ('I', '2025-04-01', 3, NULL, 'Hof'), ('D', '2025-05-01', 3, NULL, 'Hof'),
  ('D', '2026-06-01', 1, NULL, 'Kiel'), ('D', '2026-06-01', 2, NULL, 'Ulm'),
  ('I', '2026-06-01', 1, 'a', 'Kiel'), ('I', '2026-06-01', 2, 'b', 'Ulm');
SELECT check_case('j2');

\echo == J3 key changed twice (id, code, id), the first change older and the second younger than log_keep
SELECT new_log('j3', '[{"key": ["id"]}, {"from": "2025-06-01T00:00:00+00:00", "key": ["code"]},
                       {"from": "2026-06-01T00:00:00+00:00", "key": ["id"]}]');
INSERT INTO j3.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 1, 'a', 'Bonn'),
  ('D', '2025-06-01', 1, 'a', 'Bonn'), ('I', '2025-06-01', 1, 'a', 'Bonn'),
  ('U', '2025-09-01', 1, 'a', 'Kiel'),
  ('I', '2026-01-01', 2, 'b', 'Ulm'),
  ('D', '2026-06-01', 1, 'a', 'Kiel'), ('D', '2026-06-01', 2, 'b', 'Ulm'),
  ('I', '2026-06-01', 1, 'a', 'Kiel'), ('I', '2026-06-01', 2, 'b', 'Ulm');
SELECT check_case('j3');

\echo == J4 key changed twice, both older than log_keep: the first two stretches go whole
SELECT new_log('j4', '[{"key": ["id"]}, {"from": "2025-01-01T00:00:00+00:00", "key": ["code"]},
                       {"from": "2025-06-01T00:00:00+00:00", "key": ["id"]}]');
INSERT INTO j4.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 1, 'a', 'Bonn'),
  ('D', '2025-01-01', 1, 'a', 'Bonn'), ('I', '2025-01-01', 1, 'a', 'Bonn'),
  ('D', '2025-06-01', 1, 'a', 'Bonn'), ('I', '2025-06-01', 1, 'a', 'Bonn');
SELECT check_case('j4');

\echo == J7 the value of a key changes (C13, 7 becomes 8) before the cut-off, under one key
SELECT new_log('j7', '[{"key": ["id"]}]');
INSERT INTO j7.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 7, 'a', 'Bonn'),
  ('D', '2025-03-01', 7, 'a', 'Bonn'), ('I', '2025-03-01', 8, 'a', 'Bonn');
SELECT check_case('j7');

\echo == J9 a column retired (city to city__9) in the first stretch, which the change of key ended before the cut-off
SELECT new_log('j9', '[{"key": ["id"]}, {"from": "2025-06-01T00:00:00+00:00", "key": ["code"]}]');
INSERT INTO j9.log (_op, _loaded_at, id, code, city, city__9) VALUES
  ('I', '2024-01-01', 1, 'a', NULL, '10'), ('I', '2024-01-01', 2, 'b', NULL, '20'),
  ('U', '2025-03-01', 1, 'a', 'Bonn', NULL), ('U', '2025-03-01', 2, 'b', 'Ulm', NULL),
  ('D', '2025-06-01', 1, 'a', 'Bonn', NULL), ('D', '2025-06-01', 2, 'b', 'Ulm', NULL),
  ('I', '2025-06-01', 1, 'a', 'Bonn', NULL), ('I', '2025-06-01', 2, 'b', 'Ulm', NULL);
SELECT check_case('j9');
SELECT 'j9: the log still has city__9: ' || count(*) FROM pg_attribute
 WHERE attrelid = 'j9.log'::regclass AND attname = 'city__9' AND NOT attisdropped;

\echo == J10 the rule over the whole log under the last key alone (one partition, no cut) gets J2 wrong
SELECT new_log('naive', '[{"key": ["id"]}, {"from": "2026-06-01T00:00:00+00:00", "key": ["code"]}]');
INSERT INTO naive.log (_op, _loaded_at, id, code, city) VALUES
  ('I', '2024-01-01', 1, NULL, 'Bonn'), ('I', '2024-01-01', 2, NULL, 'Ulm'),
  ('U', '2025-03-01', 1, NULL, 'Kiel'),
  ('D', '2026-06-01', 1, NULL, 'Kiel'), ('D', '2026-06-01', 2, NULL, 'Ulm'),
  ('I', '2026-06-01', 1, 'a', 'Kiel'), ('I', '2026-06-01', 2, 'b', 'Ulm');
SELECT make_view('naive');
CREATE TEMP TABLE nb AS SELECT * FROM answer('naive');
DELETE FROM ONLY naive.log WHERE ctid IN (SELECT ctid FROM (
  SELECT ctid, _op, _loaded_at, lead(_loaded_at) OVER (PARTITION BY code ORDER BY _loaded_at) AS ended
    FROM ONLY naive.log) h WHERE ended < '2025-12-01' OR _op = 'D' AND _loaded_at < '2025-12-01');
SELECT 'naive: lost at ' || moment::date || ': ' || concat_ws(' ', id, city)
  FROM (SELECT * FROM nb EXCEPT ALL SELECT * FROM answer('naive')) d ORDER BY moment, id;
