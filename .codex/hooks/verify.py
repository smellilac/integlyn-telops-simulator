#!/usr/bin/env python3
"""Stop / SubagentStop verification gate for the TelOps Simulator.

Shared .NET restore, build, format and test gates. The Codex Stop adapter
reports the need for explicit verification without running candidate code.
Publication runs these gates against an isolated export of the exact commit.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_tools import executable

DEADLINE_SECONDS = 840
SKIP_DIRS = {"bin", "obj", ".git", ".worktrees", ".vs", "TestResults", "artifacts"}
PASSED, FAILED, SKIPPED, BLOCKED = "PASSED", "FAILED", "SKIPPED", "BLOCKED"
NOT_APPLICABLE = "NOT APPLICABLE"

BUILD_ENV = {
    "MSBUILDDISABLENODEREUSE": "1",
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    "DOTNET_NOLOGO": "1",
    "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    # Snapshot testing (Verify): never open diff tools or touch the clipboard.
    "DiffEngine_Disabled": "true",
    "Verify_DisableClipboard": "true",
    "CI": "true",
}


def git(cwd, env, *args):
    """stdout of a git command, or None when git fails or is unavailable."""
    try:
        r = subprocess.run([executable("git"), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def state_file(cwd, env):
    gitdir = git(cwd, env, "rev-parse", "--absolute-git-dir")
    if gitdir and os.path.isdir(gitdir.strip()):
        return os.path.join(gitdir.strip(), "telops-verify-state.json")  # per worktree, private
    h = hashlib.sha256(cwd.encode()).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), f"telops-simulator-verify-{h}.json")


def load_state(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(p, s):
    try:
        with open(p, "w") as f:
            json.dump(s, f)
    except Exception:
        pass


def walk_projects(cwd):
    for root, dirs, files in os.walk(cwd):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(".csproj"):
                yield os.path.join(root, f)


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def is_test_project(txt):
    return bool(re.search(r"<IsTestProject>\s*true|Microsoft\.NET\.Test\.Sdk|xunit|NUnit|MSTest|TUnit", txt, re.I))


def needs_docker(project, txt):
    """Direct Testcontainers reference, or one restored transitively (shared test projects, props)."""
    if re.search(r"Include=\"Testcontainers", txt):
        return True
    assets = os.path.join(os.path.dirname(project), "obj", "project.assets.json")
    # Resolved libraries are keyed "Name/version"; centralPackageVersions lists
    # every pinned package without a slash and must not count.
    return bool(re.search(r'"Testcontainers(\.[A-Za-z0-9]+)*/\d', read_text(assets)))


def find_targets(cwd, env):
    """Return (build target or None, unit test projects, docker test projects)."""
    projects = sorted(walk_projects(cwd))
    explicit = env.get("TELOPS_SOLUTION")
    if explicit and os.path.exists(os.path.join(cwd, explicit)):
        build = explicit
    else:
        sols = sorted(n for n in os.listdir(cwd) if n.endswith((".slnx", ".sln")))
        build = sols[0] if len(sols) == 1 else None
        if not sols and len(projects) == 1:
            build = os.path.relpath(projects[0], cwd)
    if build is None and not projects:
        return None, [], []
    unit, docker = [], []
    for p in projects:
        txt = read_text(p)
        if is_test_project(txt):
            (docker if needs_docker(p, txt) else unit).append(os.path.relpath(p, cwd))
    return build, unit, docker


def uses_testing_platform(cwd):
    """True when global.json selects Microsoft.Testing.Platform for dotnet test."""
    try:
        with open(os.path.join(cwd, "global.json"), encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("test", {}).get("runner", "")).lower() == "microsoft.testing.platform"
    except Exception:
        return False


def docker_available(env, timeout):
    if env.get("TELOPS_VERIFY_SKIP_DOCKER") == "1":
        return False, "TELOPS_VERIFY_SKIP_DOCKER=1"
    try:
        r = subprocess.run([executable("docker"), "info", "--format", "{{.ServerVersion}}"], env=env,
                           capture_output=True, text=True, timeout=max(5, min(timeout, 30)))
    except FileNotFoundError:
        return False, "docker CLI not found on PATH"
    except subprocess.TimeoutExpired:
        return False, "docker info timed out"
    if r.returncode != 0 or not r.stdout.strip():
        return False, "no Docker engine answered `docker info`"
    return True, f"Docker {r.stdout.strip()}"


def significant(output, limit=25):
    keep = []
    rx = re.compile(
        r"\berror\b|: error [A-Z]+\d+|\bFailed\b|\[FAIL\]|^failed |failed:|Assert\.|Exception:|"
        r"Build FAILED|Test Run Failed|WHITESPACE|Unhandled|timed out|zero tests ran",
        re.IGNORECASE,
    )
    for line in output.splitlines():
        if rx.search(line):
            s = line.strip()
            if s and s not in keep:
                keep.append(s[:400])
            if len(keep) >= limit:
                break
    return keep


def run(cmd, cwd, env, timeout):
    if timeout <= 5:
        return False, f"error: verification deadline ({DEADLINE_SECONDS}s) reached before `{' '.join(cmd)}`"
    try:
        r = subprocess.run([executable(cmd[0]), *cmd[1:]], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, r.stdout + "\n" + r.stderr
    except subprocess.TimeoutExpired:
        return False, f"error: `{' '.join(cmd)}` timed out after {int(timeout)}s (shared deadline)"
    except FileNotFoundError:
        return False, "error: dotnet SDK not found on PATH"


def run_tests(project, mtp, cwd, env, timeout):
    if mtp:
        return run(["dotnet", "test", "--project", project, "--no-build", "-c", "Debug",
                    "--", "--minimum-expected-tests", "1"], cwd, env, timeout)

    with tempfile.TemporaryDirectory(prefix="sim-test-results-") as directory:
        cmd = ["dotnet", "test", project, "--no-build", "-c", "Debug", "--logger", "trx",
               "--results-directory", directory]
        ok, output = run(cmd, cwd, env, timeout)
        if not ok:
            return False, output
        try:
            counters = [ET.parse(report).find(".//{*}Counters")
                        for report in sorted(Path(directory).glob("*.trx"))]
            if counters and all(counter is not None and int(counter.get("executed", 0)) > 0
                                for counter in counters):
                return True, output
        except (ET.ParseError, OSError, ValueError):
            pass
        return False, output + "\nerror: VSTest produced no evidence that tests ran"

def verify(cwd, env, build, started):
    """Run all phases. Returns (results, failure_detail)."""
    results = []          # (phase, status, note)
    failure = None        # (phase, cmd, output)

    def remaining():
        return DEADLINE_SECONDS - (time.monotonic() - started)

    def run_all(phase, cmds):
        nonlocal failure
        for cmd in cmds:
            ok, out = run(cmd, cwd, env, remaining())
            if not ok:
                failure = (phase, " ".join(cmd), out)
                results.append((phase, FAILED, " ".join(cmd)))
                return False
        results.append((phase, PASSED, f"{len(cmds)} command(s)"))
        return True

    def test_all(phase, projects):
        nonlocal failure
        for project in projects:
            ok, output = run_tests(project, mtp, cwd, env, remaining())
            if not ok:
                failure = (phase, project, output)
                results.append((phase, FAILED, project))
                return
        results.append((phase, PASSED, f"{len(projects)} project(s)"))

    mtp = uses_testing_platform(cwd)
    if not run_all("restore", [["dotnet", "restore", build, "--locked-mode"]]):
        return results, failure
    # Restore resolves transitive Testcontainers references. Build each project
    # so a solution configuration cannot silently skip a project.
    unit, docker = find_targets(cwd, env)[1:]
    projects = sorted(os.path.relpath(path, cwd) for path in walk_projects(cwd))
    commands = [["dotnet", "build", project, "--no-restore", "-c", "Debug", "-nodeReuse:false",
                 "-nologo", "-clp:ErrorsOnly;Summary"] for project in projects]
    if not run_all("build", commands):
        for phase in ("unit-tests", "docker-tests", "format"):
            results.append((phase, SKIPPED, "build failed"))
        return results, failure

    if unit:
        test_all("unit-tests", unit)
    else:
        results.append(("unit-tests", NOT_APPLICABLE, "no test projects without Docker"))

    if not docker:
        results.append(("docker-tests", NOT_APPLICABLE, "no Docker-dependent test projects"))
    elif failure:
        results.append(("docker-tests", SKIPPED, "earlier phase failed"))
    else:
        ok, why = docker_available(env, remaining())
        if ok:
            test_all("docker-tests", docker)
        else:
            results.append(("docker-tests", BLOCKED, why))

    if failure:
        results.append(("format", SKIPPED, "earlier phase failed"))
    else:
        run_all("format", [["dotnet", "format", build, "--no-restore",
                            "--verify-no-changes", "--severity", "warn"]])
    return results, failure


def table(results):
    return "; ".join(f"{p} {s}" + (f" ({n})" if s in (BLOCKED, SKIPPED, NOT_APPLICABLE) and n else "") for p, s, n in results)


def application_checks(cwd, env):
    build, _, _ = find_targets(cwd, env)
    if not build:
        if any(walk_projects(cwd)) or any(name.endswith((".sln", ".slnx")) for name in os.listdir(cwd)):
            print(".NET checks BLOCKED (select a single root solution or project)")
            return False
        print("Application restore, build, format and tests NOT APPLICABLE (no .NET application scaffold)")
        return True
    if not any(walk_projects(cwd)):
        print(".NET checks BLOCKED (solution exists without projects)")
        return False

    if build.endswith((".sln", ".slnx")):
        ok, listing = run(["dotnet", "sln", build, "list"], cwd, env, 60)
        if not ok:
            print(".NET checks BLOCKED (cannot list the solution projects)")
            print(listing, file=sys.stderr)
            return False
        included = {os.path.realpath(os.path.join(cwd, path.strip().replace("\\", "/")))
                    for path in listing.splitlines() if path.strip().endswith(".csproj")}
        missing = {os.path.realpath(path) for path in walk_projects(cwd)} - included
        if missing:
            print(".NET checks BLOCKED (solution omits projects): " +
                  ", ".join(sorted(os.path.relpath(path, cwd) for path in missing)))
            return False

    results, failure = verify(cwd, env, build, time.monotonic())
    print(table(results), flush=True)
    if failure:
        print("\n".join(significant(failure[2]) or failure[2].splitlines()[-15:]), file=sys.stderr)
    return not failure and all(status != BLOCKED for _, status, _ in results)


def main():
    sys.exit(0 if application_checks(os.getcwd(), dict(os.environ, **BUILD_ENV)) else 2)


if __name__ == "__main__":
    main()
