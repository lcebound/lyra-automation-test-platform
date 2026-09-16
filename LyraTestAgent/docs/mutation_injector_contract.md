# Mutation Injector Contract

The test-generation agent does not edit Lyra business code to create faults. A project-specific adapter is injected into `AgentOrchestrator(mutation_injector=...)` and implements two operations:

```python
class MutationInjector:
    def apply(self, profile: dict, context: dict):
        """Activate exactly one fault and return an opaque restoration token."""

    def restore(self, token, context: dict) -> None:
        """Fully restore the original implementation, even after a failed test run."""
```

`profile` contains `id`, `semantic_key`, `description`, and the targeted `requirement_ids`. `context` contains the agent task id, isolated workspace metadata, and the approved TestSpec. The adapter may call an existing console-variable, patch, runtime-hook or external fault-injection mechanism, but must keep the mutation inside the isolated execution workspace/process.

The orchestrator always calls `restore` in a `finally` path. A profile passes only when the mutated run fails and the restored run passes. Apply, test, restore, or recovery errors fail the profile and are retained in the execution artifact. The injector should therefore be deterministic, single-fault, idempotently restorable, and safe to call once per profile.

The platform application currently creates `AgentOrchestrator` without an injector, so mutation remains `planned` until the existing project-specific injector is adapted and passed from `backend/app/main.py`. This is intentional: silently substituting the performance bottleneck injector would mix two different fault domains.
