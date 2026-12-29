---
name: empirical-research
description: Evaluate a proposed Borm feature, design change, or performance claim when the decision depends on an unverified assumption. Compare against current behavior with a reproducible experiment and recommend a decision. Use for /empirical-research or requests to test an idea before committing to it.
---

# Empirical research for Borm

Work from the checkout root. Follow [AGENTS.md](../../../AGENTS.md) for setup,
package locations and checks. For a worked example, see the
[research guide](../../../docs/development/empirical-research.md).

## Frame the decision

Identify the caller's problem and the cheapest existing way to solve it.
Read the affected package's README and closest tests. Pick the relevant
[design principle](../../../docs/development/architecture.md#design-principles)
and [success measure](../../../docs/development/project-goals.md#subsystem-measures).
Before running the experiment, state what should improve, which behavior must
survive, and what result would change the recommendation.

Consult an available specialist skill when it provides a relevant method or
constraint. For example, use the Blood skill for a compiler question and
check the result against Borm's pinned toolchain. Resolve conflicting advice
by testing the disputed behavior in the target environment.

## Run the smallest decisive experiment

Choose a [verification path](../../../docs/development/verification.md).
Record the revision, relevant uncommitted changes and tool versions. Reuse
a focused test when it exercises the claim. Check that it actually ran and
inspect its assertions. Include a counterexample or failure case.

- For type guarantees, compile a valid use and an invalid one. Confirm the
  rejection comes from the intended constraint.
- For SQL rendering, compare text and ordered binds. For data integrity,
  exercise the target engine and inspect persisted state after failure.
- For speed, verify equal results first. Follow the
  [benchmark methods](../../../benchmarks/README.md) for paired runs and
  uncertainty. Keep engine, workload and connection state comparable.

When a proposal needs a prototype, isolate it from existing edits and compare
it with the baseline on identical inputs. For research-only requests, leave
the product unchanged. If implementation was requested too, carry the
findings into the change and rerun the relevant checks.

## Report the decision

Lead with adopt, revise, decline or inconclusive and explain the trade-off.
Give the observed result, baseline, command and evidence location. Separate
measured facts from predictions. If a check cannot run, report the missing
evidence and the smallest next experiment. Never count a skipped check as a pass.

## Connect the decision to both skills

For each new proposal, consult [design principles](../design-principles/SKILL.md)
and [project goals](../project-goals/SKILL.md). Report principle fit, the
before and after metric, and the smallest experiment that produced it.
When the suite already passes, measure the proposed benefit directly.
A passing suite alone cannot demonstrate improvement.

Record durable corrections in both skills when edits are in scope. In the
principles file capture the decision and its evidence. In goals capture the
metric and reproducer. For read-only work return proposed edits. Keep changes
to approved preferences or targets provisional until confirmed. Follow the
blind evaluation procedure in the principles skill after a correction.
