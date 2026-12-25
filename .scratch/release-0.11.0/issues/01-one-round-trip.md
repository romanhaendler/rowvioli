# A statement takes one round trip

Status: resolved
Blocked by: -

`target.sql` runs a statement without `COPY` (the driver's `use_copy = false`) and with its parameters as typed
literals, never inside a quoted name, a string or a comment. The `postgres` source's five `SET` go in one statement.
The catalogue questions a run asks more than once are asked once.

Red first: a run of a small unchanged table through a counting proxy makes at most half the 131 trips of 0.10.1.
Every value, type and error field a statement gives stays the same.
