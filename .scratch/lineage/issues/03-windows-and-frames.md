# Windows that take the whole partition

Status: wontfix

**Model:** Opus

`lag` and `lead` by one have exact makers. A running total (`sum(...) over (partition by ... order by ...)`) has the whole partition, so rows after the row asked for count as makers, and `touches` names rows that did not change. It is right in the sense of the proof and wider than needed.

Exact makers need the comparison of the order's columns with their direction and their nulls, and the frame. Take it up when somebody asks about a running total and is misled.
