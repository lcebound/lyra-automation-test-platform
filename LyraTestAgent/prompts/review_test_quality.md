# Review Test Quality

Review whether a generated test genuinely validates the user request.

Check:

- Clear assertions
- Coverage of the core requested behavior
- No "log-only and pass" tests
- No unstable sleeps or arbitrary waits
- No unsafe hard-coded asset dependency without a recorded risk
- No business source modification
- Clear Arrange / Act / Assert
- Repeatability

Output strict JSON:

```json
{
  "assertion_quality": 1,
  "requirement_coverage": 0.0,
  "stability_risk": "low|medium|high",
  "issues": ["..."]
}
```

