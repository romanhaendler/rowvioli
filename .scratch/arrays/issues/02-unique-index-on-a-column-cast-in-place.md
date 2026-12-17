# A consumer's unique index on a column whose values become one

Status: resolved (in 0.10.1)

A consumer's unique index or constraint on a text column that is no key, whose values the cast in place makes
one (`10.0.0.1` and `10.0.0.1/32` as `inet`), fails every run with Postgres's `could not create unique index`,
which names the index and no way out. For a key column the run already takes the old rule (`casts`, the count
of distinct values). Not reproduced in a test.

Idea: the same count for a column under a unique index of a consumer, or a reason that names the index and says
to drop it.
