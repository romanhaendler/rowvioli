-- Version 8 to 9: a table with changed_at reads what changed (decision 61). whole_at is when the last published read of
-- the whole table began, read_from the moment from which a run read, as it was given to the source, null for the whole
-- table. The status view compares the rows of a run under way with the last run of its kind. Decision 63: a short
-- max_age is due and pauses in proportion, and runs_keep is how long a run stays in runs. No worker of 0.10.1 or
-- before works with version 9. The view is replaced in place, so grants on it stay.
UPDATE _rowvioli.meta SET schema_version = 9;

ALTER TABLE _rowvioli.tables ADD changed_at text, ADD whole_at timestamptz;

ALTER TABLE _rowvioli.runs ADD read_from text;

ALTER TABLE _rowvioli.meta ADD runs_keep interval NOT NULL DEFAULT '90 days';

CREATE OR REPLACE VIEW _rowvioli.status AS
SELECT t.id, s.id AS source_id, t.source, t.source_table,
       t.target_schema || '.' || t.target_table AS target_table,
       t.max_age, t.loaded_at, now() - t.read_at AS age, d.due_at, st.status, t.attempts,
       CASE WHEN st.status = 'failed' THEN coalesce(t.reason, 'worker lost') ELSE t.reason END AS reason,
       t.attempted_at, t.requested_at,
       -- progress while the staging table fills, null where the reading role cannot see it (decision 31)
       (SELECT p.tuples_processed FROM pg_stat_progress_copy p WHERE p.pid = h.pid) AS rows_written,
       -- of the last run that read as the one under way does: the whole table, or what changed
       (SELECT r.rows_read FROM _rowvioli.runs r
         WHERE h.pid IS NOT NULL AND r."table" = t.id AND r.status = 'ok'
           AND (r.read_from IS NULL) = (SELECT n.read_from IS NULL FROM _rowvioli.runs n WHERE n."table" = t.id
                                         ORDER BY n.run DESC LIMIT 1)
         ORDER BY r.run DESC LIMIT 1) AS rows_last_run,
       t.read_at, t.usual_run, l.late,
       -- why a table cannot keep its max_age: it is late in every cycle once the lead of the due rule does not fit
       -- into it; else, while it is late, that it waits for a slot of its source
       -- (parallel) or that no worker took it. Apart from reason, which says why the last run failed. One
       -- scalar subquery, so that a query which does not select warning (the claim) does not pay for it
       (SELECT format(max(m.sentence), VARIADIC array_agg(f.text ORDER BY u.i))
          FROM (SELECT CASE
                  WHEN t.usual_run IS NOT NULL AND e.lead > t.max_age
                  THEN 'runs usually take %s, so the mirror gets %s old before the next run can publish: more than '
                       'max_age %s'
                  WHEN l.late IS NOT NULL AND st.status = 'ok' AND d.due_at <= now()
                  THEN CASE WHEN coalesce(busy.n, 0) >= s.parallel
                            THEN format('due for %%s, waiting for a free slot of its source: parallel = %s', s.parallel)
                            ELSE 'due for %s and no worker took it: none is running (start rowvioli work), every '
                                 'slot is busy, or a worker''s output says why'
                       END
                END AS sentence,
                CASE WHEN t.usual_run IS NOT NULL AND e.lead > t.max_age
                     THEN ARRAY[t.usual_run, e.lead, t.max_age]
                     ELSE ARRAY[now() - d.due_at]
                END AS spans) m,
               -- the durations as `rowvioli status` writes them (definition.duration): the first two of d, h, m, s
               -- that are not 0. Here and not in a function, so that the right to read this view is all a role
               -- needs (story 26)
               unnest(m.spans) WITH ORDINALITY u(span, i),
               LATERAL (SELECT extract(epoch FROM u.span)::bigint AS e) x,
               LATERAL (SELECT coalesce(string_agg(p.n || p.unit, ' ' ORDER BY p.o), '0s') AS text
                          FROM (SELECT * FROM (VALUES (x.e / 86400, 'd', 1), (x.e % 86400 / 3600, 'h', 2),
                                                      (x.e % 3600 / 60, 'm', 3), (x.e % 60, 's', 4)) v(n, unit, o)
                                 WHERE n > 0 ORDER BY o LIMIT 2) p) f
         WHERE m.sentence IS NOT NULL) AS warning
  FROM _rowvioli.tables t
  JOIN _rowvioli.sources s ON s.name = t.source
 -- the lead: early enough that a run twice as long as usual, taken by a worker within ten seconds, publishes in time,
 -- of a max_age below 20 seconds half of it, but never less than a worker needs, which looks every two seconds
 CROSS JOIN LATERAL (SELECT 2 * coalesce(t.usual_run, interval '0')
                            + least(interval '10 seconds', greatest(interval '3 seconds', t.max_age / 2)) AS lead) e
 CROSS JOIN LATERAL (SELECT least(CASE
         WHEN t.attempted_at IS NULL THEN now()
         WHEN t.requested_at > t.attempted_at THEN t.requested_at
         WHEN t.attempts = 0 THEN t.read_at + t.max_age - e.lead
         -- the pause: one minute, or max_age if that is shorter, doubled per further attempt up to the longer of the two
         ELSE t.attempted_at + least(least(interval '1 minute', t.max_age) * power(2, least(t.attempts - 1, 30)),
                                     greatest(interval '1 minute', t.max_age))
       END,
       -- the next load time: a request the clock makes, so it counts in every state (decision 36).
       -- The day the last run began and the day after hold every candidate.
       (SELECT min(c.instant)
          FROM unnest(t.at) a, generate_series(0, 1) day,
               LATERAL (SELECT ((t.attempted_at AT TIME ZONE t.timezone)::date + day + a)
                               AT TIME ZONE t.timezone AS instant) c
         WHERE c.instant > t.attempted_at)) AS due_at) d
 -- the table locks held per source in this database, the slots the claim counts (claimable.sql); for warning. A join
 -- and not a subquery of warning, because pg_locks is volatile: there it would keep the column from being dropped
  LEFT JOIN (SELECT k.classid, count(*) AS n FROM pg_locks k
              WHERE k.locktype = 'advisory' AND k.objsubid = 2 AND k.granted AND k.classid <> 0
                AND k.database = (SELECT oid FROM pg_database WHERE datname = current_database())
              GROUP BY k.classid) busy ON busy.classid = s.id::oid
 -- loading means: somebody holds the table lock (source id, table id) in this database
  LEFT JOIN LATERAL (SELECT l.pid FROM pg_locks l
                      WHERE l.locktype = 'advisory' AND l.objsubid = 2 AND l.granted
                        AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
                        AND l.classid = s.id::oid AND l.objid = t.id::oid) h ON true
 CROSS JOIN LATERAL (SELECT CASE
         WHEN h.pid IS NOT NULL THEN 'loading'
         WHEN t.attempted_at IS NULL THEN 'new'
         WHEN t.attempts = 0 THEN 'ok'
         ELSE 'failed'
       END AS status) st
 -- the promise broken: the age above max_age, whatever the status
 CROSS JOIN LATERAL (SELECT CASE WHEN now() - t.read_at > t.max_age THEN now() - t.read_at - t.max_age END AS late) l
 WHERE t.enabled AND s.enabled;
