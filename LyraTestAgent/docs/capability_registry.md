# Capability Registry and evidence policy

LyraTestAgent converts a request into a capability action graph before retrieval or TestSpec generation. Each node records its count, preconditions, effects, resources, implementation support, and causal links. This keeps synonyms and sentence wording out of the implementation workflow.

## Evidence levels

- `reusable_test`: a method-level CQTest reference covers the capability without unrelated action semantics.
- `reference_with_extras`: a method contains useful evidence but also performs actions the request did not ask for. It may be inspected, but it cannot be cloned as a complete implementation.
- `source_only`: indexed Lyra APIs exist, but no reusable CQTest method exists yet.
- `partial_source_only`: only part of the requested behavior has indexed APIs. Code generation must remain a draft unless an independently reviewed ImplementationSpec supplies the missing binding.
- `missing`: neither method-level test evidence nor relevant source evidence exists.

The generated report is `LyraTestAgent/artifacts/capability_coverage.json`. Rebuilding indexes refreshes it automatically.

## Adding foundational tests

Prioritize small methods with one action and one observable result:

1. Add tests for `partial_source_only` capabilities only when the product exposes a complete business API. Tests must not add or weaken business behavior.
2. Split `reference_with_extras` scenarios into minimal action-contract tests so the agent can compose them safely.
3. Rebuild method and symbol indexes, then confirm the capability moves to `reusable_test`.
4. Keep scenario-level tests for end-to-end coverage; do not use them as interchangeable action primitives.

Every generated implementation still requires complete bidirectional requirement bindings, PatchGuard, an isolated worktree, a real build, Automation discovery, and an explicit passing test record.
