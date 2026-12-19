"""Bridge native Codex lifecycle events to the shared simulator hook code."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from publication import ROOT, git, snapshot, verified_snapshot
from sync_main import remote_identity

import guard

READ_ONLY_AGENTS = {"requirements-analyst", "telops-simulator-reviewer", "dotnet-code-reviewer", "security-reviewer"}
PATCH_HEADER = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")


def patch_files(patch):
    """Yield every affected path and its added lines, including a move's target."""
    if not isinstance(patch, str):
        raise ValueError("missing patch text")
    path = None
    content = []
    for line in patch.splitlines():
        match = PATCH_HEADER.fullmatch(line)
        if match:
            if path is not None:
                yield path, "\n".join(content)
            path, content = match[1], []
        elif path is not None and line.startswith("+"):
            content.append(line[1:])
    if path is not None:
        yield path, "\n".join(content)
    else:
        raise ValueError("apply_patch has no recognized file headers")


def publication_policy(command):
    def decision(tokens, cwd):
        sub, _, _ = guard._git_subcommand(tokens) or (None, None, None)
        gh_args = (guard._positionals(tokens[1:], guard.GH_VALUE_OPTS)
                   if tokens[0] == "gh" else [])
        if gh_args[:1] == ["api"] or gh_args[:2] in (
            ["pr", "create"], ["pr", "new"], ["pr", "edit"], ["pr", "ready"], ["release", "create"], ["workflow", "run"]
        ):
            return "deny", "Use the canonical publication entry point for GitHub PR creation."
        if sub != "push":
            return None

        verified = verified_snapshot(cwd)
        if not verified:
            return "deny", "Run publication verification for the current clean feature commit."
        branch = verified["branch"]
        expected = ["git", "push", "origin", f"{verified['head']}:refs/heads/{branch}"]
        if shlex.split(command) != expected:
            return "deny", "Push the verified SHA via a standalone command as documented in the Codex profile."
        cfg = json.loads((ROOT / ".codex/repository.json").read_text())
        urls = git(cwd, "remote", "get-url", "--push", "--all", "origin").splitlines()
        if [remote_identity(url) for url in urls] != [remote_identity(cfg["remote"]["url"])]:
            return "deny", "origin must publish to the configured simulator repository."
        if snapshot(cwd) != verified:
            return "deny", "The feature tree changed during publication validation."
        return None

    return decision


def block(reason):
    print(reason, file=sys.stderr)
    return 2


def main():
    data = json.load(sys.stdin)
    event = data["hook_event_name"]
    tool = data.get("tool_name")
    tool_input = data.get("tool_input", {})
    cwd = data["cwd"]
    if event == "PreToolUse":
        if tool.startswith("mcp__"):
            method = tool.split("__")[-1]
            if method.startswith(("get_", "list_", "search_")) or method == "pull_request_read":
                return 0
            return block("Perform GitHub publication in the shell through the repository guard.")
        os.environ["TELOPS_PROJECT_DIR"] = str(ROOT)
        command = tool_input.get("command") or tool_input.get("patch")
        if tool == "Bash":
            cwd = os.path.abspath(os.path.join(cwd, tool_input.get("workdir") or "."))
            guard.shell_policy = publication_policy(command)
            result = guard.bash_decision(command, cwd)
        else:
            result = guard._strongest([
                ("deny", "Keep credential files outside assistant edits.") if guard._is_secret_path(path, cwd)
                else guard.file_decision("Write", {"file_path": path, "content": added}, cwd)
                for path, added in patch_files(command)
            ])
        if result:
            kind, reason = result
            prefix = "Requires explicit human handling: " if kind == "ask" else "Repository guard: "
            return block(prefix + reason)
    elif event == "PostToolUse":
        if any(path.endswith(".cs") for path, _ in patch_files(tool_input.get("command") or tool_input.get("patch"))):
            print(json.dumps({"systemMessage": "Apply the scoped C# whitespace formatter in the sandbox."}))
    elif event in {"Stop", "SubagentStop"}:
        if event == "SubagentStop" and data.get("agent_type") in READ_ONLY_AGENTS:
            return 0
        top = Path(git(cwd, "rev-parse", "--show-toplevel"))
        if top != ROOT and not verified_snapshot(top):
            print(json.dumps({"systemMessage": "Run the explicit simulator checks before publication and report any failures or blockers."}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        sys.exit(block("Simulator hook could not validate the tool input or repository state."))
