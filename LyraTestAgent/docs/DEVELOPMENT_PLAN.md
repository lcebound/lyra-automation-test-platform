# LyraTestAgent Development Plan

This plan is adapted from the provided planning note and tightened for the current project state.

## Assessment And Adjustments

The original direction is sound: the old platform agent should not directly jump from a natural-language request to a pretend-ready test case. LyraTestAgent should be grounded in existing tests, Lyra source, compile feedback, and strict write permissions.

The main adjustments are:

1. Keep the workflow explicit and auditable, but let LLM handle requirement planning instead of hard-coded templates.
2. Treat pi-mono as the agent runtime foundation, but keep Lyra-specific behavior in this project folder through rules, prompts, tools, and generated artifacts.
3. Generate TestSpec with an LLM planner before generating code, then validate the result locally.
4. Produce patches and reports without mutating the configured Lyra working tree; validate in an isolated Git worktree.
5. Keep Unreal build and test commands behind fixed wrappers.
6. Require PatchGuard before build/test.
7. Mark Build.cs edits as `dependency_fix`; otherwise block them.
8. Do not claim generated C++ is executable unless it compiles and the Automation Test is discovered.

## Target Flow

```mermaid
flowchart TD
  A["User testing request"] --> B["Retrieve optional reference tests"]
  B --> C["Search required Lyra symbols/source"]
  C --> D["Build planner context"]
  D --> E["LLM generates TestSpec JSON"]
  E --> F["Local TestSpec validation"]
  F --> G["Human review"]
  G --> H["Generate test patch"]
  H --> I["PatchGuard"]
  I --> J["Build Lyra"]
  J --> K["Run Automation Test"]
  K --> L["Parse logs"]
  L --> M{"Pass?"}
  M -- "No, repair < 3" --> N["Repair from structured error"]
  N --> I
  M -- "Yes or stopped" --> O["Quality review"]
  O --> P["Final report"]
```

## Directory Layout

```text
LyraTestAgent/
  AGENTS.md
  docs/
    DEVELOPMENT_PLAN.md
  skills/
  prompts/
    generate_testspec.md
    generate_cqtest.md
    repair_from_log.md
    review_test_quality.md
  tools/
    testspec.py
    llm_client.py
    context_builder.py
    intent_planner.py
    repo_search.py
    build_existing_tests_index.py
    build_lyra_symbols_index.py
    test_retriever.py
    symbol_lookup.py
    patch_guard.py
    ue_build.py
    ue_test_runner.py
    ue_log_parser.py
    report_generator.py
  indexes/
    existing_tests.jsonl
    lyra_symbols.jsonl
    module_dependencies.jsonl
  generated/
    patches/
    reports/
    logs/
  config/
    lyra_paths.json
    allowed_paths.json
    test_templates.json
```

## MVP Order

1. Project skeleton and rules.
2. TestSpec data structure.
3. Existing test index generation.
4. Lyra symbol index generation.
5. Similar test retrieval.
6. LLM TestSpec planner prompt and local validator.
7. CQTest generation prompt.
8. PatchGuard.
9. UE build and test command wrappers.
10. UE log parser.
11. Report generator.
12. Up to three strict repair/rebuild/retest rounds.

## Phase 1 Implementation Note

The first implementation is `LyraTestAgent/run_mvp.py`.

It is intentionally strict:

- Missing indexes are fatal.
- Empty source-symbol retrieval remains fatal. Empty similar-test retrieval switches the planner to `source_only` evidence mode and is not fatal by itself.
- LLM-generated TestSpecs must pass local schema and alignment checks.
- Header includes must come from `lyra_symbols.jsonl`; the generator must not guess include paths.
- Build and test commands are dry-run unless `--execute-build` or `--execute-test` is set.
- Repair is optional, deterministic, and capped at three strict rebuild/retest rounds.

Indexing is split by role:

- `platform_test_cases.jsonl`: frontend/database test cases; this is the target shape for generated cases.
- `cqtest_implementations.jsonl`: ShooterTestsRuntime CQTest source; this is the primary code-style reference.
- `execution_controllers.jsonl`: `Source/LyraGame/Tests/**`; this explains Gauntlet/profiler/boot execution controllers and is not a primary similar-test source.

## Phase 2 Implementation Note

`LyraTestAgent/tools/repair_from_log.py` performs one strict repair round from structured UE logs.

Supported repair classes:

- `MissingInclude`
- `UnknownType`
- `TestNotDiscovered`

The repair tool works on patch text and writes a repaired patch. It does not directly mutate the Lyra project. `run_mvp.py` can invoke it with `--repair-log` or `--repair-on-failure`.

After the index split, generation combines BM25, CJK character n-grams, semantic behavior matching, and method-level evidence from `cqtest_methods.jsonl`. Low-confidence retrieval fails closed instead of returning unrelated defaults. The generated file targets `ShooterTestsRuntime/Private/Generated` and uses CQTest structure (`CQTest.h`, `TEST_CLASS_WITH_FLAGS`, `TEST_METHOD`, `ASSERT_THAT`) instead of Unreal `IMPLEMENT_SIMPLE_AUTOMATION_TEST`.

For mapped CQTest references, the generator now clones the reference class skeleton, keeps helper code and the selected `TEST_METHOD`, removes unrelated methods, and renames the generated class/method. This is still a draft until compiled and executed, but it is no longer a placeholder-only assertion scaffold.

When no mapped method provides complete semantic coverage, `llm_cqtest_generator.py` can generate a new CQTest candidate from an approved TestSpec. It validates requirement IDs, API bindings, includes, counts, code-level semantics, forbidden behaviors, and trace markers before producing a patch. APIs must come from public callable methods in source retrieval or `config/test_api_catalog.json`; protected/private functions remain retrieval evidence only. Candidate validation aggregates independent failures into one repair request and rejects member calls omitted from bindings unless they are grounded by a reference or declared locally.

## Phase 3 Execution Planning Note

`LyraTestAgent/tools/execution_plan.py` classifies generated CQTests before execution. A CQTest that uses `EAutomationTestFlags::ClientContext` and has network/client/server/packaged evidence is classified as:

- `mode=client_server`
- `required_runner=packaged_client_server`
- `can_run_with_editor_cmd=false`

For this class, `ue_test_runner.py --execute` does not launch a single `UnrealEditor-Cmd` process. It either executes the packaged runner or, when explicitly requested by the caller, reports `status=requires_runner` with a runner plan. Single-process editor/game execution can discover these tests, but it cannot supply the server/client session required by packaged network CQTests, so treating that failure as a generated-test failure would be misleading.

## Phase 4 Packaged Runner Note

`LyraTestAgent/tools/packaged_client_server_runner.py` now provides the first dedicated packaged client/server runner.

It generates a BuildGraph script that:

- compiles `LyraGame`, `LyraClient`, and `LyraServer`;
- cooks shared client/server content;
- stages client and server builds separately;
- runs `AutomationPlatform.TargetAutomationWithProfiler`;
- passes `CustomModuleRoles=LyraClient:Client+LyraServer:Server` so Gauntlet can classify Lyra's target names correctly;
- writes a structured `run_summary` containing launched roles, artifact location, final result, and key launch/runtime errors.

`run_mvp.py --execute-test` now executes this runner automatically. Use `--plan-required-runner-only` to stop after generating the runner plan.

## TestSpec Planning Architecture

The old hard-coded behavior profile approach is intentionally retired. Natural-language requests can describe arbitrary action sequences such as “跳五下” or “蹲着往前走一边开火”. The planner flow is:

1. `context_builder.py` compacts similar platform cases, CQTest implementation evidence, related Lyra symbols, and generation rules.
2. `intent_planner.py` sends that context to an OpenAI-compatible LLM and requires strict TestSpec JSON.
3. `testspec_generator.py` validates required fields, source dependencies, request alignment, and known semantic traps such as “开火” being incorrectly expanded into “生命值下降”.
4. Human-in-the-loop review remains mandatory before C++ patch generation.

If no LLM is configured, a limited local planner exists only for compatibility and should not be treated as the main agent intelligence.

## First Supported Test Types

- Component
- Health / Damage
- GameplayAbility / GameplayTag
- Weapon / Inventory

## Explicit Non-Goals For Phase 1

- No Blueprint asset generation.
- No `.uasset` or `.umap` generation.
- No broad multi-agent orchestration.
- No Android device execution until Editor Automation is stable.
- No modification of Lyra business source to make generated tests pass.
