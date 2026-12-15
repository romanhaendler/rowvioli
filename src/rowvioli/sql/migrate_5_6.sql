-- Version 5 to 6: the age counts from the read, a run begins early enough to publish within max_age, and a table
-- that cannot keep it says so (.scratch/freshness/spec.md). The views are replaced in place, so grants on them stay.
-- read_at: when the run whose rows are published began (its claim); usual_run: the usual time of a successful run,
-- claim to publish, each older run counting half as much as the one after it. Both written by load.publish.
ALTER TABLE _rowvioli.tables ADD COLUMN read_at timestamptz, ADD COLUMN usual_run interval;
UPDATE _rowvioli.meta SET schema_version = 6;
-- from the last successful run, else the publish: no table looks fresher or later than it is. Only a published one:
-- a table under a new target name has runs of the old one
UPDATE _rowvioli.tables t SET (read_at, usual_run) = (
       SELECT r.started_at, r.finished_at - r.started_at FROM _rowvioli.runs r
        WHERE r."table" = t.id AND r.status = 'ok' ORDER BY r.run DESC LIMIT 1)
 WHERE t.loaded_at IS NOT NULL;
UPDATE _rowvioli.tables SET read_at = loaded_at WHERE read_at IS NULL;

CREATE OR REPLACE VIEW _rowvioli.status AS
SELECT t.id, s.id AS source_id, t.source, t.source_table,
       t.target_schema || '.' || t.target_table AS target_table,
       t.max_age, t.loaded_at, now() - t.read_at AS age, d.due_at, st.status, t.attempts,
       CASE WHEN st.status = 'failed' THEN coalesce(t.reason, 'worker lost') ELSE t.reason END AS reason,
       t.attempted_at, t.requested_at,
       -- progress while the staging table fills, null where the reading role cannot see it (decision 31)
       (SELECT p.tuples_processed FROM pg_stat_progress_copy p WHERE p.pid = h.pid) AS rows_written,
       (SELECT r.rows_read FROM _rowvioli.runs r WHERE h.pid IS NOT NULL AND r."table" = t.id AND r.status = 'ok'
         ORDER BY r.run DESC LIMIT 1) AS rows_last_run,
       t.read_at, t.usual_run, l.late,
       -- why a table cannot keep its max_age: it is late in every cycle once twice its usual run and the ten seconds
       -- (the lead of the due rule) do not fit into it; else, while it is late, that it waits for a slot of its source
       -- (parallel) or that no worker took it. Apart from reason, which says why the last run failed. One
       -- scalar subquery, so that a query which does not select warning (the claim) does not pay for it
       (SELECT format(max(m.sentence), VARIADIC array_agg(f.text ORDER BY u.i))
          FROM (SELECT CASE
                  WHEN 2 * t.usual_run + interval '10 seconds' > t.max_age
                  THEN 'runs usually take %s, so the mirror gets %s old before the next run can publish: more than '
                       'max_age %s'
                  WHEN l.late IS NOT NULL AND st.status = 'ok' AND d.due_at <= now()
                  THEN CASE WHEN coalesce(busy.n, 0) >= s.parallel
                            THEN format('due for %%s, waiting for a free slot of its source: parallel = %s', s.parallel)
                            ELSE 'due for %s and no worker is free to take it'
                       END
                END AS sentence,
                CASE WHEN 2 * t.usual_run + interval '10 seconds' > t.max_age
                     THEN ARRAY[t.usual_run, 2 * t.usual_run + interval '10 seconds', t.max_age]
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
 CROSS JOIN LATERAL (SELECT least(CASE
         WHEN t.attempted_at IS NULL THEN now()
         WHEN t.requested_at > t.attempted_at THEN t.requested_at
         -- early enough that a run twice as long as usual, taken by a worker within ten seconds, publishes in time
         WHEN t.attempts = 0
         THEN t.read_at + t.max_age - (2 * coalesce(t.usual_run, interval '0') + interval '10 seconds')
         -- the pause: one minute, doubled per further attempt, never longer than max_age
         ELSE t.attempted_at + least(interval '1 minute' * power(2, least(t.attempts - 1, 30)), t.max_age)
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

-- The promise measured (docs/target.md "Freshness"), as in version 5 with the age from the read: a mirror is late from
-- one max_age after the run that published it began until the next publish, so a table that keeps its promise reads 100.
CREATE OR REPLACE VIEW _rowvioli.freshness AS
SELECT t.id, t.source, t.source_table, t.target_schema || '.' || t.target_table AS target_table, t.max_age, f.since,
       100 * (1 - extract(epoch FROM m.late) / nullif(extract(epoch FROM now() - f.since), 0)) AS kept, m.worst_age
  FROM _rowvioli.tables t
  JOIN _rowvioli.sources s ON s.name = t.source
  -- the runs of one table follow each other (the table lock), so the first by run is the first publish
  LEFT JOIN LATERAL (SELECT greatest(r.finished_at, now() - interval '30 days') AS since FROM _rowvioli.runs r
                      WHERE r."table" = t.id AND r.status = 'ok' ORDER BY r.run LIMIT 1) f ON true
  -- the publish the measure starts under
  LEFT JOIN LATERAL (SELECT r.run FROM _rowvioli.runs r
                      WHERE r."table" = t.id AND r.status = 'ok' AND r.finished_at <= f.since
                      ORDER BY r.run DESC LIMIT 1) b ON true
  -- each publish until the next or now: late from one max_age after its read, counted from the start of the measure
  -- on, and not before the publish itself, so that a run longer than max_age does not count its lateness twice
  LEFT JOIN LATERAL (SELECT sum(greatest(least(p.next, now()) - greatest(p.read + t.max_age, p.published, f.since),
                                         interval '0')) AS late,
                            max(least(p.next, now()) - p.read) AS worst_age
                       FROM (SELECT r.started_at AS read, r.finished_at AS published,
                                    lead(r.finished_at) OVER (ORDER BY r.run) AS next
                               FROM _rowvioli.runs r
                              WHERE r."table" = t.id AND r.status = 'ok' AND r.run >= b.run) p) m ON true
 WHERE t.enabled AND s.enabled;
