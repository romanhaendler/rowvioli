-- Version 4 to 5: what a table keeps and belongs to, and the index that bounds the search for a dead run.
-- log_keep: how long a change log is kept; pruned_at: when it was last pruned; "group": tables published together.
ALTER TABLE _rowvioli.tables ADD COLUMN log_keep interval, ADD COLUMN pruned_at timestamptz, ADD COLUMN "group" text;
UPDATE _rowvioli.meta SET schema_version = 5;
-- the claim looks for the newest run of one table (load.claim)
CREATE INDEX ON _rowvioli.runs ("table", run);
