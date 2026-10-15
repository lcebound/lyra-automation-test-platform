# LyraTestAgent

LyraTestAgent is a strict workflow for generating Unreal Lyra C++ CQTests from natural-language test requests. It favors grounded drafts, explicit execution plans, PatchGuard, Unreal build/test feedback, and final reports over pretending a generated test is ready.

See [docs/generation_architecture.md](docs/generation_architecture.md) for the generation states, evidence model, validation loop, and runtime boundaries.

## Current Flow

1. Read platform test cases and mapped CQTest implementations from indexes.
2. Retrieve similar platform cases and related Lyra symbols.
3. Build a compact context package for the planner, then re-run source retrieval for each planned requirement and any human-reviewed edits.
4. Generate and locally validate a structured TestSpec, including explicit forbidden behaviors.
5. Normalize standard and project-specific CQTest macros into TestIR, and score references for placeholders, assertions, fixture metadata, and structural reuse.
6. Build an ImplementationSpec that binds every Arrange / Act / Assert requirement to grounded APIs and one or more CQTest method fragments.
7. Clone a single complete reference directly, or compose multiple grounded references through the constrained generator; emit requirement-to-code trace markers.
8. Run PatchGuard and the semantic trace gate.
9. For real execution, create an isolated Git worktree and apply the patch there.
10. Build `ShooterTestsRuntime`, run Automation discovery, then execute and require explicit UE log success.
11. Optionally run up to three strict repair/rebuild/retest rounds and write Markdown plus JSON reports.

## Build Indexes

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest" --build-indexes
```

The index split is intentional:

- `indexes/platform_test_cases.jsonl`: database/platform test cases, used as the main similar-test retrieval source.
- `indexes/cqtest_implementations.jsonl`: ShooterTestsRuntime CQTest code references.
- `indexes/execution_controllers.jsonl`: Lyra execution controller references, not primary similar-test examples.
- `indexes/cqtest_methods.jsonl`: method-level TestIR, semantic terms, owning fixture/setup, and reference-quality signals for hybrid retrieval.

Reference volume is not treated as the main readiness signal. A small set of structurally reusable tests with real state assertions is more useful than many placeholders or macro bodies that cannot be safely cloned. Placeholder methods are excluded from retrieval; custom actor-animation macros remain available as grounded behavioral fragments, but are not misrepresented as standalone cloneable test classes.

Composite requests use semantic-coverage selection: retrieval reserves reference slots for distinct requested behaviors before filling the remaining slots by similarity score. Constrained LLM generation is a bounded validation loop (two attempts by default, configurable up to three). A failed candidate is returned to the model with all independently detected validation errors from that attempt, while API/include allow-lists, assertions, requirement traces, and forbidden-behavior checks remain unchanged. Attempt counts and structured per-stage diagnostics are recorded in the implementation plan. Indexed protected/private methods are retained for search but excluded from callable APIs, and unbound `->Method()` calls are rejected even when the model omits them from its bindings.

Similar tests are optional evidence, not a planning prerequisite. When no reliable mapped implementation is retrieved but source symbols are available, the planner records `evidence_mode=source_only`; the implementation must then use constrained synthesis and pass the same PatchGuard, compile, discovery, and execution gates.

The symbol index is versioned and freshness-checked at task start. A schema change or a newer Lyra header triggers an atomic rebuild of the symbol and module-dependency indexes, so parser fixes do not depend on a manual rebuild or expose partially written JSONL files to concurrent readers.

Run the offline grounding regression suite without calling an LLM or modifying Lyra source:

```powershell
python -m LyraTestAgent.tools.grounding_evaluator
```

## Generate Only

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest"
```

This writes a patch and report without running Unreal.

To use the LLM planner from the CLI:

```powershell
python LyraTestAgent/run_mvp.py "生成一个 Lyra 跳五下的 CQTest" --llm-provider qwen --llm-model qwen-plus --llm-base-url https://dashscope.aliyuncs.com/compatible-mode/v1 --llm-api-key $env:DASHSCOPE_API_KEY
```

The frontend passes the same OpenAI-compatible configuration from the “配置 Key / 模型” panel. If no LLM is configured, only a limited local planner is used for compatibility; complex requirements should use the LLM path.

## Execute

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest" --execute-build --execute-test
```

For client/server packaged CQTests, `--execute-test` automatically uses the `packaged_client_server` runner. To inspect the runner plan without launching it:

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest" --execute-test --plan-required-runner-only
```

## Repair

Up to three strict repair/rebuild/retest rounds are supported for:

- `MissingInclude`
- `UnknownType`
- `TestNotDiscovered`

Run repair from a specific log:

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest" --repair-log LyraTestAgent/generated/logs/example.log
```

Run repair after an executed failure:

```powershell
python LyraTestAgent/run_mvp.py "生成一个武器开火造成伤害的 CQTest" --execute-build --execute-test --repair-on-failure
```

Unsupported compile, link, runtime, and flaky gameplay failures are diagnosed and reported, not guessed into code changes.

## Outputs

- Patch draft: `LyraTestAgent/generated/patches/*.patch`
- Repaired patch draft: `LyraTestAgent/generated/patches/*.repaired.patch`
- Markdown report: `LyraTestAgent/generated/reports/*.md`
- Structured payload: `LyraTestAgent/generated/reports/*.json`
- Optional logs: `LyraTestAgent/generated/logs/*.log`

Generated C++ is not considered ready until PatchGuard passes, Lyra builds, the Automation Test is discovered, and the test executes successfully.

Real validation never applies generated code to the configured source working tree. `execution_workspace_root` points to short-path Git worktrees. Before checkout, the runner measures tracked files and checks that enough free space remains for the configured build reserve. Build-only validation compiles the generated target module. For discovery and execution, the runner stages only `UnrealEditor.modules` manifests and their listed DLLs from the source project when their BuildId matches the configured Engine, then compiles the target module with `-NoEngineChanges`. This UnrealBuildTool flag rejects a build that would replace existing Engine files. The runner does not copy PDB files, `Intermediate`, `Saved`, or packaged builds, and it does not run a full `LyraEditor` build by default. The workspace manifest records file hashes, BuildId, Git revision, and whether tracked source files were dirty. Runtime success is still required before reporting a test as verified. These staged binaries are a dependency cache from the source project, so this is an isolated worktree with a shared Engine and cached project dependencies, not a hermetic build.

`execution_disk_reserve_gib` reserves free space after the tracked checkout estimate; `execution_max_worktree_gib` caps the estimated checkout size. `execution_reuse_editor_baseline` enables the staged Editor binaries. A missing binary or mismatched Engine BuildId stops preparation; regenerate a compatible baseline before retrying. `execution_keep_completed` controls how many completed worktrees the API retains; the default is five. The standalone runner also keeps five by default. Active and unfinished worktrees are not removed by this retention rule.

When no existing method completely covers the approved TestSpec and an LLM is configured, the agent can request a new ImplementationSpec and complete CQTest file. This path is not trusted by default: bindings must use indexed or curated APIs from `config/test_api_catalog.json`, includes must be allow-listed, every requirement needs a trace marker, counts and semantic actions are checked against executable code rather than comments, and the result still goes through PatchGuard and isolated compilation.
