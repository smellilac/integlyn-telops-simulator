# Development and delivery

## Codex setup

Use WSL, Git, Python 3.12 or later, and authenticated Git and GitHub CLI access
to `smellilac/integlyn-telops-simulator`. The canonical checkout is
`/mnt/c/Users/dmitrii/Projects/integlyn-telops-simulator` and stays on `main`.
Tracked project settings, hooks, rules, and reviewers live in `.codex/`.
Project hooks run the implementation from the canonical checkout. Trust the
reviewed project configuration and approve its hooks in Codex before autonomous
use. Start a new feature session after changing the trusted harness so Codex
loads the intended definitions.

Hook or sandbox approval can require separate owner interaction. Request it
through Codex for network access, Git metadata writes, and changes to protected
project configuration. An approval authorizes the scoped operation. Keep
canonical files and project protections in place.

## Build and verification

Run the harness regression suite from the feature worktree.

```sh
python3 -I -B .codex/hooks/check_suites.py
```

Run the application gate independently with
`python3 -I -B .codex/hooks/verify.py`. With a .NET scaffold it selects a
single root solution or a lone C# project, restores in locked mode, builds each project,
runs discovered test projects, and verifies formatting with `dotnet format
--verify-no-changes`. Use a root solution containing every production and test
project and commit package lock files for the scaffold. Declare test frameworks
or `IsTestProject` in each test project. The gate supports VSTest and the
Microsoft.Testing.Platform setting in `global.json`. Testcontainers projects
require a disposable Docker environment. A missing Docker engine blocks that
phase. Without a scaffold, all application phases are **NOT APPLICABLE**.

For scoped C# whitespace fixes, call
`python3 -I -B .codex/hooks/format.py path/to/File.cs`. Review the diff before
committing. The publication check runs against an isolated export with a minimal
child environment. The offline `--isolated` mode requires Bubblewrap and Linux
namespace support. It provides no package network or Docker access. For checks
that need those services, use an approved managed sandbox with narrowly scoped
Git receipt access, authorized feeds, and disposable container infrastructure. [Microsoft .NET formatting documentation](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-format)

GitHub Actions runs the harness regression suite and the application gate for
PRs and pushes to main with read-only repository permissions. Provision the
repository-pinned SDK in CI when the scaffold lands.
