"""Exercise Codex hook payloads without invoking GitHub, .NET or Docker."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import adapter
import publication
from native_tools import executable
from sync_main import ConfigError


class HookTests(unittest.TestCase):
    def hook(self, cwd, command, tool="Bash", event="PreToolUse", **fields):
        data = {"cwd": str(cwd), "hook_event_name": event, "tool_name": tool,
                "tool_input": {"command": command}, **fields}
        return subprocess.run([sys.executable, "-B", str(Path(adapter.__file__))],
                              input=json.dumps(data), text=True, capture_output=True, timeout=30)

    def test_credentials_protected_before_creation(self):
        for name in (".aws/config", ".env", ".env.local", ".env.production", ".env.staging",
                     ".env.development", ".env.test", "secrets.json", "test data.secrets.json",
                     "a.pfx", "a.p12", "key file.key", "a.pem", "id_rsa", "id_ed25519"):
            path = "nested/" + name
            with self.subTest(path=path):
                self.assertTrue(adapter.guard._is_secret_path(path, "."))
                self.assertEqual(adapter.patch_decision("*** Add File: " + path, ".", False)[0], "deny")
        self.assertFalse(adapter.guard._is_secret_path(".env.example", "."))

    @unittest.skipUnless(os.name == "nt", "requires native PowerShell")
    def test_bash_wrapper_requires_one_literal_check(self):
        self.assertEqual(adapter.windows_commands("bash -lc 'git status --short'"), [["git", "status", "--short"]])
        for command in ("bash", "bash -c 'git status --short; whoami'", "bash -lc 'cat .env'",
                        "bash -c 'git push origin main'", "bash -c '$(whoami)'",
                        "bash -c 'git status --short' extra", "bash -c 'docker version' | Out-String",
                        "./bash.exe -c 'docker version'", "bash -c $cmd"):
            with self.subTest(command=command), self.assertRaises(adapter.ShellRejected):
                adapter.windows_commands(command)

    def test_trusted_patch_is_bound_to_one_feature(self):
        with tempfile.TemporaryDirectory() as tmp:
            canonical = Path(tmp).resolve() / "repo"
            parent = canonical.parent / ".telops-worktrees" / canonical.name
            a, b = parent / "fix%2fa", parent / "fix%2fb"
            for tree in (canonical, a, b):
                tree.mkdir(parents=True)
            def branch(tree, *args):
                return "main" if tree == canonical else tree.name.replace("%2f", "/")
            with (patch("adapter.load_config", return_value={"canonical": str(canonical)}),
                  patch("adapter.project_worktree", side_effect=str),
                  patch("adapter.git", side_effect=branch), patch.dict(os.environ)):
                first = f"*** Add File: {a}/new/doc.md"
                self.assertIsNone(adapter.patch_decision(first, canonical, True))
                for command in ("*** Add File: file", f"*** Add File: {a}/.git/config",
                                first + f"\n*** Move to: {b}/file", f"*** Add File: {a}/../other"):
                    with self.assertRaises(adapter.ShellRejected):
                        adapter.patch_decision(command, canonical, True)

    def test_git_credential_operands(self):
        for command in ("git diff --no-index .env ordinary", "git show HEAD:id_rsa",
                        "git config --file=example.key --list"):
            with self.subTest(command=command):
                self.assertEqual(adapter.guard.bash_decision(command, str(publication.ROOT))[0], "deny")
                self.assertEqual(self.hook(publication.ROOT, command, "exec_command").returncode, 2)

    def test_shell_guard_allows_reads_and_blocks_forced_push_and_secret_dump(self):
        with tempfile.TemporaryDirectory() as cwd:
            self.assertEqual(self.hook(cwd, "git status --short").returncode, 0)
            for command in ("git push --force origin work", "gh auth token",
                            "dotnet ef database update", "gh pr merge 1"):
                with self.subTest(command=command):
                    self.assertEqual(self.hook(cwd, command).returncode, 2)

    @unittest.skipUnless(os.name == "nt", "requires Windows executable lookup")
    def test_native_tool_lookup_ignores_relative_path_entries(self):
        with tempfile.TemporaryDirectory() as installed:
            expected = Path(installed) / "fixture-tool.exe"
            expected.touch()
            with patch.dict(os.environ, {"PATH": f".{os.pathsep}{installed}"}):
                self.assertEqual(Path(executable("fixture-tool")), expected)
                self.assertEqual(os.environ["NoDefaultCurrentDirectoryInExePath"], "1")

    @unittest.skipUnless(os.name == "nt", "requires native PowerShell")
    def test_powershell_checks_literal_paths_and_rejects_dynamic_commands(self):
        command = r'git -C "C:\Projects\with spaces" status --short'
        self.assertEqual(adapter.powershell_command(command),
                         [["git", "-C", r"C:\Projects\with spaces", "status", "--short"]])
        with tempfile.TemporaryDirectory() as cwd:
            (Path(cwd) / ".env").write_text("FIXTURE=synthetic")
            self.assertEqual(self.hook(cwd, "Get-Content -LiteralPath .env").returncode, 2)
            self.assertEqual(self.hook(cwd, 'Select-String -Path .ENV -Pattern "fixture"').returncode, 2)
            self.assertTrue(adapter.guard._is_secret_path(".NuGet/NUGET/NUGET.CONFIG", cwd))
        self.assertEqual(self.hook(publication.ROOT, "Get-Content Env:GH_TOKEN").returncode, 2)
        self.assertEqual(self.hook(publication.ROOT, '& $command "status"').returncode, 2)
        self.assertEqual(self.hook(publication.ROOT, "Set-Content file.txt value").returncode, 2)

    @unittest.skipUnless(os.name == "nt", "requires native PowerShell")
    def test_diagnostic_pipelines_check_every_stage(self):
        commands = adapter.powershell_command(
            "$PSVersionTable.PSVersion; $PWD.Path; $env:PATH; "
            "Get-Command pwsh.exe,python.exe | Select-Object Name,Source | Sort-Object Name | Format-Table")
        self.assertEqual(commands, [["$PSVersionTable.PSVersion"], ["$PWD.Path"], ["$env:PATH"],
                                    ["Get-Command", "pwsh.exe", "python.exe"],
                                    ["Select-Object", "Name", "Source"], ["Sort-Object", "Name"], ["Format-Table"]])
        for command in ("git push --force origin work | Out-String", "gh auth token | Select-Object -First 1",
                        "Get-Command git | Where-Object { $_ }", "Get-Command git | Select-Object $(gh auth token)",
                        "Get-Command git | Out-String > file", "$env:GH_TOKEN", "Get-Content $env:PATH",
                        "Get-ChildItem | Select-Object -ExpandProperty FullName | Get-Content",
                        "Get-Command git,$(gh auth token)", "Get-Command git; Set-Content x y"):
            with self.subTest(command=command):
                self.assertEqual(self.hook(publication.ROOT, command, "PowerShell").returncode, 2)

    @unittest.skipUnless(os.name == "nt", "requires native PowerShell")
    def test_diagnostics_cannot_accompany_verified_push(self):
        state = {"branch": "fix/fixture", "head": "a" * 40}
        push = f"git push origin {state['head']}:refs/heads/{state['branch']}"
        for command in (f"$PSHOME; {push}", f"{push}; $PSHOME"):
            data = {"hook_event_name": "PreToolUse", "cwd": str(publication.ROOT),
                    "tool_name": "PowerShell", "tool_input": {"command": command}}
            with (patch("adapter.json.load", return_value=data),
                  patch("adapter.verified_snapshot", return_value=state),
                  patch("adapter.block", return_value=2) as blocked):
                self.assertEqual(adapter.main(), 2)
                self.assertIn("standalone", blocked.call_args.args[0])

    @unittest.skipUnless(os.name == "nt", "requires native PowerShell")
    def test_windows_pretool_reports_safe_json(self):
        # A temporary export need not be a registered simulator worktree.
        data = {"hook_event_name": "PreToolUse", "cwd": str(publication.ROOT),
                "tool_name": "exec_command", "tool_input": {"cmd": "Get-Content Env:PRIVATE_FIXTURE"}}
        with (patch("adapter.json.load", return_value=data),
              patch("adapter.sys.argv", ["adapter.py", "--pre-tool-use"]),
              patch("builtins.print") as output):
            self.assertEqual(adapter.entrypoint(), 0)
        decision = json.loads(output.call_args.args[0])
        self.assertEqual(decision["decision"], "block")
        self.assertIn("provider", decision["reason"])
        self.assertNotIn("PRIVATE_FIXTURE", decision["reason"])
        data.update(tool_name="apply_patch", tool_input={"patch": "*** Update File: tests/PRIVATE_FIXTURE.verified.json"})
        with (patch("adapter.json.load", return_value=data),
              patch("adapter.sys.argv", ["adapter.py", "--pre-tool-use"]),
              patch("builtins.print") as output):
            self.assertEqual(adapter.entrypoint(), 0)
        self.assertEqual(len(output.call_args_list), 2)
        self.assertNotIn("PRIVATE_FIXTURE", str(output.call_args_list))
        self.assertEqual(json.loads(output.call_args.args[0])["decision"], "block")

    def test_invalid_trusted_configuration_blocks_the_hook(self):
        data = {"hook_event_name": "PreToolUse", "cwd": str(publication.ROOT), "tool_name": "Bash"}
        with (patch("adapter.load_config", side_effect=ConfigError("configuration unavailable")),
              patch("adapter.json.load", return_value=data),
              patch("adapter.sys.argv", ["adapter.py", "--trusted-hook"])):
            self.assertEqual(adapter.entrypoint(), 2)

    def test_patch_checks_every_path_and_added_content(self):
        root = publication.ROOT
        good = "*** Begin Patch\n*** Add File: docs/example.md\n+Example\n*** End Patch"
        self.assertEqual(self.hook(root, good, "apply_patch").returncode, 0)
        protected = good.replace("*** End Patch", "*** Add File: tests/demo.verified.json\n+{}\n*** End Patch")
        self.assertEqual(self.hook(root, protected, "apply_patch").returncode, 2)
        move = "*** Begin Patch\n*** Update File: docs/foo.md\n*** Move to: src/obj/generated.cs\n@@\n-a\n+b\n*** End Patch"
        self.assertEqual(self.hook(root, move, "apply_patch").returncode, 2)
        self.assertEqual(self.hook(root, "bad patch", "apply_patch").returncode, 2)

    def test_stop_requests_explicit_verification_in_feature_tree(self):
        data = {"hook_event_name": "Stop", "cwd": "/tmp"}
        with (patch("adapter.json.load", return_value=data),
              patch("adapter.git", return_value="/tmp"),
              patch("adapter.verified_snapshot", return_value=None),
              patch("builtins.print") as output):
            self.assertEqual(adapter.main(), 0)
        self.assertIn("explicit simulator checks", output.call_args.args[0])

    def test_subagent_stop_releases_project_reviewers_only(self):
        data = {"hook_event_name": "SubagentStop", "cwd": "/tmp", "agent_type": "security-reviewer"}
        with (patch("adapter.json.load", return_value=data),
              patch("adapter.git", return_value="/tmp") as git,
              patch("adapter.verified_snapshot", return_value=None),
              patch("builtins.print")):
            self.assertEqual(adapter.main(), 0)
            git.assert_not_called()
            data["agent_type"] = "worker"
            self.assertEqual(adapter.main(), 0)
            git.assert_called_once()

    def test_format_reminder_for_patch_target(self):
        run = self.hook("/tmp", "*** Add File: A.cs\n+x", "apply_patch", event="PostToolUse")
        self.assertEqual(run.returncode, 0)
        self.assertIn("whitespace formatter", json.loads(run.stdout)["systemMessage"])

    def test_publication_tools_use_shell_gate(self):
        for command, tool in (("gh api --method POST repos/fixture/pulls", "Bash"),
                              ("ignored", "mcp__github__create_pull_request")):
            self.assertEqual(self.hook(publication.ROOT, command, tool).returncode, 2)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.git("init", "--initial-branch=chore/fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.commit("base.md")
        self.base = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("remote", "add", "origin", "https://github.com/smellilac/integlyn-telops-simulator")
        self.commit("feature.md")

    def git(self, *args):
        return publication.git(self.cwd, *args)

    def commit(self, path):
        (self.cwd / path).write_text("fixture")
        self.git("add", path)
        self.git("commit", "-m", path)

    def decision(self, command):
        with patch.object(adapter.guard, "shell_policy", adapter.publication_policy(command)):
            return adapter.guard.bash_decision(command, self.cwd)

    def test_failed_checks_block_push_and_pr_creation(self):
        push = f"git push origin {self.git('rev-parse', 'HEAD')}:refs/heads/chore/fixture"
        with patch("publication.run_checks", side_effect=ValueError("test failed")):
            with self.assertRaisesRegex(ValueError, "test failed"):
                publication.check(self.cwd, self.base)
        self.assertIn("publication verification", self.decision(push)[1])
        with self.assertRaisesRegex(ValueError, "no publication verification"):
            publication.open_pr(self.cwd, "Title", Path("/tmp/fixture"))
        publication.check(self.cwd, self.base)
        self.assertIsNone(self.decision(push))
        for command in (f"bash -c '{push}'",
                        "bash -c 'gh pr create --title fixture'",
                        "bash -c 'gh pr new --title fixture'",
                        "bash -c 'gh api --method POST repos/fixture/pulls'"):
            self.assertEqual(self.decision(command)[0], "deny")
        self.commit("more.md")
        self.assertIn("publication verification", self.decision(push)[1])

    def test_pr_verifies_remote_before_and_after_creation(self):
        publication.check(self.cwd, self.base)
        head = self.git("rev-parse", "HEAD")
        url = "https://github.com/smellilac/integlyn-telops-simulator"
        remote = f"{head}\trefs/heads/chore/fixture"
        actual_git = publication.git
        metadata = {"state": "OPEN", "isDraft": False, "isCrossRepository": False,
                    "headRefOid": head, "headRefName": "chore/fixture", "baseRefName": "main"}

        def github_git(cwd, *args):
            if args[:2] == ("ls-remote", "--get-url"):
                return url
            if args[:2] == ("ls-remote", "--exit-code"):
                return remote
            return actual_git(cwd, *args)

        actual_run = subprocess.check_output

        def run(cmd, **kwargs):
            if Path(cmd[0]).stem == "gh" and cmd[1:3] == ["pr", "create"]:
                return url + "/pull/1"
            if Path(cmd[0]).stem == "gh" and cmd[1:3] == ["pr", "view"]:
                return json.dumps(metadata)
            return actual_run(cmd, **kwargs)

        with (patch("publication.git", side_effect=github_git),
              patch("publication.subprocess.check_output", side_effect=run)):
            publication.open_pr(self.cwd, "Fixture title", Path("/tmp/body"))
            metadata["headRefOid"] = self.base
            with self.assertRaisesRegex(ValueError, "PR does not match"):
                publication.open_pr(self.cwd, "Fixture title", Path("/tmp/body"))
            remote = f"{self.base}\trefs/heads/chore/fixture"
            with self.assertRaisesRegex(ValueError, "head differs"):
                publication.open_pr(self.cwd, "Fixture title", Path("/tmp/body"))

    def test_app_checks_ignore_interactive_filters_and_block_failed_checks(self):
        env = {"TELOPS_VERIFY_SKIP_DOCKER": "1", "TELOPS_VERIFY_TEST_FILTER": "--exclude-fixture"}
        with (patch.dict(os.environ, env),
              patch("publication.verify.application_checks", return_value=False) as checks):
            with self.assertRaisesRegex(ValueError, "applicable"):
                publication.run_checks(self.cwd, ["src/Fixture.cs"])
        self.assertTrue(env.keys().isdisjoint(checks.call_args.args[1]))

    def test_commit_export_cannot_hide_a_tracked_file(self):
        (self.cwd / ".gitattributes").write_text("feature.md export-ignore\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-m", "fixture export attribute")
        with tempfile.TemporaryDirectory() as target:
            with self.assertRaisesRegex(ValueError, "missing file"):
                publication.export_commit(self.cwd, self.git("rev-parse", "HEAD"), Path(target))

    def test_second_verification_cannot_use_the_same_worktree(self):
        with publication.lock_verification(self.cwd):
            with self.assertRaisesRegex(ValueError, "verification is active"):
                publication.check(self.cwd, self.base)

    def test_dirty_worktree_and_wrong_base_do_not_verify(self):
        with self.assertRaisesRegex(ValueError, "merge base"):
            publication.check(self.cwd, "wrong")
        (self.cwd / "untracked").touch()
        with self.assertRaisesRegex(ValueError, "clean"):
            publication.check(self.cwd, self.base)


if __name__ == "__main__":
    unittest.main()
