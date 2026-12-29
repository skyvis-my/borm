---
name: design-principles
description: Choose between Borm designs or infer recurring preferences from commits and reviews. Use for /design-principles and trade-offs involving API scope, query cost, portability or evidence.
---

# Choose a Borm design

The owner approved all five principles on 2026-12-29. Compare options against the
[architecture](../../../docs/development/architecture.md#design-principles).
Name the decisive principle, the cost of the choice and what could reverse it.
Use $empirical-research for disputed facts and $project-goals for measurements.

1. **Validate early.** Prefer typed constraints when the compiler has the facts.
   Check dynamic input before execution. See 6504726 “Use the relocated package
   in the compiler rejection check” and 9f35e3a “Add allowlisted filtering and grouped queries”.
2. **Expose query cost.** Keep binds inspectable and measure extra work against
   a comparable baseline. See ade4234 “Clarify named row decoding and show emitted
   query parameters” and 00a0a4c “Generate the mixed workload benchmark table from replay results”.
3. **Make write scope explicit.** Preserve caller filters and require deliberate
   intent when widening writes. See e574b55 “Add bulk upserts and guarded mutation
   updates” and eb06b3a “Exercise ordered SQL, request scopes and tenant isolation
   in disposable PostgreSQL clusters”.
4. **Respect engine differences.** Specialize a path when a shared implementation
   would weaken guarantees. See b3225f3 “Add PostgreSQL transaction adapter” and
   e30e5fd “Select native PostgreSQL mutation plans for 17, 18 and 19 from startup metadata”.
5. **Match claims to evidence.** Test the actual execution path and state the
   measured scope. See 4dc4b53 “Integrate static query generation and execute
   generated binders and decoders on both engines” and c9be9fd “Verify PostgreSQL
   WAL preparation and report benchmark configuration drift”.

## Calibration

Reviewed 66 available commit subjects through 565ba7a. No PRs were listed.
Absence of a feature gives no rejection evidence.
On refresh, review up to 100 recent commits and available PR reviews, inspect
relevant diffs and look for reversals. Cite accepted and rejected alternatives
only where recorded. Ask before locking revised principles.

A fresh agent matched five forced choices against commits 965ddae, df76d37,
85254db, a32e4b6 and 960def9. This proxy leaves PR calibration open. Before
claiming independent preference matching, give a fresh evaluator five unseen
PR questions without outcomes, compare with owner decisions and require 5/5.
Investigate misses, revise the relevant guidance and retest on new cases.
