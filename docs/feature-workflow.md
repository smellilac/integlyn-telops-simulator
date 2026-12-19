# Unified feature workflow

## Stage 0. Synchronize and prepare the worktree

From the canonical checkout, use its trusted preflight with the intended branch.
For a resumed feature, pass the same branch name.

On Windows PowerShell, run `py -3 -I -B .codex/hooks/worktree.py <feature-branch>`
with the actual branch name. Use `python3` in Ubuntu/WSL. Refer to
[Development](development.md) for other supported Python launchers.

Codex approval covers the network query and any required protected Git writes.
The command checks the configured checkout, origin, canonical cleanliness,
in-progress operations, and remote main. It fetches and fast-forwards canonical
main when safe and compares the resulting full SHA with GitHub. It creates a new
branch at that SHA, reuses a registered worktree after validating its identity,
or attaches an existing local branch with no registered worktree. It prints
the path and merge base. For a read-only check, run
`python3 -I -B .codex/hooks/sync_main.py --check`.

An unavailable remote, dirty canonical checkout, local-only canonical commits,
diverged main, stale worktree registration, or occupied destination blocks the
workflow. Preserve existing files and Git state. An outdated feature needs the
owner's explicit choice to update its base or continue with
`--allow-outdated-base`. The command never prunes or resets worktrees. Run the
preflight from canonical main again to recover a local branch after ordinary
worktree removal.

In an idle Codex CLI session, use `/cd <returned directory>` when available
and check `/pwd`. Continue there when the client retargets the hook context
and sandbox write root. Verify `git rev-parse --show-toplevel`
and `git branch --show-current` there before writing. If the current session is
bound to canonical main, run `codex -C "<returned directory>"`. A tool's workdir
moves that tool call only. Carry the task brief, returned branch and directory,
verified main SHA, and feature merge base into the continuation.
[Codex CLI directory switching](https://learn.chatgpt.com/docs/developer-commands?surface=cli#change-directories-with-cd)

## Stages 1–3. Understand, classify, and scope

Read the task and affected simulator surfaces. Classify by behavioral impact.

| Classification | Simulator examples |
| --- | --- |
| TECHNICAL | Harness, refactoring, build configuration, test hygiene |
| BUSINESS | A scenario changes the operational behavior represented by the simulator |
| MIXED | An integration or scenario changes modeled behavior and implementation |

For BUSINESS or MIXED work, identify the approved requirements and pin any shared
contract source to a revision. Delegate gaps or conflicting sources to the
requirements analyst and surface unresolved decisions to the owner. Establish
acceptance criteria and agree scope before changing behavior.

## Stage 4. Implement

Work within the task and feature worktree. Keep fixtures synthetic, preserve
deterministic behavior where a scenario promises repeatability, and keep remote
side effects explicit. Use the scoped formatter after editing C# files. Record
tests, documentation changes, and acceptance evidence relevant to the task.

## Stage 5. Review

Delegate the diff to the independent `telops-simulator-reviewer` first. Wait for
its verdict, then delegate to `dotnet-code-reviewer`. Delegate to
`security-reviewer` when the diff affects trust boundaries, external input,
permissions, secret handling, publication, or connectivity. Reviewers operate
read-only and return findings with severity and evidence. Resolve confirmed
findings and rerun affected reviews. Report unavailable required review as a
publication blocker.

## Stage 6. Verify

Run [applicable checks](development.md#build-and-verification), inspect the diff
and staged files, and commit only the reviewed scope. From the clean feature
worktree, verify the committed SHA with the trusted canonical script.

```sh
python3 -I -B "$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/.codex/hooks/publication.py" <recorded-merge-base>
```

On Windows PowerShell, pass the literal path to the trusted publisher.

```powershell
py -3 -I -B C:/Users/dmitrii/Projects/integlyn-telops-simulator/.codex/hooks/publication.py <recorded-merge-base>
```

Use the managed sandbox for candidate code execution. For escalated receipt
writes, use offline Bubblewrap on Ubuntu/WSL via `--isolated` or an approved
managed environment that confines the candidate code while permitting the
receipt write.
See [Development](development.md) for gates that need package or container access. A blocked or failed required check blocks
publication. Report absent application checks as **NOT APPLICABLE**.

## Stage 7. Publish

Push the verified SHA via this standalone command from the feature worktree.

```sh
git push origin <verified-sha>:refs/heads/<feature-branch>
```

Look for an existing PR. If none exists, prepare the PR body in a temporary file
and run the trusted publisher.

```sh
python3 -I -B "$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/.codex/hooks/publication.py" --open-pr --title "<title>" --body-file "<temporary-file>"
```

On Windows PowerShell, use the literal canonical path and substitute the
title and temporary file path.

```powershell
py -3 -I -B C:/Users/dmitrii/Projects/integlyn-telops-simulator/.codex/hooks/publication.py --open-pr --title "<title>" --body-file "<temporary-file>"
```

Verify that the PR is open, ready for review, targets `main`, and has the
verified SHA. If delivery fails after PR creation, look it up before retrying.
Report the PR, commit, test outcomes, and outstanding blockers. The owner
decides when to merge.
