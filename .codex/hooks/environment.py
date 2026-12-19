"""Report the current simulator toolchain without installing anything."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify
from native_tools import executable


def probe(command, cwd):
    try:
        program = command[0]
        if os.name == "nt" and not os.path.isabs(program):
            program = executable(program)
        result = subprocess.run([program, *command[1:]], cwd=cwd, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=15)
        return result.returncode, (result.stdout or result.stderr).strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def version_floor(output, minimum):
    match = re.search(r"(?<!\d)(\d+)\.(\d+)", output)
    return bool(match and tuple(map(int, match.groups())) >= minimum)


def audit(cwd, delivery=False):
    app = any(verify.walk_projects(cwd))
    print(f"Host: {platform.platform()} ({platform.machine()})")
    print(f"Python: {platform.python_version()} ({sys.executable})")
    blocked = sys.version_info < (3, 12)
    if blocked:
        print("BLOCKED Python: use an installed Python 3.12+.")
    codex = shutil.which("codex.exe") or shutil.which("codex.cmd") if os.name == "nt" else shutil.which("codex")
    tools = [
        ("Codex CLI", [codex or "codex", "--version"], delivery,
         "Install or expose the Codex CLI in the environment where the session runs."),
        ("PowerShell 7", ["pwsh", "--version"], True,
         "Make PowerShell 7 available to Codex."),
        ("Git", ["git", "--version"], True, "Use Git 2.48+ with relative worktree support."),
        ("GitHub CLI", ["gh", "--version"], delivery, "Install GitHub CLI in this environment."),
        ("uv", ["uv", "--version"], False, "Optional Python launcher. Install only if needed."),
        (".NET SDK", ["dotnet", "--version"], app, "Install the SDK selected by global.json when present."),
        ("Docker", ["docker", "version", "--format", "{{.Server.Version}}"], False,
         "Start Docker Desktop or the Linux engine for container checks."),
        ("Docker Compose", ["docker", "compose", "version"], False,
         "Install Compose v2+ for Compose-based checks."),
    ]
    for name, command, required, diagnostic in tools:
        if name == "PowerShell 7" and os.name != "nt":
            continue
        code, output = probe(command, cwd)
        passed = code == 0 and bool(output)
        if name == "Git":
            passed = passed and version_floor(output, (2, 48))
            # git -h returns 129 even when the subcommand exists.
            passed = passed and "relative-paths" in probe(["git", "worktree", "add", "-h"], cwd)[1]
        if name == "Docker Compose":
            passed = passed and version_floor(output, (2, 0))
        status = "PASSED" if passed else "BLOCKED" if required else "SKIPPED"
        print(f"{status} {name}: {output.splitlines()[0] if passed else diagnostic}")
        blocked |= required and not passed
    if delivery:
        code, _ = probe(["gh", "auth", "status", "--hostname", "github.com"], cwd)
        print("PASSED GitHub CLI authentication" if code == 0 else
              "BLOCKED GitHub CLI authentication: run gh auth login in this environment.")
        blocked |= code != 0
    manifest = Path(cwd) / "global.json"
    if manifest.is_file():
        try:
            sdk = json.loads(manifest.read_text(encoding="utf-8")).get("sdk", {})
            print(f".NET SDK selection: {sdk.get('version', 'default')} ({sdk.get('rollForward', 'SDK default')})")
        except (ValueError, AttributeError):
            print("BLOCKED SDK: global.json could not be read.")
            blocked = True
    if not app:
        print("SKIPPED Application build and tests: SIM-001 application scaffold is absent.")
    return 2 if blocked else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delivery", action="store_true", help="require Codex CLI and authenticated GitHub CLI")
    sys.exit(audit(Path.cwd(), parser.parse_args().delivery))
