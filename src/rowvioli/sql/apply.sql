-- `apply`, in one transaction. The whole definition is the one jsonb parameter $1 of every statement.
-- Only the definition's columns are written: what the workers experienced is never touched, with one exception:
-- a table under a new target name loses its history of loads (attempted_at, attempts, reason, loaded_at, read_at,
-- usual_run, whole_at), since the mirror under that name does not exist yet. requested_at stays: a request still counts.

-- A time zone this Postgres does not know raises here: on a row it would fail the status view for every table.
SELECT DISTINCT now() AT TIME ZONE timezone FROM jsonb_to_recordset($1::jsonb -> 'tables') AS x(timezone text);

-- A table read another way than before is read whole once (decision 61). Before the upserts, which overwrite what this
-- compares with. The connection is sealed, so another one cannot be told from the same.
UPDATE _rowvioli.tables t SET whole_at = NULL
  FROM jsonb_to_recordset($1::jsonb -> 'tables') AS x(source text, source_table text, target_schema text,
                                                     target_table text, key text[], changed_at text, options jsonb),
       jsonb_to_recordset($1::jsonb -> 'sources') AS y(name text, type text, options jsonb),
       _rowvioli.sources s
 WHERE t.source = x.source AND t.source_table = x.source_table AND y.name = t.source AND s.name = t.source
   AND (t.target_schema, t.target_table, t.key, t.changed_at, t.options, s.type, s.options)
       IS DISTINCT FROM (x.target_schema, x.target_table, x.key, x.changed_at, x.options, y.type, y.options);

INSERT INTO _rowvioli.sources AS s (name, type, parallel, options, connection, key_id, enabled)
SELECT name, type, parallel, options, decode(connection, 'base64'), key_id, true
  FROM jsonb_to_recordset($1::jsonb -> 'sources') AS x(name text, type text, parallel int,
                                                      options jsonb, connection text, key_id text)
    ON CONFLICT (name) DO UPDATE SET type = excluded.type,
       parallel = excluded.parallel, options = excluded.options, connection = excluded.connection,
       key_id = excluded.key_id, enabled = true;

UPDATE _rowvioli.sources SET enabled = false, connection = NULL, key_id = NULL
 WHERE name NOT IN (SELECT x ->> 'name' FROM jsonb_array_elements($1::jsonb -> 'sources') x);

-- before the upsert, which overwrites the names it compares with. A table loading under the old name publishes
-- nothing: its run fails, since its row no longer gives it that name (decision 53), and the next run loads the new one.
UPDATE _rowvioli.tables t SET attempted_at = NULL, attempts = 0, reason = NULL, loaded_at = NULL, read_at = NULL,
       usual_run = NULL
  FROM jsonb_to_recordset($1::jsonb -> 'tables') AS x(source text, source_table text, target_schema text,
                                                     target_table text)
 WHERE t.source = x.source AND t.source_table = x.source_table
   AND (t.target_schema, t.target_table) IS DISTINCT FROM (x.target_schema, x.target_table);

INSERT INTO _rowvioli.tables AS t (source, source_table, target_schema, target_table, key, max_age, at, timezone,
                                   log, max_delete_share, max_seconds, options, log_keep, changed_at,
                                   enabled)
SELECT source, source_table, target_schema, target_table, key, max_age::interval, at, timezone, log, max_delete_share,
       max_seconds, options, log_keep::interval, changed_at, true
  FROM jsonb_to_recordset($1::jsonb -> 'tables') AS x(source text, source_table text, target_schema text,
                                                     target_table text, key text[], max_age text, at time[],
                                                     timezone text, log boolean, max_delete_share numeric,
                                                     max_seconds int, options jsonb, log_keep text, changed_at text)
    ON CONFLICT (source, source_table) DO UPDATE SET target_schema = excluded.target_schema,
       target_table = excluded.target_table, key = excluded.key,
       max_age = excluded.max_age, at = excluded.at, timezone = excluded.timezone, log = excluded.log,
       max_delete_share = excluded.max_delete_share, max_seconds = excluded.max_seconds, options = excluded.options,
       log_keep = excluded.log_keep, changed_at = excluded.changed_at, enabled = true;

UPDATE _rowvioli.tables SET enabled = false
 WHERE (source, source_table) NOT IN (SELECT x ->> 'source', x ->> 'source_table'
                                        FROM jsonb_array_elements($1::jsonb -> 'tables') x);

-- the settings of rowvioli.toml; without the file they stay as they are
UPDATE _rowvioli.meta SET definition = $1::jsonb ->> 'definition',
       max_running = coalesce(($1::jsonb #>> '{project,max_running}')::int, max_running),
       runs_keep = coalesce(($1::jsonb #>> '{project,runs_keep}')::interval, runs_keep);
