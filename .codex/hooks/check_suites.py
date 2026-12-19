"""Run each Harness regression suite and reject missing tests."""
from pathlib import Path
import subprocess
import sys

def main():
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-I", "-B", "-c",
         "import sys, unittest; "
         "suite = unittest.TestLoader().discover(sys.argv[1]); "
         "sys.exit(not (suite.countTestCases() and unittest.TextTestRunner().run(suite).wasSuccessful()))",
         ".codex/hooks"], cwd=target, check=True,
    )


if __name__ == "__main__":
    main()
