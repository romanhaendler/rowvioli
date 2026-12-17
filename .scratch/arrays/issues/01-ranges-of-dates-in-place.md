# A range of dates or timestamps takes its type in place

Status: resolved (in 0.10.1)

0.10.0 alters a mirror's text column to the source's type in place only for types whose text reads the same
under any setting (decision 54, item 9). `daterange`, `tsrange`, `tstzrange` and their multiranges are left
out: a mirror loaded before 0.9.1 can hold their text in the source role's `DateStyle`, which the target would
read by its own. So such a column goes and comes back with a change log, and a table without one stops once
with the `DROP COLUMN` to run.

Question: take them in place where every value has the ISO form (a check of the text's shape, or a round trip
under a pinned `DateStyle` and `TimeZone`), so that no table stops at the upgrade? A `tstzrange` carries the
source role's offset in its text, so a round trip of the text fails for it unless the offset is taken into account.
