# An array of a domain over numeric goes the driver's way

Status: resolved (in 0.10.1)

The `postgres` connector reads an array through text where the driver's list has an item type it knows, and a
`numeric[]` by the driver's name. An array of a domain over `numeric` is neither: it is read as the driver's
list, arrives as `text[]`, and a two-dimensional one flattened, as before 0.10.0. A domain over `inet` stays
`text`, since only the types Postgres brings are named. Decide whether a domain arrives as its base type.
