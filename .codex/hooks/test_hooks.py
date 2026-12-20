#!/usr/bin/env python3
"""Regression tests for the harness hooks (guard.py, verify.py).

Run from the repository root (standard library only):

    python3 -B -m unittest discover -s .codex/hooks -p 'test_*.py' -v

Each test pipes the JSON Codex sends on stdin into the hook script and
asserts on the exit code / output. Synthetic secrets are assembled at run time
so this file does not trip secret scanners itself.

Isolation: every fixture is a throw-away git repository (plus a sibling
repository and a scratch directory) under a temporary directory; hooks run with
TELOPS_PROJECT_DIR set to the fixture. The guard's temp-directory allowance is
pointed at the fixture scratch directory (TELOPS_GUARD_SCRATCH_DIRS). verify.py
runs against a fixture solution with a stub `dotnet` on PATH that only records
its arguments, so no build, test, database or container is touched. The module
fails if the real repository's working tree (HEAD, staged and unstaged changes,
untracked file contents; ignored files excluded) changed during the run.

Not a quality gate: run it when changing the hooks.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REAL_REPO = os.path.dirname(os.path.dirname(HERE))
FAKE_GH = "gh" + "p_" + "A1b2C3d4" * 5
FAKE_JSON_SECRET = '{"client' + '_secret": "' + "k9X2mQ7vR4pZ8LwT" + '"}'


def _tree_fingerprint(top):
    h = hashlib.sha256()
    for args in (["status", "--porcelain", "-z", "--untracked-files=all"], ["diff", "--no-color"],
                 ["diff", "--cached", "--no-color"], ["rev-parse", "HEAD"]):
        h.update(subprocess.run(["git", *args], cwd=top, capture_output=True).stdout)
    untracked = subprocess.run(["git", "ls-files", "-z", "--others", "--exclude-standard"], cwd=top,
                               capture_output=True).stdout.decode("utf-8", "surrogateescape")
    for name in sorted(n for n in untracked.split("\0") if n):
        h.update(name.encode("utf-8", "surrogateescape"))
        try:
            with open(os.path.join(top, name), "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"<unreadable>")
    return h.hexdigest()


_BEFORE = None


def setUpModule():
    global _BEFORE
    if os.path.exists(os.path.join(REAL_REPO, ".git")):
        _BEFORE = _tree_fingerprint(REAL_REPO)


def tearDownModule():
    if _BEFORE is not None and _tree_fingerprint(REAL_REPO) != _BEFORE:
        raise AssertionError("harness tests modified the real repository's working tree")


# Fixture git commands ignore the user's global/system git config (commit
# signing, hooksPath, templates), so fixture setup behaves the same everywhere.
FIXTURE_GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def clean_env(**extra):
    """The caller's environment minus repository-redirecting git variables."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env.update(FIXTURE_GIT_ENV, **extra)
    return env


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env=clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                 GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(self.tmp.name)
        self.root = os.path.join(base, "project")
        self.sibling = os.path.join(base, "integlyn-telops")   # a neighbouring repository
        self.scratch = os.path.join(base, "scratch")           # stands in for the temp dirs
        for d in (self.root, self.sibling, self.scratch):
            os.makedirs(d)
        self.assertFalse(self.root.startswith(REAL_REPO + os.sep), "fixture inside the real repository")
        git(self.sibling, "init", "-q", "-b", "main")
        git(self.root, "init", "-q", "-b", "feature")
        self.write(".gitignore", ".env\nignored.log\n")
        self.write("docs/a.md", "# A\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p

    def run_hook(self, script, payload, extra_env=None):
        env = clean_env(TELOPS_PROJECT_DIR=self.root, TELOPS_GUARD_SCRATCH_DIRS=self.scratch)
        env.update(extra_env or {})
        p = subprocess.run([sys.executable, "-B", os.path.join(HERE, script)], input=json.dumps(payload),
                           capture_output=True, text=True, env=env, timeout=120)
        return p.returncode, p.stdout, p.stderr


class GuardCase(Fixture):
    def decision(self, tool, tool_input):
        rc, out, err = self.run_hook("guard.py", {"hook_event_name": "PreToolUse", "tool_name": tool,
                                                  "tool_input": tool_input, "cwd": self.root})
        if rc == 2:
            self.assertIn("Blocked by .codex/hooks/guard.py", err)
            return "deny"
        if rc == 0 and out.strip():
            self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")
            return "ask"
        self.assertEqual(rc, 0, err)
        return "allow"

    def bash(self, cmd):
        return self.decision("Bash", {"command": cmd})

    def expect(self, expected, cmds):
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd), expected, cmd)


class GuardExistingRules(GuardCase):
    """Representative pre-existing protections: must not regress."""

    def test_still_denied(self):
        self.expect("deny", [
            "git reset --hard HEAD~1", "rm -rf build", "git clean -fdx", "git push --force origin x",
            "git push origin main", "git push origin HEAD:main", "gh pr merge 3 --squash",
            "dotnet ef database drop -f", "dotnet nuget push x.nupkg", "docker push img",
            "gh auth token", "printenv", "env", "git commit --no-verify -m x",
            "timeout -s KILL 10 git push -f origin x", "find . -exec rm -rf {} +",
            "bash -c 'git push --force origin x'", "xargs rm -rf",
        ])

    def test_still_asks(self):
        self.expect("ask", [
            "dotnet ef database update", "docker compose down -v", "git branch -D old",
            "find . -name '*.tmp' -delete", "git stash drop",
        ])

    def test_ordinary_development_allowed(self):
        self.expect("allow", [
            "dotnet restore", "dotnet build Integlyn.TelOps.Simulator.slnx -c Debug 2>&1 | tail -5",
            "dotnet test --project tests/X/X.csproj --no-build",
            "dotnet format whitespace X.slnx --verify-no-changes",
            "dotnet ef migrations add AddX -p src/Infra -s src/Api", "docker compose ps", "docker info",
            "git status && git diff --stat", "git add -A && git commit -m 'feat: x > y'",
            "git push -u origin feature", "echo hi > notes.txt && rm notes.txt", "mkdir -p src/New",
            "git worktree add .worktrees/x -b y", "ls 2>/dev/null; cat docs/a.md >&2",
            "git commit -m \"$(cat <<'EOF'\nfeat: cat > out\nEOF\n)\"",
        ])


class GuardWrappers(GuardCase):
    """Wrappers with options used to hide the wrapped command (confirmed gap)."""

    def test_wrapped_destructive_commands_denied(self):
        self.expect("deny", [
            "sudo -u root rm -rf /x", "nice -n 5 rm -rf build", "ionice -c 3 rm -rf build",
            "stdbuf -o0 git push -f origin x", "doas rm -rf /x", "env -i rm -rf build",
            "env -S 'rm -rf build'", "env --split-string='git push --force origin x'",
            "env -u HOME -S 'rm -rf build'", "command -p rm -rf build", "exec -a x rm -rf build",
            "sudo env",
        ])

    def test_heredoc_piped_into_shell_analysed(self):
        self.expect("deny", ["cat <<'EOF' | bash\ngit push --force origin x\nEOF",
                             "cat <<EOF | sh -s\nrm -rf build\nEOF"])

    def test_env_word_not_at_command_position_is_data(self):
        self.expect("allow", ["ls env -S x", "docker compose run --env A=1 api dotnet --info"])

    def test_deny_wins_over_ask_in_compound_command(self):
        self.expect("deny", [
            "git branch -D old && git push --force origin feature",
            "find . -delete; rm -rf build",
            f"echo x > {Path(self.sibling).as_posix()}/f && git reset --hard",
        ])


class GuardShellWrites(GuardCase):
    """Shell file writes that bypassed the Edit/Write rules (confirmed gaps)."""

    def test_shell_written_secrets_denied(self):
        self.expect("deny", [
            f"echo {FAKE_GH} > appsettings.json",
            f"cat > appsettings.Development.json <<EOF\n{FAKE_JSON_SECRET}\nEOF",
            f"printf '%s' {FAKE_GH} | tee src/config.txt",
        ])

    def test_secret_redirections_blocked_even_for_ignored_paths(self):
        self.expect("deny", ["cat <.env", "cat < .env", "cat <>.env", "cat 0<nested/id_rsa",
                             f"echo {FAKE_GH} > .env", "echo synthetic >.env"])

    def test_ordinary_ignored_file_follows_edit_rule(self):
        self.assertEqual(self.bash(f"echo {FAKE_GH} > ignored.log"), "allow")

    def test_generated_code_denied(self):
        self.expect("deny", [
            "echo x > obj/Debug/X.g.cs", "sed -i s/a/b/ src/Api/Grpc.g.cs",
            "cp /tmp/x.cs src/Api/Generated/Automation.g.cs", "mv a.txt obj/Debug/x.g.cs",
            "install -m644 a.cs src/Api/obj/x.cs", "rsync -a gen/ src/Api/obj/",
        ])

    def test_cleaning_build_output_allowed(self):
        self.expect("allow", ["rm -r bin obj", "mkdir -p obj/tmp", f"cp src/A.cs {Path(self.scratch).as_posix()}/A.cs"])

    def test_protected_project_files_ask(self):
        self.write("tests/Snap/Api.received.json", "{}")
        self.write("src/Infra/Migrations/20261215_Init.cs", "class M {}")
        self.expect("ask", [
            "mv tests/Snap/Api.received.json tests/Snap/Api.verified.json",
            "cp new.proto src/Api/contracts/automation.proto",
            "sed -i s/a/b/ src/Infra/Migrations/20261215_Init.cs",
            "echo '' >> src/Infra/Migrations/20261215_Init.cs",
        ])

    def test_writes_outside_repository_ask(self):
        self.expect("ask", [
            f"echo x > {Path(self.sibling).as_posix()}/docs/business/BS-001.md",
            f"cp README.md {Path(self.sibling).as_posix()}/README.md",
            f"sed -i s/a/b/ {Path(self.sibling).as_posix()}/f.md",
            f"touch {Path(self.sibling).as_posix()}/x", f"mkdir -p {Path(self.sibling).as_posix()}/new",
            f"cd {Path(self.sibling).as_posix()} && echo x > f.txt",
            f"ls | tee {Path(self.sibling).as_posix()}/out.txt",
            f"bash -c 'echo x > {Path(self.sibling).as_posix()}/f'",
            f"find . -name a.md -exec cp {{}} {Path(self.sibling).as_posix()}/ \\;",
            f"sed -i s/a/b/ {Path(self.sibling).as_posix()}/docs/*.md", f"rm {Path(self.sibling).as_posix()}/*.tmp",
            f"find {Path(self.sibling).as_posix()} -name '*.md' -exec sed -i s/a/b/ {{}} +",
            f"find {Path(self.sibling).as_posix()} -exec touch {{}} \\;",
        ])

    def test_temp_and_device_writes_allowed(self):
        self.expect("allow", [
            f"dotnet test --project t.csproj > {Path(self.scratch).as_posix()}/out.log 2>&1",
            f"echo x | tee {Path(self.scratch).as_posix()}/x.txt", "echo x > /dev/null", "cmd 2>/dev/null",
        ])


class GuardOtherRepositories(GuardCase):
    """Git writes in other repositories (confirmed gap); reads stay allowed."""

    def test_git_writes_elsewhere_ask(self):
        s = Path(self.sibling).as_posix()
        self.expect("ask", [
            f"git -C {s} commit -m x", f"git -C {s} push origin feature", f"git -C {s} fetch",
            f"cd {s} && git add -A", f"pushd {s} && git checkout -b x",
            f"git --git-dir={s}/.git commit -m x", f"git --work-tree {s} add .",
            f"GIT_DIR={s}/.git git commit -m x", f"export GIT_DIR={s}/.git; git commit -m x",
            f"git -C {os.path.dirname(s)} -C {os.path.basename(s)} commit -m x",
            f"git clone https://example.com/r.git {s}/clone", f"git worktree add {s}/wt -b y",
            f"git -C {s} gc --prune=now", "git config --global user.name x",
            f"git push {s} feature", "git push https://example.com/o/r.git feature",
            "git push git@example.com:o/r.git feature", "git push --repo=../other feature",
        ])

    def test_reading_central_repository_allowed(self):
        s = Path(self.sibling).as_posix()
        self.expect("allow", [
            f"git -C {s} show HEAD:docs/business/README.md", f"git -C {s} log --oneline -3",
            f"git -C {s} rev-parse HEAD", f"git -C {s} diff --quiet HEAD -- docs/",
            f"cat {s}/docs/business/README.md", f"cd {s} && git status",
            f"git -C {s} branch --show-current", f"git -C {s} branch", f"git -C {s} remote -v",
            f"git -C {s} config --get remote.origin.url", f"git -C {s} tag --list",
            f"git -C {s} stash list", f"git -C {s} worktree list",
            f"cd {s} && cd - && git add -A", f"pushd {s} && git log -1; popd; git commit -m x",
        ])

    def test_write_forms_of_listing_subcommands_still_ask(self):
        s = Path(self.sibling).as_posix()
        self.expect("ask", [
            f"git -C {s} branch new-branch", f"git -C {s} remote add x https://example.com/r.git",
            f"git -C {s} config user.name x", f"git -C {s} tag v1", f"git -C {s} stash push",
            f"git -C {s} worktree add ../wt",
        ])


class GuardInProcess(unittest.TestCase):
    """Direct calls: a crash would fail open in main(), so an 'allow' seen
    through the subprocess could hide an exception."""

    def test_no_exception_on_representative_and_malformed_input(self):
        sys.path.insert(0, HERE)
        try:
            import guard
        finally:
            sys.path.remove(HERE)
        with tempfile.TemporaryDirectory() as d:
            for cmd in ["cat <<'EOF' | bash\nls\nEOF", "cd - && git add -A", "git -C a -C b commit",
                        "find x -exec sed -i s/a/b/ {} +", "echo 'unbalanced", "rm ./*.tmp", ""]:
                guard.bash_decision(cmd, d)
            self.assertIsNone(guard.file_decision("Write", {"file_path": 5}, d))
            guard.file_decision("MultiEdit", {"file_path": os.path.join(d, "a"),
                                              "edits": [{"new_string": None}]}, d)


class GuardFileTools(GuardCase):
    def edit(self, path, text="x"):
        return self.decision("Write", {"file_path": path, "content": text})

    def test_outside_repository_asks(self):
        self.assertEqual(self.edit(os.path.join(self.sibling, "docs", "business", "BS-001.md")), "ask")

    def test_scratch_and_project_allowed(self):
        self.assertEqual(self.edit(os.path.join(self.scratch, "notes.md")), "allow")
        self.assertEqual(self.edit(os.path.join(self.root, "docs", "b.md")), "allow")

    def test_existing_file_rules_unchanged(self):
        self.assertEqual(self.edit(os.path.join(self.root, "obj", "x.cs")), "deny")
        self.assertEqual(self.edit(os.path.join(self.root, "appsettings.json"), FAKE_JSON_SECRET), "deny")
        self.assertEqual(self.edit(os.path.join(self.root, "tests", "Api.verified.json")), "ask")
        self.assertEqual(self.edit(os.path.join(self.root, "src", "a.proto")), "ask")


if __name__ == "__main__":
    unittest.main()
