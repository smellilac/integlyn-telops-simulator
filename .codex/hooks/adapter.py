"""Bridge native Codex lifecycle events to the shared simulator hook code."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from native_tools import executable
from publication import ROOT, git, snapshot, verified_snapshot
from sync_main import ConfigError, load_config, remote_identity, same_path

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


class ShellRejected(ValueError):
    """A fixed diagnostic safe to display without echoing user input."""


def block(reason, public_reason=None):
    if os.name == "nt" and "--pre-tool-use" in sys.argv:
        message = public_reason or reason
        print(message, file=sys.stderr)
        print(json.dumps({"decision": "block", "reason": message}))
        return 0
    print(reason, file=sys.stderr)
    return 2


def project_worktree(cwd):
    config = load_config(ROOT / ".codex/repository.json")
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not same_path(common, Path(config["canonical"]) / ".git"):
        raise ShellRejected("Use a workdir in the configured simulator checkout or its worktrees.")
    return git(cwd, "rev-parse", "--show-toplevel")


def powershell_command(command):
    """Ask the PowerShell parser for literal commands, without evaluating them."""
    result = subprocess.run(
        [executable("pwsh"), "-NoProfile", "-NonInteractive", "-File",
         str(Path(__file__).with_name("parse-command.ps1"))],
        input=command, encoding="utf-8", capture_output=True, timeout=10,
    )
    if result.returncode:
        reasons = {
            10: "Use valid PowerShell without script blocks or traps.",
            11: "Use simple foreground pipelines. Use workdir instead of changing directory.",
            12: "Redirection is unsupported. Use apply_patch for edits.",
            13: "Use a literal command or a supported standalone diagnostic variable.",
            14: "Unsupported command. Use a project tool, read cmdlet or supported pipeline filter.",
            15: "Use literal arguments. Script blocks, substitutions and dynamic arguments are unsupported.",
            16: "Use filesystem paths. PowerShell provider paths can expose credentials.",
            17: "Only diagnostic filters may follow a filter. Pass literal paths to readers separately.",
        }
        raise ShellRejected("PowerShell: " + reasons.get(result.returncode, "Parser failed. Check PowerShell 7 and script policy."))
    return json.loads(result.stdout)


def main():
    data = json.load(sys.stdin)
    event = data["hook_event_name"]
    tool = data.get("tool_name")
    tool_input = data.get("tool_input", {})
    cwd = data["cwd"]
    trusted_hook = "--trusted-hook" in sys.argv
    top = project_worktree(cwd) if trusted_hook else None
    if event == "PreToolUse":
        if tool.startswith("mcp__"):
            method = tool.split("__")[-1]
            if method.startswith(("get_", "list_", "search_")) or method == "pull_request_read":
                return 0
            return block("Perform GitHub publication in the shell through the repository guard.")
        command = tool_input.get("command") or tool_input.get("patch") or tool_input.get("cmd")
        if tool in {"Bash", "PowerShell", "exec_command"}:
            cwd = os.path.abspath(os.path.join(cwd, tool_input.get("workdir") or "."))
            top = project_worktree(cwd) if trusted_hook else top
            os.environ["TELOPS_PROJECT_DIR"] = str(top or ROOT)
            if os.name == "nt":
                commands = powershell_command(command)
                normalized = " ; ".join(shlex.join(words) for words in commands)
                policy = publication_policy(normalized)
                verdicts = []
                for words in commands:
                    tokens = guard._strip_prefix(words)
                    segment = shlex.join(words)
                    verdicts.extend((policy(tokens, cwd), guard.segment_decision(tokens, segment, cwd, 0)))
                    verdicts.extend(guard.shell_effects(segment, cwd, top or ROOT, guard.find_secret(command)))
                result = guard._strongest(verdicts)
            else:
                guard.shell_policy = publication_policy(command)
                result = guard.bash_decision(command, cwd)
        else:
            os.environ["TELOPS_PROJECT_DIR"] = str(top or ROOT)
            result = guard._strongest([
                ("deny", "Keep credential files outside assistant edits.") if guard._is_secret_path(path, cwd)
                else guard.file_decision("Write", {"file_path": path, "content": added}, cwd)
                for path, added in patch_files(command)
            ])
        if result:
            kind, reason = result
            prefix = "Requires explicit human handling: " if kind == "ask" else "Repository guard: "
            # Guard messages can contain arbitrary paths and arguments. Only expose fixed guidance.
            if "credential" in reason.lower() or "secret" in reason.lower():
                guidance = "Possible credential access or secret content. Exclude sensitive data."
            elif "publication" in reason.lower() or "push" in reason.lower():
                guidance = "Use the documented verification and publication workflow."
            elif tool == "apply_patch":
                guidance = "Check protected paths, approved snapshots and worktree boundaries."
            else:
                guidance = "Restricted shell operation. Check repository rules and use a scoped command."
            return block(prefix + reason, prefix + guidance)
    elif event == "PostToolUse":
        if any(path.endswith(".cs") for path, _ in patch_files(tool_input.get("command") or tool_input.get("patch"))):
            print(json.dumps({"systemMessage": "Apply the scoped C# whitespace formatter in the sandbox."}))
    elif event in {"Stop", "SubagentStop"}:
        if event == "SubagentStop" and data.get("agent_type") in READ_ONLY_AGENTS:
            return 0
        top = Path(git(cwd, "rev-parse", "--show-toplevel"))
        if not same_path(top, ROOT) and not verified_snapshot(top):
            print(json.dumps({"systemMessage": "Run the explicit simulator checks before publication and report any failures or blockers."}))
    return 0


def entrypoint():
    try:
        return main()
    except ShellRejected as error:
        return block(str(error))
    except (ConfigError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        return block(f"Simulator hook could not validate the tool input or repository state ({type(error).__name__}). "
                     "Check the worktree and use literal shell commands.")


if __name__ == "__main__":
    sys.exit(entrypoint())
