# 02 `rest` and a field that no object has

Status: done

**Model:** Sonnet

`rest` takes a column named in the definition that no object of any page has as empty, without a word. A misspelt name in the definition and a field the source renamed look like that too, and the mirror's values become null in one run.

**Proposal.** A column that is in no object of the whole read fails the run, naming the fields that are there. One that is in some objects stays null in the others, as now. A table without rows says nothing.

**The price.** An API that leaves out empty fields, asked while the field is empty in every row, would fail. That is rare, and the way out is to take the column away.

**Question to the owner:** is a column that is nowhere a mistake?

**Decided (2026-12-27):** as proposed, built for 0.12.0 (decision 65).
