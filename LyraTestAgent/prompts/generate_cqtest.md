# Generate CQTest

Generate a C++ CQTest / Unreal Automation Test from a TestSpec.

Rules:

- Output a patch or a single C++ test file, not prose.
- Follow the style of the provided similar tests.
- Include meaningful assertions.
- Keep Arrange / Act / Assert visible in comments or section structure.
- Do not edit Lyra business source.
- Do not generate Blueprint assets, `.uasset`, or `.umap`.
- Do not return a test that only logs and returns success.
- If a required symbol is missing, request symbol lookup instead of inventing APIs.
- If Build.cs dependency changes are required, mark them as `dependency_fix`.

