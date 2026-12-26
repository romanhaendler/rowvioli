# A connector written by an agent stops where its source is wrong

Status: ready-for-human

**Who implements:** Opus (the rules of `batch` and what a check may promise need judgement). Review: Opus.

## Problem

A connector is thirty lines, and a coding agent writes it in a minute or two. Whether it is right shows only when the source misbehaves, months later: a field that was renamed, an error with an empty body, a page number that is ignored. The documents' own example got three of these wrong, and whoever copied it did too. There was no way to try a connector without a target, and nothing in the installed package said how to write one.

## Solution

The program refuses what an author does not know to look for (decision 65): `batch`, a page that repeats, `rowvioli read`, and a skill in the package whose code the tests run.

## Out of scope

- An MCP server, a catalogue of definitions per API, more options of `rest`: decision 65 says why.
- A field `rest` finds in no object of a page. It stays null, as documented, because many APIs leave out what is empty; so a field that was renamed at the source becomes null there. `issues/02` asks the owner.
- What a connector maps itself. `row["urgent"] == "Y"` makes false of a value nobody knew; only its author can say that. The skill says to raise.
