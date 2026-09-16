# Implementation Planning V2

## Invariants

- Direct calls and multi-step compositions are one mode: `grounded_implementation`.
- `exploratory_implementation` exists only to close evidence gaps. Successful exploration is promoted into the grounded mode before review/build/run.
- Behavior vocabulary and aliases may improve retrieval, but they are not correctness evidence.
- Model output is never evidence by itself. Project member APIs must be present in the source/API allowlist, used inside the owning requirement Trace, and pass compile/runtime gates.
- An assertion must consume a value produced by its grounded observer; an unrelated true expression is rejected.
- Business source is not modified during exploration. Generated candidates, probes and exploration history remain under allowed generated paths.

## Plan schema

`ImplementationPlan` schema version 3 builds on V2 and adds:

- `mode` and `planning_status`
- behavior-neutral requirement contracts
- a typed execution graph (`nodes` and `edges`)
- capability evidence with provenance and confidence
- unresolved evidence gaps and candidate capabilities
- bounded exploration history
- generation strategy separate from planning mode
- operator-level DAG nodes (`setup`, `command`, `observer`, `oracle`)
- deterministic `PlanVerifier` output in `plan_verification`

Legacy `status`, `implementation_spec`, `api_bindings` and `blockers` remain available while existing stored tasks and CLI consumers migrate.

## Modes

### Grounded implementation

A plan is grounded when all setup, command and observer/oracle paths have evidence. A one-call implementation is a graph with one call node; composition is the same graph model with more nodes. `generation_strategy` selects reference cloning or grounded synthesis without creating another planning mode.

### Exploratory implementation

Exploration starts only when the evidence graph has open gaps and at least one source/reference candidate. It records hypotheses and enforces budgets for generation, compile probes and runtime probes. A candidate becomes grounded only after binding validation. Compile and runtime gates subsequently upgrade evidence levels.

If no candidate exists, or the exploration budget is exhausted, the task reports a capability gap instead of fabricating an implementation.

## Evidence levels

1. `hypothesis`
2. `source_verified`
3. `reference_verified`
4. `compile_verified`
5. `runtime_verified`
6. `mutation_verified`

Only mutation/regression-verified bindings are persisted in `indexes/verified_capabilities.jsonl` for reuse. Runtime success remains task-local until the same test kills its targeted mutant and passes again after restoration. Persisted entries are revalidated against the current source index before reuse.

## Durable execution

Each orchestration step writes an append-only checkpoint with an operation id, step number and idempotency key. The task row uses a monotonically increasing version for compare-and-swap updates. Restart recovery overlays the latest checkpoint; repeated approve/regenerate/cancel requests for the same task are serialized and cannot silently overwrite a newer state.

## Mutation verification

`MutationInjector` is a small adapter owned by the caller. For every applicable semantic profile the orchestrator performs:

1. baseline test already passed;
2. `apply(profile, context)` activates one targeted fault;
3. the same test must fail;
4. `restore(token, context)` removes the fault;
5. the same test must pass again.

Only requirement ids attached to a successful mutant cycle receive `mutation_verified` evidence. A test that keeps passing while the behavior is disabled is classified as non-discriminating rather than successful.

## Evaluation

`scripts/run_agent_eval.py` scores stored run artifacts using deterministic gates: plan validity, build, discovery, runtime, requested-platform coverage and mutation kill/restore. The baseline dataset includes direct, composed, exploratory-gap, compile-failure, compiles-but-wrong, vacuous-assertion, platform-gap and false-completion cases.

## Failure routing

- API/include/signature/compile errors return to code generation.
- missing Automation discovery returns to code generation.
- setup, world, pawn or timing failures return to evidence planning.
- runtime behavior or oracle failures return to exploration.
- unknown infrastructure failures require human review.

This prevents repeated whole-file rewrites when the defect is in the plan rather than the C++ syntax.
