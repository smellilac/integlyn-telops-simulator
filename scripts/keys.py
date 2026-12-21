"""Create new synthetic local file credentials, never overwrite a deployment."""
from pathlib import Path
import secrets
import sys

directory = Path(sys.argv[1]).resolve()
if directory.is_relative_to(Path(__file__).resolve().parents[1]):
    sys.exit("Use a private directory outside the checkout")
directory.mkdir(mode=0o700)
for name in "owner runtime crm inventory eligibility operator billing admin reader1 reader2 writer1 writer2 collector1 collector2".split():
    path = directory / name
    path.write_text(secrets.token_hex(32), encoding="ascii")
    # Compose bind mounts preserve UID. Access on host is restricted by the parent.
    if sys.platform != "win32":
        path.chmod(0o444)
