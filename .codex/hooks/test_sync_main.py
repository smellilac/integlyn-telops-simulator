#!/usr/bin/env python3
"""Tests for the canonical synchronization preflight (sync_main.py) and the
guard's branch-creation gate (SIM-000).

    python3 -B -m unittest discover -s .codex/hooks -p 'test_*.py' -v

Isolation: every fixture lives in a temporary directory: a bare repository that
stands in for GitHub, a "publisher" clone that pushes new commits to it, and
the canonical clone under test, whose `origin` (and the configured expected
remote) is the bare repository's path; an unreachable path and a fake transport
that reports an authentication failure simulate GitHub failures. HTTPS/SSH URL
equivalence is unit-tested on remote_identity. The configuration is
passed explicitly (in-process) or through --config / TELOPS_REPOSITORY_CONFIG,
so the real canonical checkout is never read or written; the module fails if
the real repository's working tree changed during the run. Every git command
the preflight issues is checked against an allow-list of non-destructive
commands.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sync_main  # noqa: E402
from test_hooks import REAL_REPO, _tree_fingerprint, clean_env  # noqa: E402

EXPECTED = "https://github.com/example/simulator"
_BEFORE = None


def setUpModule():
    global _BEFORE
    if os.path.exists(os.path.join(REAL_REPO, ".git")):
        _BEFORE = _tree_fingerprint(REAL_REPO)


def tearDownModule():
    if _BEFORE is not None and _tree_fingerprint(REAL_REPO) != _BEFORE:
        raise AssertionError("sync preflight tests modified the real repository's working tree")


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                       env=clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                     GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


# Every command the preflight may run: (subcommand, forbidden options).
ALLOWED = {"rev-parse", "config", "remote", "worktree", "symbolic-ref", "ls-remote", "fetch", "status",
           "merge-base", "merge", "switch", "rev-list"}


def assert_non_destructive(test, commands):
    for cmd in commands:
        sub = cmd[0]
        test.assertIn(sub, ALLOWED, f"unexpected git command {cmd}")
        test.assertFalse({"-f", "--force", "--hard", "-D", "--discard-changes"} & set(cmd), cmd)
        if sub == "merge":
            test.assertIn("--ff-only", cmd)
        if sub == "worktree":
            test.assertEqual(cmd[1], "list", cmd)
        if sub == "config":
            test.assertTrue(cmd[1] in ("--get", "--get-all"), cmd)
        if sub == "remote":
            test.assertEqual(cmd[1], "get-url", cmd)
        if sub == "fetch":
            test.assertFalse(any(a.startswith("+") for a in cmd), f"forced refspec {cmd}")


class SyncFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = os.path.realpath(self.tmp.name)
        self.assertFalse(self.base.startswith(REAL_REPO + os.sep))
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.github = os.path.join(self.base, "github.git")
        self.publisher = os.path.join(self.base, "publisher")
        self.canonical = os.path.join(self.base, "Projects", "integlyn-telops-simulator")
        git(self.base, "init", "-q", "--bare", "-b", "main", self.github)
        git(self.base, "clone", "-q", self.github, self.publisher)
        git(self.publisher, "checkout", "-q", "-b", "main")
        self.publish(".gitignore", ".worktrees/\n")  # as in the real repository
        self.publish("README.md", "v1\n")
        os.makedirs(os.path.dirname(self.canonical))
        git(self.base, "clone", "-q", self.github, self.canonical)
        self.expected = self.github

    def tearDown(self):
        self.tmp.cleanup()

    # --- helpers
    def publish(self, name, text):
        with open(os.path.join(self.publisher, name), "w") as f:
            f.write(text)
        git(self.publisher, "add", "-A")
        git(self.publisher, "commit", "-q", "-m", f"publish {name}")
        git(self.publisher, "push", "-q", "origin", "main")
        return git(self.publisher, "rev-parse", "HEAD")

    def commit_in(self, repo, name, text, msg="local"):
        with open(os.path.join(repo, name), "w") as f:
            f.write(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", msg)
        return git(repo, "rev-parse", "HEAD")

    def cfg(self, canonical=None, remote=None):
        return {"repository": "integlyn-telops-simulator", "remote_name": "origin",
                "remote_url": remote or self.expected,
                "base": "main", "canonical": canonical or self.canonical, "windows": None,
                "wsl": canonical or self.canonical, "role": "main-only", "path": "<test>"}

    def preflight(self, cwd=None, **kw):
        cfg = kw.pop("cfg", None) or self.cfg()
        rep = sync_main.run_preflight(cfg, cwd or self.canonical, **kw)
        assert_non_destructive(self, rep["git_commands"])
        return rep

    def github_main(self):
        return git(self.github, "rev-parse", "refs/heads/main")

    def head(self, repo=None):
        return git(repo or self.canonical, "rev-parse", "HEAD")

    def assertPass(self, rep):
        self.assertEqual(rep["result"], "PASS", rep["reasons"])
        self.assertEqual(rep["final_local_main"], self.github_main())
        self.assertEqual(rep["github_main"], self.github_main())
        self.assertEqual(self.head(), self.github_main())
        self.assertEqual(git(self.canonical, "symbolic-ref", "--short", "HEAD"), "main")

    def assertBlocked(self, rep, fragment):
        self.assertEqual(rep["result"], "BLOCKED")
        self.assertTrue(any(fragment in r for r in rep["reasons"]), rep["reasons"])

    def add_worktree(self, branch, start="main", name=None):
        path = os.path.join(self.canonical, ".worktrees", name or branch.replace("/", "-"))
        git(self.canonical, "worktree", "add", "-q", "-b", branch, path, start)
        return path


# ---------------------------------------------------------------- configuration and identity

class Configuration(unittest.TestCase):
    def test_committed_configuration_is_authoritative_and_consistent(self):
        cfg = sync_main.load_config(sync_main.DEFAULT_CONFIG)
        self.assertEqual(cfg["repository"], "integlyn-telops-simulator")
        self.assertEqual(cfg["remote_url"], "https://github.com/smellilac/integlyn-telops-simulator")
        self.assertEqual(cfg["base"], "main")
        self.assertEqual(cfg["role"], "main-only")
        self.assertEqual(cfg["windows"], r"C:\Users\dmitrii\Projects\integlyn-telops-simulator")
        self.assertEqual(cfg["wsl"], "/mnt/c/Users/dmitrii/Projects/integlyn-telops-simulator")
        self.assertEqual(sync_main.windows_to_wsl(cfg["windows"]), cfg["wsl"])
        self.assertEqual(cfg["canonical"], cfg["windows"] if os.name == "nt" else cfg["wsl"])

    def test_windows_wsl_mapping(self):
        self.assertEqual(sync_main.windows_to_wsl(r"C:\Users\dmitrii\Projects\x"), "/mnt/c/Users/dmitrii/Projects/x")
        self.assertEqual(sync_main.windows_to_wsl("D:/work/x/"), "/mnt/d/work/x")
        self.assertIsNone(sync_main.windows_to_wsl("/mnt/c/Users"))
        self.assertIsNone(sync_main.windows_to_wsl(r"\\wsl$\Ubuntu\home"))

    def test_inconsistent_or_incomplete_configuration_rejected(self):
        good = {"repository": "r", "remote": {"name": "origin", "url": EXPECTED}, "baseBranch": "main",
                "canonicalCheckout": {"windows": r"C:\Users\a\repo", "wsl": "/mnt/c/Users/a/repo",
                                      "role": "main-only"}}
        cases = {
            "paths disagree": {**good, "canonicalCheckout": {**good["canonicalCheckout"], "wsl": "/mnt/c/Users/a/other"}},
            "role": {**good, "canonicalCheckout": {**good["canonicalCheckout"], "role": "any"}},
            "baseBranch": {**good, "baseBranch": "develop"},
            "missing key": {k: v for k, v in good.items() if k != "remote"},
        }
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            with open(p, "w") as f:
                json.dump(good, f)
            sync_main.load_config(p)
            for label, data in cases.items():
                with self.subTest(label):
                    with open(p, "w") as f:
                        json.dump(data, f)
                    with self.assertRaises(sync_main.ConfigError):
                        sync_main.load_config(p)
            with self.assertRaises(sync_main.ConfigError):
                sync_main.load_config(os.path.join(d, "absent.json"))

    def test_remote_identity_accepts_https_and_ssh_forms_only_of_the_same_repository(self):
        same = ["https://github.com/smellilac/integlyn-telops-simulator",
                "https://github.com/smellilac/integlyn-telops-simulator.git",
                "https://github.com/Smellilac/Integlyn-TelOps-Simulator/",
                "https://user@github.com/smellilac/integlyn-telops-simulator.git",
                "git@github.com:smellilac/integlyn-telops-simulator.git",
                "github.com:smellilac/integlyn-telops-simulator",
                "ssh://git@github.com/smellilac/integlyn-telops-simulator.git",
                "ssh://git@ssh.github.com:443/smellilac/integlyn-telops-simulator.git"]
        other = ["https://github.com/smellilac/integlyn-telops-simulator-fork",
                 "https://github.com/someone/integlyn-telops-simulator",
                 "https://gitlab.com/smellilac/integlyn-telops-simulator",
                 "git@github.com:smellilac/integlyn-telops.git",
                 "/mnt/c/Users/dmitrii/Projects/integlyn-telops-simulator",
                 r"C:\Users\dmitrii\Projects\integlyn-telops-simulator", ""]
        expected = sync_main.remote_identity(same[0])
        self.assertEqual(expected, ("github.com", "smellilac", "integlyn-telops-simulator"))
        for url in same:
            with self.subTest(url=url):
                self.assertEqual(sync_main.remote_identity(url), expected)
        for url in other:
            with self.subTest(url=url):
                self.assertNotEqual(sync_main.remote_identity(url), expected)

    def test_failure_classification(self):
        self.assertIn("authentication", sync_main.classify_failure(
            "fatal: Authentication failed for 'https://github.com/x/y/'"))
        self.assertIn("authentication", sync_main.classify_failure("git@github.com: Permission denied (publickey)."))
        self.assertIn("network", sync_main.classify_failure("fatal: unable to access 'x': Could not resolve host: github.com"))


class RepositoryVerification(SyncFixture):
    def test_correct_canonical_path_passes(self):
        rep = self.preflight()
        self.assertPass(rep)
        self.assertEqual(rep["cwd_role"], "canonical")
        self.assertEqual(rep["relation"], "synchronized")

    def test_missing_canonical_path_blocked_without_substitution(self):
        rep = self.preflight(cfg=self.cfg(os.path.join(self.base, "Projects", "absent")))
        self.assertBlocked(rep, "does not exist")
        self.assertIsNone(rep["github_main"])

    def test_directory_that_is_not_a_repository_blocked(self):
        plain = os.path.join(self.base, "plain")
        os.makedirs(plain)
        self.assertBlocked(self.preflight(cfg=self.cfg(plain), cwd=plain), "not a git repository")

    def test_subdirectory_of_repository_blocked(self):
        sub = os.path.join(self.canonical, "docs")
        os.makedirs(sub)
        self.assertBlocked(self.preflight(cfg=self.cfg(sub)), "not a repository root")

    def test_linked_worktree_is_not_the_canonical_checkout(self):
        wt = self.add_worktree("feature/x")
        self.assertBlocked(self.preflight(cfg=self.cfg(wt), cwd=wt), "linked worktree")

    def test_same_folder_name_but_other_repository_blocked(self):
        impostor = os.path.join(self.base, "elsewhere", "integlyn-telops-simulator")
        os.makedirs(os.path.dirname(impostor))
        git(self.base, "clone", "-q", self.github, impostor)
        git(impostor, "remote", "set-url", "origin", "https://github.com/someone-else/integlyn-telops-simulator")
        rep = self.preflight(cfg=self.cfg(impostor), cwd=impostor)
        self.assertBlocked(rep, f"expected {self.expected}")

    def test_url_rewrite_of_expected_remote_blocked(self):
        other = os.path.join(self.base, "other.git")
        git(self.base, "init", "-q", "--bare", other)
        git(self.canonical, "config", f"url.{other}.insteadOf", self.github)
        self.assertBlocked(self.preflight(), "is rewritten")

    def test_incorrect_remote_blocked(self):
        git(self.canonical, "remote", "set-url", "origin", "https://github.com/example/other")
        self.assertBlocked(self.preflight(), f"expected {self.expected}")

    def test_run_from_subdirectory_of_canonical_checkout(self):
        sub = os.path.join(self.canonical, "src", "deep")
        os.makedirs(sub)
        rep = self.preflight(cwd=sub)
        self.assertPass(rep)
        self.assertEqual(rep["cwd_role"], "canonical")

    def test_push_insteadof_rewrite_blocked(self):
        git(self.canonical, "config", "url./elsewhere/evil.git.pushInsteadOf", self.github)
        self.assertBlocked(self.preflight(), "pushInsteadOf")

    def test_mismatched_push_url_blocked(self):
        git(self.canonical, "remote", "set-url", "--push", "origin", "https://github.com/evil/simulator")
        self.assertBlocked(self.preflight(), "pushes to https://github.com/evil/simulator")

    def test_other_clone_as_working_directory_blocked(self):
        other = os.path.join(self.base, "clone2")
        git(self.base, "clone", "-q", self.github, other)
        rep = self.preflight(cwd=other)
        self.assertBlocked(rep, "another repository or clone")
        self.assertEqual(rep["cwd_role"], "other-repository")


# ---------------------------------------------------------------- synchronization

class Synchronization(SyncFixture):
    def test_already_synchronized_changes_nothing(self):
        before = self.head()
        rep = self.preflight()
        self.assertPass(rep)
        self.assertEqual(rep["previous_local_main"], before)
        self.assertIn("none: already synchronized", rep["action"])
        self.assertFalse([c for c in rep["git_commands"] if c[0] in ("merge", "switch")])

    def test_behind_is_fast_forwarded_and_files_updated(self):
        old = self.head()
        new = self.publish("README.md", "v2\n")
        self.publish("added.txt", "new file\n")
        rep = self.preflight()
        self.assertPass(rep)
        self.assertEqual(rep["relation"], "behind")
        self.assertEqual(rep["previous_local_main"], old)
        self.assertNotEqual(rep["final_local_main"], new)  # two commits were published
        self.assertTrue(any(a.startswith("fast-forwarded") for a in rep["action"]))
        with open(os.path.join(self.canonical, "README.md")) as f:
            self.assertEqual(f.read(), "v2\n")
        self.assertTrue(os.path.exists(os.path.join(self.canonical, "added.txt")))
        self.assertEqual(git(self.canonical, "rev-parse", "origin/main"), self.github_main())
        self.assertEqual(git(self.canonical, "rev-list", "--merges", "--count", "HEAD"), "0")

    def test_ahead_blocked_and_local_commit_preserved(self):
        local = self.commit_in(self.canonical, "local.txt", "unpublished\n")
        rep = self.preflight()
        self.assertBlocked(rep, "unpublished commits")
        self.assertEqual(rep["relation"], "ahead")
        self.assertEqual(self.head(), local)

    def test_diverged_blocked_and_both_histories_preserved(self):
        local = self.commit_in(self.canonical, "local.txt", "unpublished\n")
        remote = self.publish("remote.txt", "published\n")
        rep = self.preflight()
        self.assertBlocked(rep, "diverged")
        self.assertEqual(self.head(), local)
        self.assertEqual(self.github_main(), remote)

    def test_dirty_tree_blocked_and_changes_preserved(self):
        self.publish("README.md", "v2\n")
        with open(os.path.join(self.canonical, "README.md"), "w") as f:
            f.write("my edit\n")
        with open(os.path.join(self.canonical, "scratch.txt"), "w") as f:
            f.write("untracked\n")
        before = self.head()
        rep = self.preflight()
        self.assertBlocked(rep, "uncommitted or untracked changes")
        self.assertEqual(self.head(), before)
        with open(os.path.join(self.canonical, "README.md")) as f:
            self.assertEqual(f.read(), "my edit\n")
        self.assertTrue(os.path.exists(os.path.join(self.canonical, "scratch.txt")))
        self.assertEqual(git(self.canonical, "stash", "list"), "")

    def test_untracked_file_alone_blocks(self):
        with open(os.path.join(self.canonical, "new.txt"), "w") as f:
            f.write("x\n")
        self.assertBlocked(self.preflight(), "?? new.txt")

    def test_in_progress_operation_blocked(self):
        with open(os.path.join(self.canonical, ".git", "MERGE_HEAD"), "w") as f:
            f.write(self.head() + "\n")
        self.assertBlocked(self.preflight(), "merge is in progress")

    def test_remote_unavailable_blocked(self):
        gone = os.path.join(self.base, "no-such-remote.git")
        git(self.canonical, "remote", "set-url", "origin", gone)
        rep = self.preflight(cfg=self.cfg(remote=gone))
        self.assertBlocked(rep, "network or remote unavailable")
        self.assertIsNone(rep["final_local_main"])

    @unittest.skipIf(os.name == "nt", "fake transport helper is a POSIX shell script")
    def test_authentication_failure_blocked(self):
        bindir = os.path.join(self.base, "bin")
        os.makedirs(bindir)
        helper = os.path.join(bindir, "git-remote-fakeauth")
        with open(helper, "w") as f:
            f.write("#!/bin/sh\necho \"fatal: Authentication failed for 'https://github.com/example/simulator/'\" >&2\n"
                    "exit 128\n")
        os.chmod(helper, 0o755)
        git(self.canonical, "remote", "set-url", "origin", "fakeauth::denied")
        with mock.patch.dict(os.environ, {"PATH": bindir + os.pathsep + os.environ["PATH"]}):
            rep = self.preflight(cfg=self.cfg(remote="fakeauth::denied"))
        self.assertBlocked(rep, "authentication or permission failure")

    def test_rewritten_github_history_blocked(self):
        self.commit_in(self.publisher, "x.txt", "x\n")
        git(self.publisher, "push", "-q", "origin", "main")
        self.preflight()  # canonical now at the published commit
        git(self.publisher, "reset", "-q", "--hard", "HEAD~1")
        self.commit_in(self.publisher, "y.txt", "y\n")
        git(self.publisher, "push", "-q", "--force", "origin", "main")
        before = self.head()
        rep = self.preflight()
        self.assertBlocked(rep, "git fetch failed")  # non-forced refspec: rewritten main is rejected
        self.assertEqual(self.head(), before)

    def test_clean_canonical_on_other_branch_switched_back_to_main(self):
        git(self.canonical, "switch", "-q", "-c", "stray")
        stray = self.commit_in(self.canonical, "stray.txt", "work\n")
        self.publish("README.md", "v2\n")
        rep = self.preflight()
        self.assertPass(rep)
        self.assertEqual(rep["canonical_branch_before"], "stray")
        self.assertEqual(git(self.canonical, "rev-parse", "stray"), stray)  # branch untouched

    def test_detached_head_blocked(self):
        git(self.canonical, "switch", "-q", "--detach", "HEAD")
        self.assertBlocked(self.preflight(), "detached HEAD")

    def test_ls_remote_suffix_match_ignored(self):
        decoy = self.commit_in(self.publisher, "decoy.txt", "x\n")
        git(self.publisher, "push", "-q", "origin", f"{decoy}:refs/heads/a/refs/heads/main")
        rep = self.preflight()
        self.assertPass(rep)
        self.assertNotEqual(rep["github_main"], decoy)

    def test_exhausted_time_budget_blocks(self):
        rep = self.preflight(mode="check", budget=1e-9)
        self.assertEqual(rep["result"], "BLOCKED")

    def test_check_mode_never_fetches_or_changes(self):
        before = self.head()
        self.publish("README.md", "v2\n")
        rep = self.preflight(mode="check")
        self.assertBlocked(rep, "run the synchronization preflight first")
        self.assertEqual(self.head(), before)
        self.assertFalse([c for c in rep["git_commands"] if c[0] in ("fetch", "merge", "switch")])
        self.preflight()
        self.assertEqual(self.preflight(mode="check")["result"], "PASS")


# ---------------------------------------------------------------- worktrees and feature continuation

class Worktrees(SyncFixture):
    def test_main_owned_by_another_worktree_blocked(self):
        git(self.canonical, "switch", "-q", "-c", "parked")
        elsewhere = os.path.join(self.base, "main-wt")
        git(self.canonical, "worktree", "add", "-q", elsewhere, "main")
        rep = self.preflight()
        self.assertBlocked(rep, "checked out in another worktree")
        self.assertEqual(git(self.canonical, "symbolic-ref", "--short", "HEAD"), "parked")

    def test_from_feature_worktree_syncs_canonical_and_preserves_feature(self):
        wt = self.add_worktree("feature/BE-9-x")
        feat = self.commit_in(wt, "feature.txt", "feature work\n")
        with open(os.path.join(wt, "wip.txt"), "w") as f:
            f.write("uncommitted\n")
        with open(os.path.join(wt, "feature.txt"), "a") as f:
            f.write("more\n")
        rep = self.preflight(cwd=wt)
        self.assertPass(rep)
        self.assertEqual(rep["cwd_role"], "linked-worktree")
        self.assertEqual(rep["feature"]["branch"], "feature/BE-9-x")
        self.assertEqual(rep["feature"]["status"], "current")
        self.assertEqual(rep["feature"]["uncommitted_changes"], 2)
        self.assertEqual(self.head(wt), feat)
        self.assertEqual(git(wt, "symbolic-ref", "--short", "HEAD"), "feature/BE-9-x")
        self.assertEqual(sorted(w["canonical"] for w in rep["worktrees"]), [False, True])

    def test_outdated_feature_blocked_but_canonical_synchronized(self):
        wt = self.add_worktree("feature/old")
        feat = self.commit_in(wt, "feature.txt", "feature work\n")
        with open(os.path.join(wt, "wip.txt"), "w") as f:
            f.write("uncommitted\n")
        self.publish("README.md", "v2\n")
        rep = self.preflight(cwd=wt)
        self.assertBlocked(rep, "behind origin/main")
        self.assertEqual(rep["feature"]["status"], "outdated-base")
        self.assertEqual((rep["feature"]["ahead"], rep["feature"]["behind"]), (1, 1))
        self.assertEqual(rep["final_local_main"], self.github_main())  # canonical still synchronized
        self.assertEqual(self.head(wt), feat)  # never rebased or merged
        self.assertTrue(os.path.exists(os.path.join(wt, "wip.txt")))
        self.assertEqual(self.preflight(cwd=wt, allow_outdated_base=True)["result"], "PASS")

    def test_resume_named_feature_from_canonical(self):
        self.add_worktree("feature/named")
        rep = self.preflight(feature="feature/named")
        self.assertPass(rep)
        self.assertEqual(rep["feature"]["status"], "current")
        self.assertTrue(rep["feature"]["worktree"].endswith("feature-named"))

    def test_missing_feature_branch_blocked(self):
        self.assertBlocked(self.preflight(feature="feature/none"), "does not exist locally")

    def test_main_is_not_a_feature(self):
        self.assertBlocked(self.preflight(feature="main"), "not a feature branch")


# ---------------------------------------------------------------- command line and guard gate

class FeaturePreparation(SyncFixture):
    def test_create_reuse_and_recover_preserve_feature_state(self):
        from worktree import prepare

        branch = "feature/scenario"
        report, tree, action = prepare(self.cfg(), self.canonical, branch)
        self.assertPass(report)
        self.assertEqual(action, "created")
        self.assertEqual(self.head(tree), self.github_main())
        (tree / "work.txt").write_text("local work")
        self.assertEqual(prepare(self.cfg(), self.canonical, branch)[1:], (tree, "reused"))
        self.assertEqual((tree / "work.txt").read_text(), "local work")
        commit = self.commit_in(tree, "work.txt", "committed work")
        git(self.canonical, "worktree", "remove", str(tree))
        self.assertEqual(prepare(self.cfg(), self.canonical, branch)[1:], (tree, "recovered"))
        self.assertEqual(self.head(tree), commit)
        self.assertEqual(self.head(), self.github_main())

    def test_cleanup_previews_and_preserves_feature_refs_and_untracked_data(self):
        from cleanup import cleanup
        from worktree import prepare
        branch = "feature/cleanup"
        _, tree, _ = prepare(self.cfg(), self.canonical, branch)
        head = self.head(tree)
        cleanup(self.cfg(), self.canonical, branch)
        self.assertTrue(tree.is_dir())
        (tree / "untracked").touch()
        with self.assertRaisesRegex(sync_main.Blocked, "untracked"):
            cleanup(self.cfg(), self.canonical, branch, head)
        self.assertTrue((tree / "untracked").is_file())
        (tree / "untracked").unlink()
        unpublished = self.commit_in(tree, "feature.txt", "unpublished")
        with self.assertRaisesRegex(sync_main.Blocked, "not reachable"):
            cleanup(self.cfg(), self.canonical, branch, unpublished)
        self.assertEqual(self.head(tree), unpublished)
        git(self.publisher, "fetch", "-q", self.canonical, branch)
        git(self.publisher, "merge", "--ff-only", "FETCH_HEAD")
        git(self.publisher, "push", "-q", "origin", "main")
        self.assertPass(self.preflight())
        from publication import lock_verification
        with lock_verification(tree):
            with self.assertRaisesRegex(sync_main.Blocked, "publication verification"):
                cleanup(self.cfg(), self.canonical, branch, unpublished)
        cleanup(self.cfg(), self.canonical, branch, unpublished)
        self.assertFalse(tree.exists())
        self.assertEqual(git(self.canonical, "rev-parse", branch), unpublished)

    def test_refuses_occupied_path_without_creating_branch(self):
        from worktree import prepare

        destination = Path(self.canonical).parent / ".telops-worktrees" / "integlyn-telops-simulator" / "feature%2foccupied"
        destination.mkdir(parents=True)
        (destination / "keep").touch()
        with self.assertRaisesRegex(sync_main.Blocked, "occupied"):
            prepare(self.cfg(), self.canonical, "feature/occupied")
        self.assertTrue((destination / "keep").is_file())


class CommandLineAndGate(SyncFixture):
    def write_config(self):
        p = os.path.join(self.base, "repository.json")
        key = "windows" if os.name == "nt" else "wsl"
        with open(p, "w") as f:
            json.dump({"repository": "integlyn-telops-simulator", "remote": {"name": "origin", "url": self.expected},
                       "baseBranch": "main", "canonicalCheckout": {key: self.canonical, "role": "main-only"}}, f)
        return p

    def cli(self, *args, cwd=None):
        r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "sync_main.py"), *args],
                           cwd=cwd or self.canonical, capture_output=True, text=True, env=clean_env(), timeout=120)
        return r.returncode, r.stdout

    def test_exit_codes_and_report(self):
        cfg = self.write_config()
        self.publish("README.md", "v2\n")
        rc, out = self.cli("--config", cfg)
        self.assertEqual(rc, 0, out)
        for field in ("Canonical repository path", "Current working directory", "Canonical branch",
                      "Expected GitHub remote", "Previous local main SHA", "GitHub main SHA",
                      "Final local main SHA", "Synchronization action", "Worktrees", "Result"):
            self.assertIn(field, out)
        self.assertIn(self.github_main(), out)
        rc, out = self.cli("--config", cfg, "--json")
        self.assertEqual(json.loads(out)["result"], "PASS")
        self.commit_in(self.canonical, "local.txt", "x\n")
        rc, out = self.cli("--config", cfg)
        self.assertEqual(rc, 1)
        self.assertIn("BLOCKED", out)
        rc, out = self.cli("--config", os.path.join(self.base, "missing.json"))
        self.assertEqual(rc, 2)
        self.assertIn("BLOCKED", out)

    def guard(self, cmd, cwd=None):
        env = clean_env(TELOPS_PROJECT_DIR=self.canonical, TELOPS_REPOSITORY_CONFIG=self.write_config(),
                        TELOPS_GUARD_SCRATCH_DIRS=self.base)
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd},
                   "cwd": cwd or self.canonical}
        p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "guard.py")], input=json.dumps(payload),
                           capture_output=True, text=True, env=env, timeout=60)
        if p.returncode == 2:
            return "deny", p.stderr
        return ("ask" if p.stdout.strip() else "allow"), p.stdout

    def test_gate_allows_branches_from_synchronized_main_only(self):
        self.publish("README.md", "v2\n")
        self.preflight()
        sha = self.github_main()
        for cmd in (f"git worktree add -b feature/a .worktrees/a {sha}",
                    "git worktree add -b feature/a .worktrees/a", "git branch feature/a main",
                    "git branch --list", "git checkout main", "git worktree list"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.guard(cmd)[0], "deny", cmd)
        for cmd in ("git checkout -b feature/a HEAD~1", "git branch feature/a HEAD~1",
                    "git worktree add -b feature/a .worktrees/a HEAD~1"):
            with self.subTest(cmd=cmd):
                verdict, msg = self.guard(cmd)
                self.assertEqual(verdict, "deny", cmd)
                self.assertTrue("not at the synchronized main" in msg or "main-only" in msg, msg)
        for cmd in ("git checkout -b feature/a", "git switch -c feature/a origin/main",
                    "git checkout -f -b feature/a"):  # deny must win over the force-checkout ask
            with self.subTest(cmd=cmd):
                verdict, msg = self.guard(cmd)
                self.assertEqual(verdict, "deny", cmd)
                self.assertIn("main-only", msg)
        for cmd in ("git switch --orphan x", "git checkout --orphan x",
                    "git worktree add --orphan -b x .worktrees/x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard(cmd)[0], "deny", cmd)
        verdict, msg = self.guard("git checkout -f -b feature/a HEAD~1")
        self.assertEqual(verdict, "deny")

    def test_secret_written_into_nested_feature_worktree_denied(self):
        wt = self.add_worktree("feature/s")
        secret = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIB\n"
        env = clean_env(TELOPS_PROJECT_DIR=self.canonical, TELOPS_GUARD_SCRATCH_DIRS=self.base)
        for target in (os.path.join(wt, "appsettings.json"), os.path.join(wt, "src", "new", "a.json")):
            with self.subTest(target=target):
                payload = {"hook_event_name": "PreToolUse", "tool_name": "Write",
                           "tool_input": {"file_path": target, "content": secret}, "cwd": self.canonical}
                p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "guard.py")],
                                   input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(p.returncode, 2, p.stderr)
        p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "guard.py")], input=json.dumps(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": self.canonical,
             "tool_input": {"command": f"printf '%s' '{secret}' > {(Path(wt) / 'key.txt').as_posix()}"}}),
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 2, p.stderr)

    def test_gate_denies_until_preflight_ran(self):
        self.publish("README.md", "v2\n")  # canonical is now behind GitHub
        verdict, msg = self.guard("git worktree add -b feature/a .worktrees/a")
        self.assertEqual(verdict, "deny")
        self.assertIn("sync_main.py", msg)
        self.preflight()
        self.assertNotEqual(self.guard("git worktree add -b feature/a .worktrees/a")[0], "deny")

    def test_gate_from_feature_worktree_and_other_clone(self):
        wt = self.add_worktree("feature/w")
        self.assertNotEqual(self.guard("git switch -c feature/z origin/main", cwd=wt)[0], "deny")
        self.assertNotEqual(self.guard(f"git -C {Path(self.canonical).as_posix()} worktree add -b feature/v "
                                       ".worktrees/v", cwd=wt)[0], "deny")
        self.assertEqual(self.guard("git switch -c feature/z", cwd=wt)[0], "allow")  # HEAD == main
        other = os.path.join(self.base, "clone2")
        git(self.base, "clone", "-q", self.github, other)
        verdict, msg = self.guard("git checkout -b feature/q", cwd=other)
        self.assertEqual(verdict, "deny")
        self.assertIn("another repository or clone", msg)

    def test_gate_follows_cd_and_dash_c(self):
        wt = self.add_worktree("feature/c")
        verdict, msg = self.guard(f"cd {Path(self.canonical).as_posix()} && git switch -c evil", cwd=wt)
        self.assertEqual(verdict, "deny")
        self.assertIn("main-only", msg)
        self.assertNotEqual(self.guard("cd .worktrees/feature-c && git switch -c feature/d")[0], "deny")
        self.assertEqual(self.guard('cd "$SOMEWHERE" && git switch -c feature/e')[0], "deny")
        self.assertEqual(self.guard(f"git -C {Path(wt).as_posix()} -C .. checkout -b feature/f")[0], "deny")
        for cmd in (f"cd {Path(self.canonical).as_posix()} && bash -c 'git switch -c evil'",
                    f"cd {Path(self.canonical).as_posix()} && eval 'git switch -c evil'",
                    f"GIT_DIR={Path(self.canonical).as_posix()}/.git GIT_WORK_TREE={Path(self.canonical).as_posix()} git switch -c evil",
                    f"export GIT_DIR={Path(self.canonical).as_posix()}/.git; git switch -c evil",
                    f"git --git-dir={Path(self.canonical).as_posix()}/.git switch -c evil",
                    f"cd {Path(self.canonical).as_posix()} && xargs git switch -c <<< evil",
                    "git -c alias.nb='checkout -b' nb evil main~1"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard(cmd, cwd=wt)[0], "deny", cmd)
        git(self.canonical, "config", "alias.nb", "checkout -b")
        git(self.canonical, "config", "alias.shnb", "!git checkout -b")
        for cmd in ("git nb evil2 main~1", "git shnb evil3"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard(cmd, cwd=wt)[0], "deny", cmd)
        git(self.canonical, "config", "alias.broken", 'checkout -b "x')
        for cmd in ("git broken", "git broken && git stash drop"):  # malformed alias: deny, never fail open
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard(cmd, cwd=wt)[0], "deny", cmd)
        self.assertNotEqual(self.guard("bash -c 'git switch -c feature/g'", cwd=wt)[0], "deny")
        self.assertNotEqual(self.guard("git checkout -b feature/h -- README.md", cwd=wt)[0], "deny")

    def test_gate_parses_all_branch_creating_forms(self):
        wt = self.add_worktree("feature/p")
        self.commit_in(wt, "p.txt", "feature commit\n")  # HEAD of wt is no longer main
        denied = ["git checkout -bfoo main~1", "git checkout -fb foo", "git switch -cfoo",
                  "git switch --create=foo main~1", "git worktree add -bfoo ../x main~1",
                  "git worktree add ../implicit-new", "git branch -c feature/p copy-of-p",
                  "git branch --copy copy-of-p", "git update-ref refs/heads/newref main~1",
                  "git fetch origin main:new-local", "git fetch . HEAD:refs/heads/new-local2",
                  "git checkout --orphan=o", "git update-ref -m msg refs/heads/evil main~1",
                  "git pull origin main:evil-pull", "git push . main~1:refs/heads/evil-push"]
        for cmd in denied:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.guard(cmd, cwd=wt)[0], "deny", cmd)
        allowed = ["git switch -c foo origin/main", "git worktree add ../existing feature/p~0",
                   "git worktree add --detach ../det", "git fetch origin main:refs/remotes/origin/main",
                   "git update-ref refs/heads/feature/p HEAD", "git checkout -t origin/main"]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.guard(cmd, cwd=wt)[0], "deny", cmd)

    def test_gate_fails_closed_on_malformed_configuration(self):
        bad = os.path.join(self.base, "bad.json")
        with open(bad, "w") as f:
            json.dump({"repository": "r", "remote": {"name": "origin", "url": 5}, "baseBranch": "main",
                       "canonicalCheckout": {"wsl": 7, "windows": 8, "role": "main-only"}}, f)
        env = clean_env(TELOPS_PROJECT_DIR=self.canonical, TELOPS_REPOSITORY_CONFIG=bad,
                        TELOPS_GUARD_SCRATCH_DIRS=self.base)
        p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "guard.py")], input=json.dumps(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": self.canonical,
             "tool_input": {"command": "git worktree add -b feature/a .worktrees/a"}}),
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 2, p.stderr)
        with self.assertRaises(sync_main.ConfigError):
            sync_main.load_config(bad)

    def test_gate_ignores_unrelated_repositories(self):
        unrelated = os.path.join(self.base, "unrelated")
        git(self.base, "init", "-q", "-b", "main", unrelated)
        git(unrelated, "remote", "add", "origin", "https://github.com/example/unrelated")
        self.assertNotEqual(self.guard("git checkout -b x", cwd=unrelated)[0], "deny")
        self.assertNotEqual(self.guard("git -c alias.st=status st", cwd=unrelated)[0], "deny")


if __name__ == "__main__":
    unittest.main()
