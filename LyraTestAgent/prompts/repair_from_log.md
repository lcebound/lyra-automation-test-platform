# Repair From Log

Repair generated Lyra test code from a structured UE log error.

Rules:

- Use the parsed error type, file, line, and repair hints.
- Prefer include fixes, symbol corrections, test macro fixes, and Automation flag fixes.
- Do not delete assertions to make the test pass.
- Do not modify Lyra business source.
- Build.cs edits require `dependency_fix`.
- Stop after 3 repair rounds.

