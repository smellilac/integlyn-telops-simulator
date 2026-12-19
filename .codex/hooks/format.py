#!/usr/bin/env python3
"""Scoped whitespace formatter for C# source files.

For a changed C# source file inside a scaffolded .NET project, runs
`dotnet format whitespace --folder --include <file>` on just that file.
Folder mode needs no MSBuild workspace or restore, so it is fast and works
while the solution does not compile. It honours .editorconfig.

Skipped when:
  - the file is not .cs, or no *.csproj encloses it (no scaffold yet);
  - it is build output or generated code (bin/, obj/, *.g.cs, migration
    designers / model snapshots, which EF Core tooling owns).
Markdown and docs are never reformatted. Semantic/style fixes (`dotnet format
style|analyzers`) are deliberately left to explicit runs: they need a
compilable workspace and can change behaviour.
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_tools import executable

ENV = {
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    "DOTNET_NOLOGO": "1",
    "MSBUILDDISABLENODEREUSE": "1",
    "DOTNET_CLI_USE_MSBUILD_SERVER": "0",
}


def project_root(cwd):
    env_root = os.environ.get("TELOPS_PROJECT_DIR")
    if env_root and os.path.isdir(env_root):
        return os.path.abspath(env_root)
    try:
        top = subprocess.run([executable("git"), "rev-parse", "--show-toplevel"], cwd=cwd,
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        top = ""
    return top or os.path.abspath(cwd)


def _inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives
        return False


def enclosing_project_dir(path, root):
    d = os.path.dirname(path)
    root = os.path.abspath(root)
    while _inside(d, root):
        try:
            if any(n.endswith(".csproj") for n in os.listdir(d)):
                return d
        except OSError:
            return None
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    args = parser.parse_args()
    cwd = os.getcwd()
    path = os.path.abspath(args.file)
    if not path.endswith(".cs") or not os.path.isfile(path):
        sys.exit(0)

    norm = path.replace("\\", "/").lower()
    if ("/bin/" in norm or "/obj/" in norm or norm.endswith((".g.cs", ".g.i.cs", ".designer.cs"))
            or norm.endswith("modelsnapshot.cs")):
        sys.exit(0)

    proj_dir = enclosing_project_dir(path, project_root(cwd))
    if not proj_dir:
        sys.exit(0)  # not scaffolded yet: conventions are decided at bootstrap

    subprocess.run(
        [executable("dotnet"), "format", "whitespace", proj_dir, "--folder",
         "--include", os.path.relpath(path, proj_dir)],
        cwd=cwd, env=dict(os.environ, **ENV), check=True, timeout=55,
    )


if __name__ == "__main__":
    main()
