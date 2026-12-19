# Integlyn TelOps Simulator

This repository owns simulator tooling for TelOps development and testing. Model
external interactions with synthetic inputs and reproducible scenarios. Treat
approved interfaces as the source for integration behavior. Customer systems and
TelOps services retain ownership of operational facts and production policy.

SIM-000 established the engineering harness. SIM-001 owns the first application
scaffold and its behavior. Develop with native Windows Codex CLI and PowerShell.
Ubuntu/WSL and Linux CI are supported.

Use `$feature <task brief>` for changes. Keep the canonical checkout on `main`
and implement in the feature worktree returned by the preflight. Use the
configured sandbox and request Codex approval for protected writes and network
operations. Keep credential values and real customer records out of the repo,
logs, fixtures, and PRs.

- [Feature workflow](docs/feature-workflow.md) covers planning, worktree setup,
  ordered reviews, verification, and publication.
- [Development](docs/development.md) covers Codex setup and application gates.
- [Architecture](docs/architecture.md) covers simulator responsibilities.
- [Security](docs/security.md) covers trust boundaries and approvals.
- [Review checklist](docs/review-checklist.md) defines review evidence.
