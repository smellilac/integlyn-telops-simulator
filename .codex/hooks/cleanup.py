"""Preview or remove one clean, merged, explicitly idle Harness worktree."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from publication import receipt_path
from sync_main import Blocked, ConfigError, Git, IN_PROGRESS, load_config, parse_worktrees, run_preflight, same_path


def cleanup(cfg, cwd, branch, idle_head=None):
    canonical = Path(cfg["canonical"])
    if not same_path(cwd, canonical) or branch == cfg["base"]:
        raise Blocked("run cleanup from canonical main and name one completed feature branch")
    report = run_preflight(cfg, cwd, mode="check", detect_feature=False)
    if report["result"] != "PASS":
        raise Blocked("; ".join(report["reasons"]))
    git = Git(canonical, [])
    listing = git.out("worktree", "list", "--porcelain", "-z")
    matches = [tree for tree in parse_worktrees(listing or "") if tree["branch"] == branch]
    if len(matches) != 1:
        raise Blocked("expected one registered worktree for this branch")
    entry = matches[0]
    target = canonical.parent / ".telops-worktrees" / canonical.name / branch.replace("/", "%2f")
    if target.resolve() != target or not same_path(target, entry["path"]) or not target.is_dir():
        raise Blocked("cleanup only removes linked worktrees in the Harness worktree directory")
    if entry.get("locked") or entry.get("prunable"):
        raise Blocked("worktree is locked or its registration needs recovery")
    linked = Git(target, [])
    admin = linked.out("rev-parse", "--absolute-git-dir")
    if (not admin or not same_path(linked.out("rev-parse", "--show-toplevel"), target)
            or not same_path(linked.out("rev-parse", "--path-format=absolute", "--git-common-dir"),
                             canonical / ".git")
            or linked.out("symbolic-ref", "HEAD") != f"refs/heads/{branch}"):
        raise Blocked("worktree identity could not be verified")
    if receipt_path(target).with_suffix(".lockdir").exists():
        raise Blocked("publication verification is active or interrupted")
    if any((Path(admin) / operation).exists() for operation in IN_PROGRESS):
        raise Blocked("a Git operation is in progress")
    if linked.out("status", "--porcelain", "--untracked-files=all", "--ignored") != "":
        raise Blocked("worktree contains tracked changes, untracked data, or ignored files")
    head = linked.out("rev-parse", "HEAD")
    if not head or head != entry["head"] or git.run("merge-base", "--is-ancestor", head, report["github_main"])[0]:
        raise Blocked("the worktree HEAD is not reachable from verified GitHub main")
    if idle_head is None:
        print(f"PREVIEW {target} at {head}. Close its sessions and processes before confirming this full SHA.")
        return
    if idle_head != head:
        raise Blocked("idle confirmation does not match the currently eligible worktree HEAD")
    code, _, error = git.run("worktree", "remove", str(target))
    if code:
        raise Blocked(f"Git refused ordinary worktree removal: {error}")
    print(f"PASSED Removed {target}; feature branch {branch} remains.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch")
    parser.add_argument("--confirm-idle-head", help="full preview SHA after closing all sessions using the worktree")
    args = parser.parse_args()
    try:
        cleanup(load_config(), os.getcwd(), args.branch, args.confirm_idle_head)
    except (Blocked, ConfigError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Cleanup BLOCKED: {exc}")
