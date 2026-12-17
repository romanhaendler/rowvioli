-- Version 6 to 7 changes no object: a worker of 0.9.3 or before, which refuses version 7, would deliver the columns
-- that now arrive with their source's type (numeric[], inet, the ranges and more) as text again, and so turn them back
-- into text and split their history (decision 54, item 9).
UPDATE _rowvioli.meta SET schema_version = 7;
