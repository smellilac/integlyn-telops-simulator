"""Synchronize canonical main and create or recover one feature worktree."""
import argparse
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sync_main import Blocked, ConfigError, Git, format_report, load_config, run_preflight, same_path


def prepare(cfg, cwd, branch, allow_outdated_base=False):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]*", branch) or branch in {"main", "master", cfg["base"]}:
        raise Blocked("use a lowercase feature branch name")

    canonical = Path(cfg["canonical"])
    if not same_path(cwd, canonical):
        raise Blocked(f"run worktree setup from the canonical checkout: {canonical}")
    report = run_preflight(cfg, cwd, detect_feature=False)
    if report["result"] != "PASS":
        raise Blocked(format_report(report))

    git = Git(canonical, [])
    ref = f"refs/heads/{branch}"
    if git.out("check-ref-format", ref) is None:
        raise Blocked("invalid feature branch name")
    code, _, error = git.run("show-ref", "--verify", "--quiet", ref)
    if code not in {0, 1}:
        raise Blocked(f"cannot inspect the feature branch ({error})")
    existing = code == 0
    if existing:
        report = run_preflight(cfg, cwd, mode="check", feature=branch,
                               allow_outdated_base=allow_outdated_base)
        if report["result"] != "PASS":
            raise Blocked(format_report(report))
        registered = report["feature"]["worktree"]
        if registered:
            tree = Path(registered)
            linked = Git(tree, [])
            if (not tree.is_dir() or not same_path(linked.out("rev-parse", "--show-toplevel"), tree)
                    or linked.out("symbolic-ref", "HEAD") != ref
                    or not same_path(linked.out("rev-parse", "--path-format=absolute", "--git-common-dir"),
                                     git.out("rev-parse", "--path-format=absolute", "--git-common-dir"))):
                raise Blocked("registered worktree is missing or inconsistent. Preserve it and ask the owner to repair it.")
            return report, tree, "reused"

    parent = canonical.parent / ".telops-worktrees" / canonical.name
    tree = parent / branch.replace("/", "%2f")
    if parent.resolve() != parent or tree.exists() or tree.is_symlink():
        raise Blocked(f"worktree destination is occupied or linked ({tree})")
    if existing:
        args = [str(tree), branch]
    else:
        args = ["--no-track", "-b", branch, str(tree), report["github_main"]]
    code, _, error = git.run("worktree", "add", "--relative-paths", *args)
    if code:
        raise Blocked(f"worktree creation failed ({error}). Git 2.48+ with relative worktree "
                      "support is required. Inspect Git's worktree list before retrying.")
    linked = Git(tree, [])
    if (not same_path(linked.out("rev-parse", "--show-toplevel"), tree)
            or linked.out("symbolic-ref", "HEAD") != ref
            or not same_path(linked.out("rev-parse", "--path-format=absolute", "--git-common-dir"),
                             canonical / ".git")):
        raise Blocked(f"worktree creation could not be verified: {tree}. Inspect it before retrying.")
    return report, tree, "recovered" if existing else "created"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch")
    parser.add_argument("--allow-outdated-base", action="store_true", help="requires the owner's explicit decision")
    args = parser.parse_args()
    try:
        report, tree, action = prepare(load_config(), os.getcwd(), args.branch, args.allow_outdated_base)
    except (Blocked, ConfigError, OSError) as exc:
        print(f"Worktree BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(format_report(report))
    print(f"Worktree {action}: {tree}")
    print(f"Feature merge base: {report['feature']['merge_base'] if report['feature'] else report['github_main']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
