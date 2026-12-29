# Empirical research

Use this process when a new request depends on an assumption about Borm.
Keep the investigation proportional to the decision. A single counterexample
can settle a compatibility question. A latency claim needs repeated trials.

## Before choosing an implementation

1. **State the decision.** Describe the caller's problem and the current
   behavior. Include the option of using an existing API. Write down what
   observation would change your recommendation.
2. **Choose the criteria before testing.** Identify the relevant
   [design principles](architecture.md#design-principles) and a
   [subsystem measure](project-goals.md#subsystem-measures). Specify the
   expected improvement and the behavior that must survive. If they conflict,
   name the trade-off and who would bear the cost.
3. **Choose a method that can answer the question.** Read the package guide
   and closest tests. Use any relevant specialist skill for its procedures
   and limits. Check language assumptions with the pinned compiler and
   database assumptions with the target engine. For external behavior,
   consult versioned primary sources and reproduce the relevant case locally
   where possible.
4. **Compare against the baseline.** Hold inputs and environment constant.
   Exercise the normal entry point and a case that should fail. Use synthetic
   data and disposable databases. Check correctness before measuring speed.
   See [verification](verification.md) for available harnesses.
5. **Decide from the observations.** Recommend adopting, revising or declining
   the idea, or mark the result inconclusive. Record the revision and local
   changes, tool versions, commands, observations and remaining uncertainty.
   If evidence is missing, identify the smallest experiment that would settle
   the question. Keep a regression test only if it catches a distinct mistake.

## Worked example — should all updates use strict mode by default?

Suppose the goal is to prevent accidental whole-table updates without
breaking existing callers. Explicit write scope favors strict mode. The
compatibility test is whether switching builders preserves every currently
accepted update. One rejected input would disprove that assumption.

From the checkout root, run the [mutation suite](../../features/write-records/mutations/README.md).

```sh
make toolchain
BLOOD_NO_VERDICT_CACHE=1 blood test bf_mutations
```

With Blood 0.0.25 on the working tree based on `565ba7a`, including local
changes to the strict builder and its tests, all 197 tests passed with none
skipped. The [scope tests](../../features/write-records/mutations/predicates/strict_tests.blood)
compare the same PostgreSQL update through both builders. With a filter,
the queries match. Without one, the plain builder emits an unrestricted
update and the strict builder returns `NoPredicate`. Explicit authorization
also preserves an existing delete filter and its bind.

**Recommendation.** Use `build_strict` for new callers that require an
explicit scope. Treat changing the existing default as a breaking change.
The test establishes a public behavior difference at build time. It cannot
tell us how many applications depend on that behavior. To estimate migration
work, inspect callers that omit filters and count which ones intentionally
target every row.
