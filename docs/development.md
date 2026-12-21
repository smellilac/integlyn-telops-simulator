# Development and delivery

## Codex harness

Use native PowerShell 7 and Codex CLI on Windows. The canonical checkout stays on
`main`.

| Environment | Canonical checkout |
| --- | --- |
| Windows | `C:\Users\dmitrii\Projects\integlyn-telops-simulator` |
| Ubuntu/WSL | `/mnt/c/Users/dmitrii/Projects/integlyn-telops-simulator` |

Use Git 2.48 or later with relative worktree support, Python 3.12 or later,
a Codex CLI supporting `command_windows`, and GitHub CLI for delivery.
Authenticate Git and `gh` with their configured credential tools in the
environment handling delivery. Tools and sign-in state can differ between
Windows and WSL. Run the environment audit from the checkout.

```powershell
py -3 -I -B .codex/hooks/environment.py --delivery
```

Use `python.exe` if it provides Python 3.12+, or
`uv run --offline --no-python-downloads --no-project --python '>=3.12' python`
with an existing interpreter. Use `python3` on Ubuntu. Omit `--delivery` for a
toolchain-only audit.

Review the tracked project changes and trust the project and its updated
hooks in Codex using `/hooks` before autonomous work. Open a session with the
reviewed hook definitions loaded. Hooks execute trusted scripts in canonical
main and verify the actual command worktree. The Windows command shim invokes PowerShell 7
and an installed interpreter discovered through `py`, `python`, or `uv`.
Use literal commands, the shell tool's workdir field, and `apply_patch` for
edits. Run complex PowerShell through reviewed Harness entry points. If a
hook cannot guard an operation, resolve the reported blocker before proceeding.

For Windows diagnostics, use literal pipelines such as
`Get-Command pwsh.exe,python.exe | Select-Object Name,Source | Format-Table`.
The hook also accepts Sort-Object, Measure-Object, Where-Object with literal
arguments, Format-List, Out-String and ConvertTo-Json as filters. Only filters
may follow a filter. For standalone diagnostics use `$PSVersionTable`,
`$PSVersionTable.PSVersion`, `$PWD.Path`, `$env:PATH` or `$PSHOME`.
Keep commands that need script blocks, computed paths, assignments or
redirection in reviewed scripts. A hook denial now includes the rejected
category without reproducing command arguments.

If a tool runs on the host but fails in the Windows sandbox, compare
`Get-Command` results in both environments. Check that the sandbox can
read and execute the installed tool directories. Store aliases may be
unavailable there. Use an approved accessible PowerShell 7 installation
and Python 3.12+ with explicit paths, keeping the sandbox enabled.
The project enables hooks and uses workspace-write with on-request approval.
See [security](security.md) for managed protections and credential isolation.
The Windows shim uses system Windows PowerShell to resolve PowerShell 7
from absolute PATH entries and forwards the event to the reviewed adapter.
Windows Bash wrappers accept only a standalone literal bash or bash.exe
with -c or -lc and one exact command in adapter.py BASH_CHECKS, such as
`bash -lc 'git status --short'`. Use native PowerShell for synchronization,
Git writes and publication. Linux retains its direct Bash guard.

For error 9009 or launcher failures, verify Codex has loaded the Windows hook
override, PowerShell 7 can run the reviewed project scripts under the
effective script policy, and Python 3.12+ is accessible to the Codex process.
If PowerShell policy is managed, have the policy owner authorize the scripts
through the existing policy. Use Codex approval for protected Git writes,
reviewed Harness changes, and network operations. See the [Codex hook guide](https://learn.chatgpt.com/docs/hooks).

## Worktree setup and recovery

Follow [Stage 0](feature-workflow.md#stage-0-synchronize-and-prepare-the-worktree).
New worktrees use `Projects/.telops-worktrees/integlyn-telops-simulator/<branch>`
with slashes in the branch encoded as `%2f`. Git stores relative links so
Windows and WSL can open the same worktree. The Git extension requires
compatible versions in every environment sharing this checkout.

During maintenance bootstrap, first use the trusted synchronization script
from the published SIM-000 revision when the local `main` predates the
Harness. Read and verify the published source and repository configuration
before invoking it. For a platform migration where the published worktree
wrapper cannot place the new worktree correctly, run the mandatory sync
preflight and use its verified SHA with approved Git worktree creation.
Record and check the returned worktree and branch.

For a legacy worktree, inspect `git worktree list --porcelain` in both
environments. From the environment that can open the tree, inventory tracked,
staged, untracked and ignored data, branch refs, and reflogs. Close its sessions
and stop its owned processes before any repair. If its files and registration
are identifiable and preserved, use supported `git worktree repair --relative-paths <worktree>`
from the environment that can still resolve the links. When relocating an
eligible tree, use supported Git worktree move and then verify the links.
Verify root, branch, HEAD, status, and both links with native Git and WSL Git.
Use `git ls-files --eol` to diagnose legacy CRLF differences before interpreting
a cross-platform status as a source edit. [Git worktree documentation](https://git-scm.com/docs/git-worktree)

If the directory is missing, preserve the registration, index, reflog,
branch, and commit evidence. Search the originating environment and backups
first. A missing worktree can have recoverable staged objects even when the
branch was published. Use manual recovery only after the owner confirms the
tree is inactive and available work has been secured.

## Build and verification

Run the following from the feature worktree. Use `python3` instead of `py -3`
in Ubuntu/WSL.

```powershell
py -3 -I -B .codex/hooks/check_suites.py
py -3 -I -B .codex/hooks/verify.py
```

Automatic GitHub Actions runs are temporarily suspended because the usage
quota is exhausted. Keep running both local gates above and follow the
[delivery workflow](feature-workflow.md) for committed verification.
The only workflow, `engineering-harness` (`.github/workflows/harness.yml`),
remains available through Actions → engineering-harness → Run workflow once
the change reaches `main`. It runs both gates on Ubuntu and the Harness,
build, format and unit checks on Windows.

When quota is available, restore the original automatic events by adding
these lines under `on:` alongside `workflow_dispatch:` and remove this
suspension notice.

```yaml
  pull_request:
  push:
    branches: [main]
```

Docker tests require Linux containers. In a linked worktree with
`%2f` in its path MSBuild can decode the path incorrectly. Use
`py -3 -I -B scripts/check.py` for the same application gate in a fresh source
export. Publication always verifies its own exact commit export.
With a .NET scaffold,
the application gate performs locked restore, builds projects, runs unit and
Docker-dependent tests, and checks `dotnet format --verify-no-changes`.
It supports VSTest and Microsoft.Testing.Platform. Use a single root solution
containing production and test projects. Commit lock files and provision the
repository-pinned SDK in CI when the scaffold lands. Run scoped C# whitespace
formatting with `py -3 -I -B .codex/hooks/format.py path/to/File.cs`.

Use native .NET, EF tools from the eventual repository manifest, and Docker
Desktop with Linux containers on Windows. The application gate checks engine
availability before the integration project launches an isolated Compose
stack. It streams synthetic files to stopped test containers because Docker
Desktop can deny bind mounts from temporary exports. Offline escalated
publication with `--isolated` requires Linux, Bubblewrap, and namespace support.
For checks needing package or container access, use an approved managed
environment with scoped access.

## Cleanup

From canonical main, preview one completed external worktree.

```powershell
py -3 -I -B .codex/hooks/cleanup.py chore/example
```

Close every session, server, test and browser process using that worktree.
Use the same command with `--confirm-idle-head <preview SHA>` after verifying
it is idle. The Harness cannot enumerate sessions owned by other clients.
Cleanup rechecks verified GitHub main, registered identity, locks, Git
operations, cleanliness including ignored files, and commit ancestry. Squash
and rebase merges may need manual preservation checks. Removal uses ordinary
Git worktree removal and retains the branch.

Harness verification owns its temporary exports and removes them when the
execution exits normally. Future application checks must use disposable,
uniquely named Testcontainers or Compose projects and clean them up in the
same execution. Preview the exact project, container and volume IDs and
verify the session's ownership labels before removing leftovers. Stop only
servers and browsers started by that execution using their recorded process
handles. Treat external volumes and resources of uncertain ownership as
manual recovery cases. If verification is interrupted, check that its session has ended before
requesting approval to remove the worktree Git directory’s empty
`codex-publication-verification.lockdir`. See [the runbook](simulator.md)
for Compose and fixture ownership.
