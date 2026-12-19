#!/usr/bin/env python3
"""Canonical-checkout synchronization preflight (SIM-000).

Mandatory first step of the $feature workflow (.agents/skills/feature/SKILL.md,
Stage 0). Not registered as a hook; guard.py imports it for its
branch-creation gate.

    python3 -B .codex/hooks/sync_main.py [--feature <branch>] [--check] [--json]

It operates on the canonical checkout named in .codex/repository.json (the
only place the paths are defined), never on the current directory, so it works
the same from the canonical checkout and from a feature worktree.

Sequence (sync mode, the default):
  1. Load the configuration; pick the Windows or WSL path for this platform
     (both must name the same location). Never substitute another path.
  2. Verify identity: the directory exists, is the git toplevel, is the main
     working tree (not a linked worktree, not bare), and `origin` (as
     configured, as rewritten by url.*.insteadOf, and its push URLs) is the
     expected repository (HTTPS, SSH and scp-style URLs are equivalent).
  3. Classify the current directory: canonical checkout, linked worktree of it
     (its branch is the feature being resumed), or anything else (BLOCKED).
  4. Read GitHub `main` with `git ls-remote`, then fetch it into
     `refs/remotes/origin/main` (no forced ref update) and require both SHAs
     to agree.
  5. Block on: in-progress merge/rebase/cherry-pick/revert/bisect, any
     uncommitted or untracked change, detached HEAD, `main` owned by another
     worktree, local `main` ahead of or diverged from GitHub, a missing ref.
  6. Allowed changes, only in the canonical checkout: `git switch main` (clean
     tree, no other owner) and `git merge --ff-only <github sha>`.
  7. Verify HEAD == refs/heads/main == refs/remotes/origin/main == GitHub main
     (read again in sync mode) and a clean tree. Only then PASS.
  8. Feature continuation (cwd is a feature worktree, or --feature): compare
     the branch with origin/main; an outdated base is BLOCKED unless
     --allow-outdated-base is passed after an explicit human decision. It is
     reported, never rebased or merged.

--check performs steps 1-3, 4 without the fetch, 5 and 7 without changing
anything (the guard's gate). It never runs reset, clean, stash, rebase,
force operations, branch or worktree deletion. Exit codes: 0 PASS,
1 BLOCKED, 2 configuration or usage error (also BLOCKED).

TELOPS_REPOSITORY_CONFIG replaces the configuration path (hook tests).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_tools import executable

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(os.path.dirname(HERE), "repository.json")
NETWORK_TIMEOUT = 60
LOCAL_TIMEOUT = 30
IN_PROGRESS = {"MERGE_HEAD": "merge", "rebase-merge": "rebase", "rebase-apply": "rebase/am",
               "CHERRY_PICK_HEAD": "cherry-pick", "REVERT_HEAD": "revert", "BISECT_LOG": "bisect"}
AUTH_RX = re.compile(r"(?i)authentication failed|could not read (username|password)|permission denied"
                     r"|terminal prompts disabled|repository not found|access denied|\b403\b|\b401\b"
                     r"|invalid username or (password|token)|publickey")
NETWORK_RX = re.compile(r"(?i)could not resolve|failed to connect|connection (timed out|refused|reset)"
                        r"|network is unreachable|unable to access|timed out|no route to host"
                        r"|could not read from remote|does not appear to be a git repository"
                        r"|unable to look up|ssl|tls")


class ConfigError(Exception):
    pass


# ------------------------------------------------------------------ configuration

def windows_to_wsl(path):
    """C:\\Users\\x -> /mnt/c/Users/x (the default WSL drvfs mount)."""
    m = re.fullmatch(r"([A-Za-z]):[\\/](.*)", path or "")
    if not m:
        return None
    rest = m.group(2).replace("\\", "/").strip("/")
    return f"/mnt/{m.group(1).lower()}/{rest}" if rest else f"/mnt/{m.group(1).lower()}"


def platform_key():
    return "windows" if os.name == "nt" else "wsl"


def load_config(path=None):
    path = path or os.environ.get("TELOPS_REPOSITORY_CONFIG") or DEFAULT_CONFIG
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read canonical repository configuration {path}: {e}")
    try:
        remote, base, canon = cfg["remote"], cfg["baseBranch"], cfg["canonicalCheckout"]
        name, url, role = remote["name"], remote["url"], canon["role"]
        repo = cfg["repository"]
    except (KeyError, TypeError, AttributeError) as e:
        raise ConfigError(f"{path}: missing or malformed key {e}")
    for label, value in (("repository", repo), ("remote.name", name), ("remote.url", url),
                         ("baseBranch", base), ("canonicalCheckout.role", role),
                         ("canonicalCheckout.windows", canon.get("windows", "")),
                         ("canonicalCheckout.wsl", canon.get("wsl", ""))):
        if not isinstance(value, str):
            raise ConfigError(f"{path}: {label} must be a string")
    if role != "main-only":
        raise ConfigError(f"{path}: canonicalCheckout.role must be 'main-only', got {role!r}")
    if base != "main":
        raise ConfigError(f"{path}: baseBranch must be 'main', got {base!r}")
    win, wsl = canon.get("windows"), canon.get("wsl")
    if win and wsl and windows_to_wsl(win) != wsl.rstrip("/"):
        raise ConfigError(f"{path}: canonical paths disagree: windows {win!r} maps to "
                          f"{windows_to_wsl(win)!r}, but wsl is {wsl!r}")
    key = platform_key()
    canonical = canon.get(key)
    if not canonical:
        raise ConfigError(f"{path}: no canonicalCheckout.{key} path for this platform")
    return {"repository": repo, "remote_name": name, "remote_url": url, "base": base,
            "canonical": canonical, "windows": win, "wsl": wsl, "role": role, "path": path}


# ------------------------------------------------------------------ git helpers

def git_env():
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                        "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C", LANG="C")
    return env


class Git:
    """Runs git in one directory. Records every command (tests assert on it)."""

    def __init__(self, cwd, log, network_timeout=NETWORK_TIMEOUT, deadline=None):
        self.cwd, self.log, self.network_timeout, self.deadline = cwd, log, network_timeout, deadline

    def run(self, *args, timeout=LOCAL_TIMEOUT):
        self.log.append(list(args))
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                return 124, "", "time budget exhausted"
            timeout = min(timeout, remaining)
        try:
            r = subprocess.run([executable("git"), *args], cwd=self.cwd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", env=git_env(), timeout=timeout,
                               stdin=subprocess.DEVNULL)
            return r.returncode, r.stdout.strip(), r.stderr.strip()
        except subprocess.TimeoutExpired:
            return 124, "", f"git {args[0]} timed out after {timeout} s"
        except OSError as e:
            return 127, "", f"cannot run git: {e}"

    def out(self, *args):
        rc, out, _ = self.run(*args)
        return out if rc == 0 else None


def same_path(a, b):
    if not a or not b:
        return False
    na = os.path.normcase(os.path.realpath(a))
    nb = os.path.normcase(os.path.realpath(b))
    if re.match(r"/mnt/[a-z]/", na, re.I) and re.match(r"/mnt/[a-z]/", nb, re.I):
        return na.casefold() == nb.casefold()  # Windows drives mounted in WSL are case-insensitive
    return na == nb


def remote_identity(url):
    """('github.com', 'owner', 'repo') for HTTPS/SSH/scp-style URLs, else a
    normalized local path ('path', <realpath>), else None."""
    url = (url or "").strip()
    m = re.fullmatch(r"(?:https?|ssh|git)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/([^/]+)/([^/]+?)(?:\.git)?/?", url)
    if not m:
        m = re.fullmatch(r"(?:[^@/\s]+@)?([A-Za-z0-9.-]{2,}):/?([^/\\]+)/([^/\\]+?)(?:\.git)?/?", url)
    if m:
        host = m.group(1).lower()
        host = "github.com" if host == "ssh.github.com" else host
        return (host, m.group(2).lower(), m.group(3).lower())
    if url.startswith("file://"):
        from urllib.request import url2pathname
        url = url2pathname(url[len("file://"):])
    if url and (os.path.isabs(url) or re.match(r"[A-Za-z]:[\\/]", url)):
        return ("path", os.path.normcase(os.path.realpath(url)))
    return ("url", url) if url else None  # other transports: exact match only


def classify_failure(stderr):
    if AUTH_RX.search(stderr or ""):
        return "authentication or permission failure"
    if NETWORK_RX.search(stderr or ""):
        return "network or remote unavailable"
    return "unexpected git failure"


def parse_worktrees(text):
    trees, cur = [], None
    for line in (text.split("\0") if "\0" in text else text.splitlines()):
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):], "branch": None, "head": None, "detached": False}
            trees.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch "):].removeprefix("refs/heads/")
        elif line == "detached":
            cur["detached"] = True
        elif line == "bare":
            cur["bare"] = True
        elif line == "locked" or line.startswith("locked "):
            cur["locked"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    return trees


# ------------------------------------------------------------------ preflight

class Blocked(Exception):
    pass


def _short(sha):
    return sha[:12] if sha else "n/a"


def run_preflight(cfg, cwd, mode="sync", feature=None, detect_feature=True, allow_outdated_base=False,
                  network_timeout=NETWORK_TIMEOUT, budget=None):
    """Returns a report dict. report['result'] is 'PASS' or 'BLOCKED'. Git and repository problems
    never raise: each becomes a BLOCKED reason."""
    log = []
    canonical = cfg["canonical"]
    base = cfg["base"]
    remote = cfg["remote_name"]
    rep = {"result": "BLOCKED", "mode": mode, "repository": cfg["repository"],
           "canonical_path": canonical, "canonical_paths": {"windows": cfg.get("windows"), "wsl": cfg.get("wsl")},
           "cwd": os.path.abspath(cwd), "cwd_role": None, "expected_remote": cfg["remote_url"],
           "effective_remote_url": None, "base_branch": base, "canonical_branch_before": None,
           "canonical_branch": None, "previous_local_main": None, "github_main": None,
           "origin_main": None, "final_local_main": None, "relation": None, "action": [],
           "worktrees": [], "feature": None, "reasons": [], "git_commands": log}
    deadline = time.monotonic() + budget if budget else None  # the guard's gate stays below the hook timeout
    g = Git(canonical, log, network_timeout, deadline)
    try:
        _identity(g, cfg, rep)
        common = rep.pop("_common")
        _classify_cwd(cwd, common, cfg, rep, g)
        if detect_feature and feature is None and rep["cwd_role"] == "linked-worktree":
            feature = rep.get("cwd_branch")
        listing = g.out("worktree", "list", "--porcelain", "-z")
        if listing is None:
            raise Blocked("cannot read registered worktrees")
        trees = parse_worktrees(listing)
        rep["worktrees"] = [{"path": t["path"], "branch": t["branch"] or ("(detached)" if t["detached"] else None),
                             "canonical": same_path(t["path"], canonical)} for t in trees]
        _sync(g, cfg, rep, mode, trees)
        if feature:
            _feature(g, cfg, rep, feature, trees, allow_outdated_base)
        rep["result"] = "PASS"
    except Blocked as e:
        rep["reasons"].append(str(e))
    rep.pop("_common", None)
    return rep


def _identity(g, cfg, rep):
    canonical = cfg["canonical"]
    if not os.path.isdir(canonical):
        raise Blocked(f"canonical checkout {canonical} does not exist or is not accessible from this "
                      f"environment ({platform_key()} path). Do not substitute another clone.")
    top = g.out("rev-parse", "--show-toplevel")
    if top is None:
        raise Blocked(f"{canonical} is not a git repository")
    if not same_path(top, canonical):
        raise Blocked(f"{canonical} is not a repository root (git toplevel is {top})")
    if g.out("rev-parse", "--is-bare-repository") != "false":
        raise Blocked(f"{canonical} is a bare repository")
    git_dir = g.out("rev-parse", "--absolute-git-dir")
    common = g.out("rev-parse", "--path-format=absolute", "--git-common-dir")
    if git_dir is None or common is None:
        raise Blocked(f"cannot resolve the git directory of {canonical}")
    if not same_path(git_dir, common):
        raise Blocked(f"{canonical} is a linked worktree (git dir {git_dir}), not the canonical main "
                      "working tree")
    url = g.out("config", "--get", f"remote.{cfg['remote_name']}.url")
    if not url:
        raise Blocked(f"remote '{cfg['remote_name']}' is not configured in {canonical}")
    expected = remote_identity(cfg["remote_url"])
    if expected is None or remote_identity(url) != expected:
        raise Blocked(f"remote '{cfg['remote_name']}' of {canonical} is {url}, expected "
                      f"{cfg['remote_url']}")
    for push in (g.out("config", "--get-all", f"remote.{cfg['remote_name']}.pushurl") or "").splitlines():
        if push.strip() and remote_identity(push) != expected:
            raise Blocked(f"remote '{cfg['remote_name']}' pushes to {push}, expected {cfg['remote_url']}")
    effective = g.out("remote", "get-url", cfg["remote_name"]) or url
    rep["effective_remote_url"] = effective
    if remote_identity(effective) != expected:
        raise Blocked(f"remote '{cfg['remote_name']}' is rewritten (url.*.insteadOf) to {effective}, "
                      f"not {cfg['remote_url']}")
    for push in (g.out("remote", "get-url", "--push", "--all", cfg["remote_name"]) or "").splitlines():
        if push.strip() and remote_identity(push) != expected:
            raise Blocked(f"remote '{cfg['remote_name']}' pushes to {push} (pushurl or pushInsteadOf), "
                          f"expected {cfg['remote_url']}")
    rep["_common"] = common
    rep["_git_dir"] = git_dir


def _classify_cwd(cwd, common, cfg, rep, g):
    c = Git(cwd, g.log, deadline=g.deadline)
    top = c.out("rev-parse", "--show-toplevel") if os.path.isdir(cwd) else None
    if top is None:
        rep["cwd_role"] = "not-a-repository"
        raise Blocked(f"current directory {cwd} is not inside the canonical checkout or one of its "
                      "worktrees")
    cwd_common = c.out("rev-parse", "--path-format=absolute", "--git-common-dir") or ""
    if not same_path(cwd_common, common):
        rep["cwd_role"] = "other-repository"
        raise Blocked(f"current directory {cwd} belongs to another repository or clone ({top}); work "
                      f"only in the canonical checkout {cfg['canonical']} or its worktrees")
    if same_path(top, cfg["canonical"]):
        rep["cwd_role"] = "canonical"
    else:
        rep["cwd_role"] = "linked-worktree"
        rep["cwd_worktree"] = top
        rep["cwd_branch"] = c.out("symbolic-ref", "-q", "--short", "HEAD")


def _sync(g, cfg, rep, mode, trees):
    canonical, base, remote = cfg["canonical"], cfg["base"], cfg["remote_name"]
    tracking = f"refs/remotes/{remote}/{base}"
    git_dir = rep.pop("_git_dir")
    ops = [name for f, name in IN_PROGRESS.items() if os.path.exists(os.path.join(git_dir, f))]
    if ops:
        raise Blocked(f"a {', '.join(ops)} is in progress in {canonical}; finish or abort it by hand")
    branch = g.out("symbolic-ref", "-q", "--short", "HEAD")
    rep["canonical_branch_before"] = branch or "(detached HEAD)"
    rep["previous_local_main"] = g.out("rev-parse", "-q", "--verify", f"refs/heads/{base}^{{commit}}")

    # GitHub's actual SHA, not a cached remote-tracking ref.
    rc, out, err = g.run("ls-remote", "--exit-code", remote, f"refs/heads/{base}", timeout=g.network_timeout)
    if rc == 2:
        raise Blocked(f"GitHub has no branch '{base}'")
    if rc != 0:
        raise Blocked(f"cannot read GitHub '{base}' ({classify_failure(err)}): {err.splitlines()[-1] if err else rc}")
    github = _ls_remote_sha(out, base)
    if not github:
        raise Blocked(f"unexpected ls-remote output: {out!r}")
    rep["github_main"] = github

    if mode == "sync":
        # No leading '+': a rewritten GitHub main fails here instead of being accepted silently.
        rc, _, err = g.run("fetch", "--no-tags", "--no-write-fetch-head", remote,
                           f"refs/heads/{base}:{tracking}", timeout=g.network_timeout)
        if rc != 0:
            raise Blocked(f"git fetch failed ({classify_failure(err)}): {err.splitlines()[-1] if err else rc}")
        rep["action"].append(f"fetched {remote}/{base}")
    rep["origin_main"] = g.out("rev-parse", "-q", "--verify", f"{tracking}^{{commit}}")
    if rep["origin_main"] != github:
        if mode == "sync":
            raise Blocked(f"{remote}/{base} ({_short(rep['origin_main'])}) differs from GitHub "
                          f"({_short(github)}) after the fetch; GitHub changed meanwhile, run again")
        raise Blocked(f"{remote}/{base} ({_short(rep['origin_main'])}) is not GitHub {base} "
                      f"({_short(github)}): run the synchronization preflight first")

    local = rep["previous_local_main"]
    if not local:
        raise Blocked(f"the canonical checkout has no local '{base}' branch")
    if local == github:
        rep["relation"] = "synchronized"
    elif _is_ancestor(g, local, github):
        rep["relation"] = "behind"
    elif _is_ancestor(g, github, local):
        rep["relation"] = "ahead"
    else:
        rep["relation"] = "diverged"
    if rep["relation"] == "ahead":
        raise Blocked(f"local {base} has unpublished commits ({_short(local)} is ahead of GitHub "
                      f"{_short(github)}); publish them through a PR or decide by hand")
    if rep["relation"] == "diverged":
        raise Blocked(f"local {base} ({_short(local)}) and GitHub {base} ({_short(github)}) have diverged")

    dirty = g.out("status", "--porcelain=v1", "--untracked-files=normal")
    if dirty is None:
        raise Blocked(f"git status failed in {canonical}")
    if dirty:
        lines = dirty.splitlines()
        more = f" (+{len(lines) - 10} more)" if len(lines) > 10 else ""
        raise Blocked(f"the canonical checkout has uncommitted or untracked changes: "
                      f"{'; '.join(lines[:10])}{more}. They are preserved; commit them on a feature "
                      "branch or move them by hand")
    if not branch:
        raise Blocked(f"the canonical checkout is on a detached HEAD; switch it to {base} by hand")
    owners = [t["path"] for t in trees if t["branch"] == base and not same_path(t["path"], canonical)]
    if owners:
        raise Blocked(f"'{base}' is checked out in another worktree ({', '.join(owners)})")

    if mode == "check":
        if branch != base:
            raise Blocked(f"the canonical checkout is on '{branch}', not '{base}' (role main-only)")
        if rep["relation"] != "synchronized":
            raise Blocked(f"local {base} {_short(local)} is behind GitHub {_short(github)}: run the "
                          "synchronization preflight first")
    else:
        if branch != base:
            rc, _, err = g.run("switch", base)
            if rc != 0:
                raise Blocked(f"git switch {base} failed: {err}")
            rep["action"].append(f"switched canonical checkout from '{branch}' to '{base}'")
        if rep["relation"] == "behind":
            rc, _, err = g.run("merge", "--ff-only", "--no-stat", github)
            if rc != 0:
                raise Blocked(f"fast-forward failed: {err}")
            rep["action"].append(f"fast-forwarded {base} {_short(local)} -> {_short(github)}")
        if not any(a.startswith(("switched", "fast-forwarded")) for a in rep["action"]):
            rep["action"].append("none: already synchronized")

    # Final verification: every reference names GitHub's current commit.
    head = g.out("rev-parse", "HEAD")
    final_branch = g.out("symbolic-ref", "-q", "--short", "HEAD")
    final_main = g.out("rev-parse", "-q", "--verify", f"refs/heads/{base}^{{commit}}")
    final_tracking = g.out("rev-parse", "-q", "--verify", f"{tracking}^{{commit}}")
    if mode == "check":  # nothing changed since GitHub was read: one network round trip suffices
        rc, err, github_now = 0, "", github
    else:
        rc, out, err = g.run("ls-remote", "--exit-code", remote, f"refs/heads/{base}",
                             timeout=g.network_timeout)
        github_now = _ls_remote_sha(out, base) if rc == 0 else None
    rep["canonical_branch"] = final_branch or "(detached HEAD)"
    rep["final_local_main"] = final_main
    if rc != 0:
        raise Blocked(f"cannot re-read GitHub '{base}' for verification ({classify_failure(err)})")
    if github_now != github:
        rep["github_main"] = github_now
        raise Blocked(f"GitHub {base} moved during the preflight ({_short(github)} -> {_short(github_now)}); "
                      "run it again")
    if final_branch != base or not (head == final_main == final_tracking == github):
        raise Blocked(f"verification failed: HEAD {_short(head)}, {base} {_short(final_main)}, "
                      f"{remote}/{base} {_short(final_tracking)}, GitHub {_short(github)}")
    if g.out("status", "--porcelain=v1", "--untracked-files=normal") != "":
        raise Blocked("the canonical checkout is not clean after synchronization")


def _ls_remote_sha(out, base):
    """SHA of exactly refs/heads/<base> (ls-remote patterns also match by suffix)."""
    for line in (out or "").splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/heads/{base}" and re.fullmatch(r"[0-9a-f]{40,64}", sha.strip()):
            return sha.strip()
    return None


def _is_ancestor(g, a, b):
    rc, _, _ = g.run("merge-base", "--is-ancestor", a, b)
    return rc == 0


def _feature(g, cfg, rep, feature, trees, allow_outdated_base):
    base, tracking = cfg["base"], f"refs/remotes/{cfg['remote_name']}/{cfg['base']}"
    info = {"branch": feature, "worktree": None, "uncommitted_changes": None, "behind": None,
            "ahead": None, "merge_base": None, "status": None}
    rep["feature"] = info
    if feature == base:
        raise Blocked(f"'{base}' is not a feature branch; create one from the synchronized {base}")
    sha = g.out("rev-parse", "-q", "--verify", f"refs/heads/{feature}^{{commit}}")
    if not sha:
        info["status"] = "missing"
        raise Blocked(f"feature branch '{feature}' does not exist locally")
    for t in trees:
        if t["branch"] == feature:
            info["worktree"] = t["path"]
            if os.path.isdir(t["path"]):
                st = Git(t["path"], g.log, deadline=g.deadline).out("status", "--porcelain=v1", "--untracked-files=normal")
                info["uncommitted_changes"] = len(st.splitlines()) if st is not None else None
    info["merge_base"] = g.out("merge-base", sha, tracking)
    counts = g.out("rev-list", "--left-right", "--count", f"{sha}...{tracking}")
    if not counts or not info["merge_base"]:
        info["status"] = "unknown"
        raise Blocked(f"cannot relate '{feature}' to {cfg['remote_name']}/{base}")
    info["ahead"], info["behind"] = (int(x) for x in counts.split())
    if info["behind"] == 0:
        info["status"] = "current"
    elif info["ahead"] == 0:
        info["status"] = "no-own-commits-behind-base"
    else:
        info["status"] = "outdated-base"
    if info["behind"] and not allow_outdated_base:
        raise Blocked(f"feature branch '{feature}' is {info['behind']} commit(s) behind "
                      f"{cfg['remote_name']}/{base} (base {_short(info['merge_base'])}). Not rebased or "
                      "merged automatically; ask the human whether to update it (merge/rebase need "
                      "approval) or to continue on the old base (--allow-outdated-base)")


# ------------------------------------------------------------------ report

def format_report(rep):
    f = rep.get("feature")
    lines = [
        f"Synchronization preflight ({rep['mode']}): {rep['result']}",
        f"  Canonical repository path : {rep['canonical_path']}",
        f"  Canonical paths (config)  : windows={rep['canonical_paths']['windows']}  wsl={rep['canonical_paths']['wsl']}",
        f"  Current working directory : {rep['cwd']} ({rep['cwd_role'] or 'unknown'})",
        f"  Canonical branch          : {rep['canonical_branch'] or rep['canonical_branch_before'] or 'n/a'}",
        f"  Expected GitHub remote    : {rep['expected_remote']}"
        + (f" (effective {rep['effective_remote_url']})" if rep["effective_remote_url"]
           and remote_identity(rep["effective_remote_url"]) != remote_identity(rep["expected_remote"])
           else ""),
        f"  Previous local main SHA   : {rep['previous_local_main'] or 'n/a'}",
        f"  GitHub main SHA           : {rep['github_main'] or 'n/a'}",
        f"  Final local main SHA      : {rep['final_local_main'] or 'n/a'}",
        f"  Relation before sync      : {rep['relation'] or 'n/a'}",
        f"  Synchronization action    : {'; '.join(rep['action']) or 'none'}",
        "  Worktrees                 : " + ("; ".join(
            f"{w['path']} [{w['branch']}]" + (" (canonical)" if w["canonical"] else "")
            for w in rep["worktrees"]) or "n/a"),
    ]
    if f:
        lines.append(f"  Feature                   : {f['branch']} status={f['status']} ahead={f['ahead']} "
                     f"behind={f['behind']} base={f['merge_base'] or 'n/a'} worktree={f['worktree'] or 'none'} "
                     f"uncommitted={f['uncommitted_changes']}")
    lines.append(f"  Result                    : {rep['result']}")
    for r in rep["reasons"]:
        lines.append(f"  BLOCKED because           : {r}")
    if rep["result"] == "PASS" and not f and rep["final_local_main"]:
        lines.append(f"  New feature base          : {rep['final_local_main']} (create the branch from this SHA)")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Canonical checkout synchronization preflight (SIM-000)")
    ap.add_argument("--feature", help="existing feature branch being resumed (default: the branch of the "
                                      "current feature worktree)")
    ap.add_argument("--check", action="store_true", help="verify only; fetch and change nothing")
    ap.add_argument("--allow-outdated-base", action="store_true",
                    help="continue a feature on an outdated base; only after an explicit human decision")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--config", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Synchronization preflight: BLOCKED\n  BLOCKED because           : {e}")
        return 2
    rep = run_preflight(cfg, os.getcwd(), mode="check" if args.check else "sync", feature=args.feature,
                        allow_outdated_base=args.allow_outdated_base)
    if args.json:
        print(json.dumps({k: v for k, v in rep.items() if k != "git_commands"}, indent=2))
    else:
        print(format_report(rep))
    return 0 if rep["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
