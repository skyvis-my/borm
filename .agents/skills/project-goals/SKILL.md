---
name: project-goals
description: Measure Borm's local regression baseline, define numeric subsystem goals, or assess whether a proposed change improves a caller workflow. Use for /project-goals and measurable acceptance criteria.
---

# Measure Borm progress

The owner approved **11/11 local subsystem checks passing** on 2026-12-29.
Each row requires 100% passing, with zero skipped, refused or
missing cases. This is a regression indicator. For release coverage, assess
the [full workflows](../../../docs/development/project-goals.md) separately
for each promised engine and version.

Run from the checkout root with Bash, jq, Blood 0.0.25 and the
[local prerequisites](../../../docs/development/verification.md).

```sh
.agents/skills/project-goals/scripts/baseline
```

Append the area in the first column to that command for a focused run.
The [script](scripts/baseline) uses disposable PostgreSQL and generated
DDL. It counts named package tests, checks transitive failures separately
and runs the CLI process suite through `make cli-check`.

| Area | Local check | Baseline |
| --- | --- | --- |
| schema | Schema definitions | 59/59 |
| queries | SELECT builders | 126/126 |
| writes | Mutation builders | 177/177 |
| relations | Relation planning and assembly | 90/90 |
| generation | Static query generator | 25/25 |
| codecs | Value conversion | 62/62 |
| d1 | D1 administration | 22/22 |
| transactions | Transaction scopes | 114/114 |
| requests | Request integration | 74/74 |
| migrations | Migration execution | 31/31 |
| cli | CLI acceptance including SQLite and PostgreSQL | 1/1 |

Measured 2026-12-29 on the modified checkout based on 565ba7a with Blood
0.0.25 and local PostgreSQL 19.0 tools. Result 11/11. Counts describe
this run. Investigate shrinking coverage before accepting a new baseline.
Worker execution, MySQL and performance require separate evidence.

For a change, record the affected baseline before editing and rerun after
each iteration. Define one direct outcome such as queries per batch or
incorrect rows after rollback. State its unit, threshold and measurement
command before testing. Use [performance budgets](../../../docs/development/project-goals.md#performance-goals)
where applicable. Recommend shipping an improvement only when the measured
benefit meets its threshold and the full local score holds. Seek approval
before changing the overall target.
