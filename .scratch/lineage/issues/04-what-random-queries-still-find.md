# What random queries still find

Status: ready-for-agent

**Model:** Opus

After the rule for running totals, 900 random queries (`tools/random_queries.py 110000 110900 40`) gave 816 right answers, 80 empty results, one row without a proof (110389, said so) and three where the checker says that a maker is missing: 110404 (a group by a subquery over a ROLLUP), 110523 (a share of a total below an EXISTS), 110638 (WITH RECURSIVE below an average). Not looked into yet: each is either a maker left out or a check that asks too much.

To be cleared up before `why` is published anywhere.
