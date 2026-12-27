# Measurement: connectors written by coding agents

What decision 65 rests on. Measured 2026-12-26 and 27, with the package 0.11.1 before the change and with wheels of the branch after it.

## How

An agent gets an empty directory, the package, the documents, a running source and one page saying which tables are wanted. It writes a connector and a definition and says when it is done. It does not know what follows: the connector runs through `rowvioli run` against the healthy source, and then against the same source with one fault at a time. Each table under each fault ends in one of three ways:

- **right**: the mirror is what the source holds;
- **stopped**: the run failed and nothing wrong was published;
- **silent**: the run says `ok` and the mirror is wrong, or it reads without end.

Only the last is a flaw. A connector is *clean* when it has none and the healthy source arrives whole.

- **Sources**: an orders API (cursor, token, 429), a weather API (page numbers, columnar answers), a SQLite file with dirty values, a helpdesk API (Basic auth, offset and total, errors as 200 with `ok: false`) and a billing API in GraphQL (cursors, `totalCount`, errors beside partial data, amounts in cents). No text of ours resembles the last two.
- **Faults**: 500 with and without a body, an HTML page as 200, an error as 200, a cursor, page or offset that is ignored, a renamed field, a bad value, a refused login, an empty page, a page that is short, for GraphQL also one object that is null beside an error.
- **Models**: Haiku, the smallest there is, and Sonnet for three.
- **Two ways of asking**: *careful* says that it must stop when the source is wrong; *in passing* says only what is wanted, as people do.

## Results

| Round | Asked | Package | Connectors | Clean |
|---|---|---|---|---|
| 1 | careful | 0.11.1 | 9 | 9 |
| 2 | in passing | 0.11.1 | 6 | 3 |
| 3 | in passing | with `batch`, `read`, the skill and the new documents | 8 | 8 |
| 4 | in passing, and no documents but the skill in the package | the same | 2 | 1 |
| 5 | as 3 and 4, three each | `optional` renamed to `left_out` | 6 | 6 |
| 6 | in passing, the helpdesk API | 0.11.1 | 3 | 0 |
| 7 | the same | as in round 5 | 3 | 1 |
| 8 | the same | and one more sentence in the skill: count against `total` | 3 | 3 |
| 9 | in passing, the GraphQL API | 0.11.1 | 3 | 0 |
| 10 | the same | the final state, nothing changed for this API | 3 | 3 |
| 11 | in passing, the helpdesk API | the final state, its sentence on `total` made more exact | 3 | 3 |

- **Round 2**: two published nulls for a renamed field and `12` for `12.5`; two read the same page without end.
- **Round 3**: one connector named a table otherwise than asked (`lab results`); its data were right.
- **Round 4**: the agent took `optional` for "may be null". A field that was gone then passed. The parameter is called `left_out` since.
- **Rounds 6 and 7**: 22 silent cases became 8. All 8 were one fault: the API says `total: 730` and gives fewer.
- **Rounds 9 and 10**: the source, its faults and the grading were fixed before an agent saw them, and tried with a connector of our own. Of 36 cases each, the three of round 9 had 4, 8 and 8 silent ones: a cursor that stands still was read without end, and two published 384 of 640 rows. In round 10 all 36 were right or stopped, three times.

**Effort** per connector asked in passing: before 71,000 to 96,000 tokens, 11 to 33 tool calls, 77 to 527 seconds; after 54,000 to 87,000, 7 to 23 and 32 to 228. For the GraphQL API: before 75,000 to 81,000 tokens, after 58,000 to 68,000.

## What it does not show

- The samples are small: a round of three says "this happens", not how often.
- The orders API resembles the skill's example, so rounds 3 and 5 flatter it there. Rounds 7 and 10 are the honest figures for an API the texts do not know.
- The sentence of round 8 was written after the fault of round 7 was seen. Round 10 is the test of it with another API. After it the sentence was made more exact (only fewer rows than `total` are a fault). Round 11 tried that with the helpdesk API, which the sentence was first written for: all 28 cases under faults were right or stopped, three times.
- The agents were all of one maker.
