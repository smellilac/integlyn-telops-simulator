"""Regression coverage for simulator-specific .NET gates."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import verify


class ApplicationGate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_absence_is_reported_as_not_applicable(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("verify.run") as run:
            self.assertTrue(verify.application_checks(self.root, {}))
        self.assertIn("NOT APPLICABLE", output.getvalue())
        self.assertNotIn("PASSED", output.getvalue())
        run.assert_not_called()

    def test_restore_build_tests_and_format(self):
        (self.root / "Simulator.Tests.csproj").write_text("<IsTestProject>true</IsTestProject>")
        calls = []

        def run(command, *_):
            calls.append(command)
            if command[1] == "test":
                results = Path(command[command.index("--results-directory") + 1])
                (results / "fixture.trx").write_text('<TestRun><Counters executed="1" /></TestRun>')
            return True, ""

        with patch("verify.run", side_effect=run):
            self.assertTrue(verify.application_checks(self.root, {}))
        self.assertEqual([cmd[1] for cmd in calls], ["restore", "build", "test", "format"])
        for command, flag in zip(calls, ["--locked-mode", "--no-restore", "--no-build",
                                         "--verify-no-changes"], strict=True):
            self.assertIn(flag, command)

    def test_missing_docker_blocks_discovered_container_tests(self):
        (self.root / "Simulator.Tests.csproj").write_text('<PackageReference Include="Testcontainers"/>\n<IsTestProject>true</IsTestProject>')
        with patch("verify.run", return_value=(True, "")):
            self.assertFalse(verify.application_checks(self.root, {"TELOPS_VERIFY_SKIP_DOCKER": "1"}))

    def test_multiple_solutions_block_without_running_dotnet(self):
        for name in ("One.sln", "Two.slnx", "Simulator.csproj"):
            (self.root / name).touch()
        with patch("verify.run") as run:
            self.assertFalse(verify.application_checks(self.root, {}))
        run.assert_not_called()

    def test_solution_omitting_application_project_blocks_build(self):
        for name in ("Simulator.slnx", "Simulator.csproj"):
            (self.root / name).touch()
        with patch("verify.run", return_value=(True, "No projects found")) as run:
            self.assertFalse(verify.application_checks(self.root, {}))
        self.assertEqual(run.call_args.args[0], ["dotnet", "sln", "Simulator.slnx", "list"])

    def test_vstest_cannot_pass_without_execution_evidence(self):
        (self.root / "Simulator.Tests.csproj").write_text("<IsTestProject>true</IsTestProject>")
        with patch("verify.run", return_value=(True, "")):
            self.assertFalse(verify.application_checks(self.root, {}))

    def test_mtp_receives_minimum_test_count(self):
        with patch("verify.run", return_value=(True, "")) as run:
            self.assertTrue(verify.run_tests("tests.csproj", True, self.root, {}, 7)[0])
        self.assertEqual(run.call_args.args[0][-3:], ["--", "--minimum-expected-tests", "1"])
