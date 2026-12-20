"""Run the standard application gate without MSBuild decoding %2f in a linked worktree."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="sim-check-") as directory:
    export = Path(directory)
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root
    ).decode().split("\0")
    for path in filter(None, paths):
        source = root / path
        if not source.exists():
            continue
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ValueError("Unexpected link in source")
        (export / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, export / path)
    sys.exit(subprocess.call([sys.executable, "-I", "-B", ".codex/hooks/verify.py"], cwd=export))
