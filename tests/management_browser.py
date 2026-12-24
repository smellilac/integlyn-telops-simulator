"""Chromium acceptance on a private, disposable Simulator Compose deployment."""
import io
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tempfile
import uuid

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from management import Console, ORIGIN


def exercise(console, keys):
    def call(target, action, body):
        status, result = console.call(target, action, body)
        assert status == 200, (target, action, status)
        return result

    call("world", "reset", dict(dataset="demo", scenario="single"))
    for source, provider, marker in [("jira", "Jira", "14"), ("dataverse", "Dynamics", "7")]:
        call("source/" + source, "reset", dict(provider=provider, marker=marker, reader="reader1",
             objectKind="issue" if source == "jira" else "order", fixture="Lifecycle",
             destination="Direct", writer="writer1", profile={}))
    call("stock/sys016/warehouse/all", "reset", dict(system="Inventory", reader="collector1", size=250))
    call("source/dataverse", "fault", dict(operation="Discover", steps=[]))
    for action, body in [("reset", {}), ("edit", {}), ("fault", {"steps": []})]:
        assert console.dispatch(dict(target="source/jira", action=action, body=body))[0] == 403
    assert console.dispatch(dict(target="source/jira", action="edit", body={}, confirmed=True))[0] == 403
    assert console.dispatch(dict(target="source/unknown", action="edit", confirmed=True))[0] == 403

    directory = Path(tempfile.mkdtemp(prefix="sim006-"))
    print(directory, flush=True)
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(chromium_sandbox=True)
        page = console.open(browser)
        page.set_viewport_size(dict(width=1440, height=920))
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.type) if m.type in ("error", "warning") else None)
        page.set_default_timeout(6000)
        page.reload()
        expect(page).to_have_url(ORIGIN + "/")
        expect(page).to_have_title("TelOps Simulator · Администрирование")
        expect(page.get_by_text("Источники заявок")).to_be_visible()

        def shot(name):
            page.screenshot(path=directory / (name + ".png"))

        def click(text):
            page.get_by_role("button", name=text, exact=True).first.click()

        def choose(field, value):
            page.get_by_role("combobox", name=field, exact=True).first.select_option(value)

        def approve(text):
            page.once("dialog", lambda d: d.accept())
            click(text)
            expect(page.locator("main")).not_to_have_attribute("inert", "")

        shot("overview")
        for screen in ("Организации", "Тарифы", "Сценарии", "Эффекты", "SIM-карты"):
            click(screen)
            expect(page.locator("h1")).to_have_text(screen)
            expect(page.locator("tbody").first).to_be_visible()
        choose("Наблюдение", "sys016/warehouse/all")
        expect(page.get_by_text("0000000000000000001", exact=True)).to_be_visible()
        shot("stock")
        page.get_by_label("Поиск").fill("0000000000000000012")
        click("Найти")
        expect(page.locator("section tbody tr")).to_have_count(1)
        click("Сбои")
        choose("Источник", "source/jira")
        page.once("dialog", lambda d: d.dismiss())
        click("Применить сбой")
        assert not call("source/jira", "evidence", {})["evidence"]["faults"]
        approve("Применить сбой")
        expect(page.get_by_text("Unavailable × 1")).to_be_visible()
        shot("fault")
        approve("Восстановить")
        expect(page.get_by_text("Нет записей")).to_be_visible()
        for source in ("dataverse", "jira"):
            page.locator("#create").click()
            page.locator("dialog select").first.select_option(source)
            choose("Шаблон", "multi")
            shot(source)
            approve("Отправить")
            expect(page.locator("section tbody tr")).to_have_count(10)
            target = "source/" + source
            record = call(target, "evidence", {})["evidence"]["history"][-1]
            assert len(record["ticket"]["items"]) == 2
            assert console.call(target, "edit", dict(id=record["id"], expectedRevision=0,
                                ticket=record["ticket"]))[0] == 409
        choose("Источник", "dataverse")
        expect(page.locator("section tbody tr")).to_have_count(10)
        click("ACT-106")
        click("Изменить заявку")
        choose("Шаблон", "correct")
        approve("Отправить")
        expect(page.locator("section tbody tr")).to_have_count(10)
        # Deliver an actual conditional source update through the writer API.
        call("source/jira", "reset", dict(provider="Jira", objectKind="issue", reader="reader1",
             fixture="Standard", destination="Callback", writer="writer1"))
        writer = Console(console.port, keys["writer1"], "sys012", ["jira"], [])
        status, _ = writer.call("source/jira", "callback", dict(id="ACT-100", workflowId="synthetic",
            updateId="test", sequence=1, expectedRevision=1, status="COMPLETED", outcome="SUCCEEDED",
            itemOutcomes={"8900000000000000011": "SUCCEEDED"}))
        assert status == 200
        page.locator("#refresh").click()
        expect(page.locator("main")).not_to_have_attribute("inert", "")
        choose("Источник", "jira")
        expect(page.locator("section tbody tr")).to_have_count(1)
        click("ACT-100")
        expect(page.locator("dialog tbody").first).to_contain_text("SUCCEEDED")
        shot("returned")
        click("Закрыть")
        page.set_viewport_size(dict(width=390, height=844))
        click("Обзор")
        shot("mobile")
        assert not errors, errors
        browser.close()


def main():
    project = "sim006" + uuid.uuid4().hex
    roles = "owner runtime crm inventory eligibility operator billing admin reader1 writer1 collector1"
    keys = {k: secrets.token_hex(32) for k in roles.split()}

    def compose(*args, data=None):
        env = dict(os.environ, SIM_SECRET_DIR=str(ROOT), SIM_PORT="0",
                   SIM_TEST_PREFIX=f"10.{int(project[6:8],16)}.{int(project[8:10],16)}")
        return subprocess.check_output(["docker", "compose", "-p", project, "-f", "compose.yaml",
            "-f", "tests/Integration/compose.test.yaml", *args], input=data, cwd=ROOT, env=env)

    try:
        compose("create", "--build")
        for service, names in [("db", ["runtime", "owner"]), ("migrate", ["owner"]),
                               ("api", [k for k in keys if k != "owner"])]:
            files = {"run/secrets/" + k: keys[k].encode() for k in names}
            if service == "db":
                files["docker-entrypoint-initdb.d/runtime.sql"] = (ROOT / "deploy/runtime.sql").read_bytes()
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as archive:
                folder = tarfile.TarInfo("run/secrets/")
                folder.type, folder.mode = tarfile.DIRTYPE, 0o755
                archive.addfile(folder)
                for name, content in files.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    archive.addfile(info, io.BytesIO(content))
            compose("cp", "-", service + ":/", data=stream.getvalue())
        compose("up", "--no-recreate", "--wait", "--wait-timeout", "180")
        host, port = compose("port", "api", "8080").decode().strip().split(":")
        assert host == "127.0.0.1"
        exercise(Console(int(port), keys["admin"], "sys012", ["dataverse", "jira"],
                         ["sys016/warehouse/all"]), keys)
        print("Chromium PASS")
    finally:
        compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
