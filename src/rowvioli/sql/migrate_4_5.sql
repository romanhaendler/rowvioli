-- Version 4 to 5: what a table keeps and belongs to, and the index that bounds the search for a dead run.
-- log_keep: how long a change log is kept; pruned_at: when it was last pruned; "group": tables published together.
ALTER TABLE _rowvioli.tables ADD COLUMN log_keep interval, ADD COLUMN pruned_at timestamptz, ADD COLUMN "group" text;
UPDATE _rowvioli.meta SET schema_version = 5;
-- the claim looks for the newest run of one table (load.claim), the freshness view for the runs of one table
CREATE INDEX ON _rowvioli.runs ("table", run);

-- The promise measured (docs/target.md "Freshness"): for each enabled table, from 30 days ago or its first publish
-- if later, the share of the time its mirror was within today's max_age, and the worst age. A publish is a run that
-- ended ok; from one max_age after it until the next publish the mirror is late. Nothing is stored.
CREATE VIEW _rowvioli.freshness AS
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
  -- each publish until the next or now: late from one max_age after it, counted from the start of the measure on
  LEFT JOIN LATERAL (SELECT sum(greatest(least(p.next, now()) - greatest(p.at + t.max_age, f.since),
                                         interval '0')) AS late,
                            max(least(p.next, now()) - p.at) AS worst_age
                       FROM (SELECT r.finished_at AS at, lead(r.finished_at) OVER (ORDER BY r.run) AS next
                               FROM _rowvioli.runs r
                              WHERE r."table" = t.id AND r.status = 'ok' AND r.run >= b.run) p) m ON true
 WHERE t.enabled AND s.enabled;
