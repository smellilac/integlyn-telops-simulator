"""Verify the committed feature tree and record the successful check in its git directory."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify
from native_tools import executable
from sync_main import ConfigError, git_env, load_config, remote_identity, same_path


def git(cwd, *args):
    return subprocess.check_output(
        [executable("git"), "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(cwd), *args],
        text=True, encoding="utf-8", env=git_env(), timeout=15,
    ).strip()


def snapshot(cwd):
    branch = git(cwd, "symbolic-ref", "--short", "HEAD")
    if branch in {"main", "master"} or git(cwd, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("publication requires a clean feature worktree")
    return {"branch": branch, "head": git(cwd, "rev-parse", "HEAD")}


def receipt_path(cwd):
    return Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-path",
                    "codex-publication-verification.json"))


def verified_snapshot(cwd):
    try:
        current = snapshot(cwd)
        if verify.load_state(str(receipt_path(cwd))) == current:
            return current
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def harness_path(path):
    return path.startswith((".codex/", ".agents/")) or path == ".github/workflows/harness.yml"


def run_checks(cwd, paths, isolated=False):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "DOTNET_ROOT", "SSL_CERT_FILE",
                                          "SSL_CERT_DIR", "XDG_RUNTIME_DIR", "SystemRoot", "WINDIR",
                                          "TEMP", "TMP", "ProgramFiles", "ProgramFiles(x86)")
           if key in os.environ}
    env.update(verify.BUILD_ENV)

    def run(*cmd):
        print("+", *cmd, flush=True)
        subprocess.run(cmd, cwd=cwd, env=env, check=True, timeout=900)

    if isolated:
        if sys.platform != "linux":
            raise ValueError("--isolated requires Linux with Bubblewrap. Use WSL or Linux CI.")
        # Keep candidate code outside the elevated process that records the receipt.
        tools = Path(__file__).resolve().parent
        sandbox = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
                   "--ro-bind", "/usr", "/usr", "--ro-bind", "/bin", "/bin",
                   "--ro-bind", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
                   "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                   "--dir", "/tmp/home",
                   "--chdir", "/work", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
                   "--setenv", "HOME", "/tmp/home"]
        # Mount only the trusted launch scripts and their helper. Candidate tests receive the
        # exact export, stdout and a private writable scratch directory.
        for script in ("check_suites.py", "verify.py", "native_tools.py"):
            sandbox.extend(["--ro-bind", str(tools / script), f"/trusted/{script}"])
        if any(harness_path(path) for path in paths):
            run(*sandbox, "--ro-bind", str(cwd), "/work",
                "/usr/bin/python3", "-I", "-B", "/trusted/check_suites.py", "/work")
        run(*sandbox, "--bind", str(cwd), "/work",
            "/usr/bin/python3", "-I", "-B", "/trusted/verify.py")
        return

    if any(harness_path(path) for path in paths):
        with tempfile.TemporaryDirectory(prefix="telops-harness-") as directory:
            candidate = Path(directory) / "source"
            shutil.copytree(cwd, candidate)
            run(sys.executable, "-I", "-B", str(ROOT / ".codex/hooks/check_suites.py"), str(candidate))

    if not verify.application_checks(cwd, env):
        raise ValueError("one or more applicable .NET phases did not pass")


def export_commit(cwd, head, export):
    archive = export / "source.tar"
    subprocess.run([executable("git"), "-c", "core.autocrlf=false", "-C", str(cwd), "archive", "-o", str(archive), head],
                   check=True, timeout=60)
    with tarfile.open(archive) as source:
        source.extractall(export, filter="data")
    archive.unlink()

    algorithm = git(cwd, "rev-parse", "--show-object-format")
    entries = git(cwd, "ls-tree", "-r", "-z", head).split("\0")
    exported = {path.relative_to(export).as_posix() for path in export.rglob("*") if not path.is_dir()}
    expected = set()
    for entry in filter(None, entries):
        metadata, path = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        candidate = export / path
        if kind != "blob" or mode not in {"100644", "100755"} or not candidate.is_file() or candidate.is_symlink():
            raise ValueError(f"unsupported or missing file in commit export: {path}")
        content = candidate.read_bytes()
        header = f"blob {len(content)}\0".encode()
        if hashlib.new(algorithm, header + content).hexdigest() != oid:
            raise ValueError(f"exported file differs from its Git blob: {path}")
        expected.add(path)
    if exported != expected:
        raise ValueError("commit export contains unexpected entries")


@contextmanager
def lock_verification(cwd):
    lock = receipt_path(cwd).with_suffix(".lockdir")
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise ValueError("verification is active or left an interrupted lock; check the worktree's sessions") from error
    try:
        yield
    finally:
        lock.rmdir()


def check(cwd, base, isolated=False):
    with lock_verification(cwd):
        current = snapshot(cwd)
        receipt = receipt_path(cwd)
        receipt.unlink(missing_ok=True)
        if base != git(cwd, "merge-base", "origin/main", current["head"]):
            raise ValueError("recorded base must be the full merge base of HEAD and origin/main")
        paths = git(cwd, "diff", "--no-renames", "--name-only", "-z", base, current["head"]).split("\0")
        paths = [path for path in paths if path]
        if not paths:
            raise ValueError("feature contains no changes")
        with tempfile.TemporaryDirectory(prefix="telops-verify-") as directory:
            export = Path(directory)
            export_commit(cwd, current["head"], export)
            run_checks(export, paths, isolated)
        if snapshot(cwd) != current:
            raise ValueError("feature tree changed while verification was running")
        verify.save_state(str(receipt), current)
        if verified_snapshot(cwd) != current:
            raise ValueError("could not record publication verification in the worktree git directory")
        print(f"Publication checks PASSED for {current['head']}")


def open_pr(cwd, title, body_file):
    verified = verified_snapshot(cwd)
    if not verified:
        raise ValueError("the current clean feature commit has no publication verification")
    cfg = json.loads((ROOT / ".codex/repository.json").read_text())
    url = cfg["remote"]["url"]
    identity = remote_identity(url)
    branch, head = verified["branch"], verified["head"]
    ref = f"refs/heads/{branch}"
    if remote_identity(git(cwd, "ls-remote", "--get-url", url)) != identity:
        raise ValueError("the effective lookup URL is outside the configured GitHub repository")
    if git(cwd, "ls-remote", "--exit-code", url, ref) != f"{head}\t{ref}":
        raise ValueError("GitHub feature head differs from the verified commit")
    if snapshot(cwd) != verified:
        raise ValueError("the local feature head changed during GitHub verification")

    repo = "/".join(identity)
    base = cfg["baseBranch"]
    pr_url = subprocess.check_output(
        [executable("gh"), "pr", "create", "--repo", repo, "--base", base, "--head", branch,
         "--title", title, "--body-file", str(body_file)],
        cwd=cwd, text=True, timeout=60,
    ).strip()
    print(pr_url, flush=True)
    metadata = json.loads(subprocess.check_output(
        [executable("gh"), "pr", "view", pr_url, "--repo", repo,
         "--json", "url,state,isDraft,baseRefName,headRefName,headRefOid,isCrossRepository"],
        cwd=cwd, text=True, timeout=30,
    ))
    if (metadata["state"] != "OPEN" or metadata["isDraft"] or metadata["isCrossRepository"]
            or metadata["baseRefName"] != base or metadata["headRefName"] != branch
            or metadata["headRefOid"] != head):
        raise ValueError(f"{pr_url}: GitHub PR does not match the verified ready-for-review head")
    print(f"GitHub PR verified for {head}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", help="full feature merge-base SHA reported by the workflow")
    parser.add_argument("--open-pr", action="store_true", help="open a PR for the already-pushed verified commit")
    parser.add_argument("--isolated", action="store_true",
                        help="run candidate checks inside an offline bubblewrap sandbox")
    parser.add_argument("--title")
    parser.add_argument("--body-file", type=Path)
    args = parser.parse_args()
    if args.open_pr and (args.base or args.isolated or not args.title or not args.body_file):
        parser.error("--open-pr requires --title and --body-file")
    if not args.open_pr and (not args.base or args.title or args.body_file):
        parser.error("verification requires only the recorded base SHA")
    try:
        cwd = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        cfg = load_config(ROOT / ".codex/repository.json")
        common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not same_path(common, Path(cfg["canonical"]) / ".git") or same_path(cwd, cfg["canonical"]):
            raise ValueError("publication requires a feature worktree of the configured canonical checkout")
        if args.open_pr:
            open_pr(cwd, args.title, args.body_file.resolve())
        else:
            check(cwd, args.base, args.isolated)
    except (ConfigError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Publication BLOCKED: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
