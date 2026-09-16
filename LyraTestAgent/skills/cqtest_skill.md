# CQTest Skill

Use this when generating Lyra C++ tests.

Rules:

- Prefer existing CQTest patterns from `indexes/existing_tests.jsonl`.
- Generate a TestSpec before code.
- Keep Arrange / Act / Assert explicit.
- Include meaningful assertions.
- Do not generate tests that only log and return success.
- Do not modify Lyra business source.

