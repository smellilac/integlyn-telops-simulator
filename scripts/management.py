"""Private Chromium administration window for one synthetic Simulator deployment."""
import argparse
import http.client
import json
from pathlib import Path
import re

ORIGIN = "http://127.0.0.1:8080"
ASSETS = {"/": ("index.html", "text/html"), "/ui.css": ("ui.css", "text/css"),
          "/ui.js": ("ui.js", "text/javascript")}
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                      "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", value):
        raise argparse.ArgumentTypeError("Invalid Simulator identifier")
    return value


class Console:
    def __init__(self, port, key, run, sources, partitions):
        self.port = port
        self.key = key.strip()
        if not re.fullmatch("[a-zA-Z0-9]{32,}", self.key):
            raise ValueError("Invalid admin file")
        self.paths = {"world": f"/v1/{identifier(run)}/admin"}
        self.sources = sources
        self.partitions = partitions
        for name in sources:
            self.paths["source/" + name] = f"/v1/{run}/sources/{identifier(name)}"
        for partition in partitions:
            scope_run, source, scope = map(identifier, partition.split("/"))
            self.paths["stock/" + partition] = f"/v1/{scope_run}/stock/{source}/{scope}"

    def call(self, target, action, body):
        path = self.paths[target] + "/" + action
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            connection.request("POST", path, json.dumps(body).encode(),
                               {"Content-Type": "application/json", "X-Api-Key": self.key})
            response = connection.getresponse()
            if response.status != 200:
                return response.status, {}
            return 200, json.load(response)
        finally:
            connection.close()

    def dispatch(self, command):
        target, action = command["target"], command["action"]
        kind = target.split("/")[0]
        if target not in self.paths or action not in {
            "world": ("catalog", "evidence", "eligibility", "fault"),
            "source": ("evidence", "edit", "fault"),
            "stock": ("browse", "edit", "fault")
        }[kind]:
            return 403, {}
        body = command.get("body", {})
        if action in ("fault", "edit", "eligibility") and command.get("confirmed") is not True:
            return 403, {}
        if action == "edit":
            if kind == "source" and (set(body) != {"ticket", "id", "expectedRevision"}
                                     or not isinstance(body["ticket"], dict)):
                return 403, {}
            if kind == "stock" and (set(body) != {"action", "index", "expectedCut"}
                                    or body["action"] not in ("Assign", "Reassign", "Suspend", "Reactivate",
                                                              "Tariff", "Provider", "Geography")):
                return 403, {}
        status, data = self.call(target, action, body)
        if status != 200:
            return status, {}
        if action != "evidence":
            return status, data if action in ("browse", "catalog") else {}
        if kind == "world":
            return status, dict(scenario=data["scenario"], counters=data["counters"],
                                operations=list(data["operations"].values()),
                                sources=self.sources, partitions=self.partitions)
        source = data["evidence"]
        config = source["config"]
        return status, {**{k: source[k] for k in ("history", "attempts", "faults", "effects", "acceptedWrites")},
                        **{k: config[k] for k in ("provider", "marker", "destination", "objectKind")}}

    def route(self, route):
        request = route.request
        if not request.url.startswith(ORIGIN + "/"):
            return route.abort()
        path = request.url[len(ORIGIN):]
        if request.method == "GET" and path in ASSETS:
            file, mime = ASSETS[path]
            return route.fulfill(body=(Path(__file__).parent / "ui" / file).read_bytes(),
                                 content_type=mime + "; charset=utf-8", headers=HEADERS)
        if (path != "/command" or request.method != "POST" or request.headers.get("origin") != ORIGIN
                or request.headers.get("content-type") != "application/json"
                or request.frame.url != ORIGIN + "/" or request.frame.parent_frame is not None):
            return route.abort()
        try:
            status, result = self.dispatch(request.post_data_json)
        except (ValueError, KeyError, TypeError, AttributeError):
            status, result = 400, {}
        except (OSError, http.client.HTTPException):
            status, result = 503, {}
        route.fulfill(status=status, json=result, headers=HEADERS)

    def open(self, browser):
        context = browser.new_context(service_workers="block", no_viewport=True, accept_downloads=False)
        context.route("**/*", self.route)
        page = context.new_page()
        page.goto(ORIGIN + "/")
        return page


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--admin-file", type=Path, required=True)
    parser.add_argument("--run", default="sys012")
    parser.add_argument("--source", action="append", required=True)
    parser.add_argument("--stock", action="append", default=[], metavar="RUN/SOURCE/SCOPE")
    args = parser.parse_args()
    console = Console(args.port, args.admin_file.read_text(), args.run, args.source, args.stock)
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=False, chromium_sandbox=True)
        page = console.open(browser)
        page.wait_for_event("close", timeout=0)
        browser.close()


if __name__ == "__main__":
    main()
