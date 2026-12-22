"""Optional AI-011 client smoke test. Use Python 3.14 and the AI dependencies."""
import asyncio
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import uuid

import httpx

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "src"))
if sys.platform == "win32":
    # The unused production file provider imports POSIX-only flags.
    class NoFiles:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("No production credential resolution in this test")

    sys.modules["integlyn_telops_ai.security.secret_provider.files"] = SimpleNamespace(FileSecretProvider=NoFiles)

from integlyn_telops_ai.intake.dataverse import Client
from integlyn_telops_ai.intake.mapping import Feed
from integlyn_telops_ai.intake.reader import discover, retrieve, version
from integlyn_telops_ai.security.secret_provider import SecretValue


class LocalTransport(httpx.AsyncHTTPTransport):
    def __init__(self, base, directory):
        super().__init__(trust_env=False)
        self.base = base
        self.directory = directory

    async def handle_async_request(self, request):
        if request.url.host != "synthetic.crm4.dynamics.com" or request.method not in {"GET", "PATCH"}:
            raise ValueError("Unexpected destination")
        role = "writer1" if request.method == "PATCH" else "reader1"
        headers = {k: v for k, v in request.headers.items()
                   if k in {"prefer", "if-match", "content-type", "odata-version", "odata-maxversion"}}
        headers["X-Api-Key"] = (self.directory / role).read_text()
        local = httpx.Request(request.method, self.base + request.url.raw_path.decode("ascii"),
                              headers=headers, content=await request.aread())
        return await super().handle_async_request(local)


class Budget:
    async def reserve(self, *args, **kwargs):
        pass


async def exercise(port, directory):
    base = f"http://127.0.0.1:{port}/v1/smoke/sources/west"
    async with httpx.AsyncClient(trust_env=False) as admin:
        response = await admin.post(base + "/reset", headers={"X-Api-Key": (directory / "admin").read_text()},
                                    json=dict(provider="Dynamics", objectKind="order", reader="reader1",
                                              destination="Direct", writer="writer1", marker="7",
                                              fixture="Lifecycle", profile={}))
        response.raise_for_status()
    feed = Feed(instance="west", object_kind="order", environment="https://synthetic.crm4.dynamics.com",
                tenant=uuid.UUID(int=1), application=uuid.UUID(int=2), submit_ref="identity/intake",
                table="new_orders", primary="new_orderid", marker="new_stage", count="new_count",
                customer="_new_customer_value", classification="new_kind", tariff="new_plan",
                filters=(("new_region", "west"),), page_size=2,
                children=dict(table="new_lines", primary="new_lineid", parent="_new_order_value",
                              iccid="new_card", tariff="new_override", customer="_new_customer_value"))
    config = SimpleNamespace(operational=SimpleNamespace(max_requests_per_second=20, request_timeout_seconds=10))
    async with httpx.AsyncClient(transport=LocalTransport(base, directory), trust_env=False) as http:
        client = Client(feed, config, None, None, http, Budget(), SecretValue(secrets.token_hex()))
        ids = []
        cursor = None
        for _ in range(6):
            batch, cursor, more = await discover(client, cursor)
            ids.extend(batch)
            if not more:
                break
        assert not more and len(set(ids)) == 9
        observation, data = await retrieve(client, ids[1], "7")
        assert observation.item_count == 3 and data["tariffOverrides"][1]["tariff"] == "plus"
        url = client.root(feed.table) + "(" + ids[1] + ")"
        row = await client.call(url + "?$select=new_status")
        assert row["new_status"] is None
        await client.call(url, etag=version(row), update={"new_status": "RUNNING"})
        changed, cursor, more = await discover(client, cursor)
        assert changed == [ids[1]] and not more
        assert (await discover(client, cursor))[0] == []
        print("AI-011 Client, discover, retrieve, conditional PATCH and delta passed")


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "keys"
        subprocess.run([sys.executable, "-I", "-B", str(root / "scripts/keys.py"), str(directory)], check=True)
        project = "smoke" + uuid.uuid4().hex
        prefix = f"10.{secrets.randbelow(256)}.{secrets.randbelow(256)}"
        overlay = Path(tmp) / "net.yaml"
        overlay.write_text(f"networks:\n  default:\n    ipam:\n      config:\n        - subnet: {prefix}.0/28\n"
                           f"  development:\n    ipam:\n      config:\n        - subnet: {prefix}.16/28\n")

        def compose(*args):
            return subprocess.check_output(
                ["docker", "compose", "-p", project, "-f", "compose.yaml", "-f", "compose.sources.yaml",
                 "-f", str(overlay), *args], cwd=root, text=True,
                env=dict(os.environ, SIM_SECRET_DIR=str(directory), SIM_PORT="0"))

        try:
            compose("up", "--build", "--wait", "--wait-timeout", "180")
            address = compose("port", "api", "8080").strip()
            if not address.startswith("127.0.0.1:"):
                raise ValueError("Expected loopback")
            asyncio.run(exercise(int(address.split(":")[1]), directory))
        finally:
            compose("down", "--volumes")


if __name__ == "__main__":
    main()
