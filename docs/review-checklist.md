# Review checklist

- Confirm the diff matches the task, repository boundaries, and pinned source
  requirements where applicable.
- Check scenario inputs, time and randomness control, expected behavior, and
  failure reporting when simulator behavior changes.
- Check realistic test coverage, contract changes, C# quality, and repeatability.
- For harness changes, check dirty and diverged checkout handling, branch and
  worktree recovery, permission boundaries, and exact-commit delivery evidence.
- For security-relevant changes, check synthetic data, credential handling,
  outbound destinations, isolation, and fail-closed paths.

Each reviewer reports actionable findings with severity, location, impact, and
remediation, then gives `APPROVED` or `CHANGES_REQUESTED` with evidence limits.
