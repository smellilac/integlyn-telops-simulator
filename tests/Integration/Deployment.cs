using System.Diagnostics;
using System.Formats.Tar;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text.Json.Nodes;
using Xunit;

namespace Integration;

public sealed partial class Deployment
{
    readonly string project = "sim" + Guid.NewGuid().ToString("N");
    readonly string root = Path.GetFullPath("../../../../../", AppContext.BaseDirectory);
    readonly Dictionary<string, string> keys = "owner runtime crm inventory eligibility operator billing admin reader1 reader2 writer1 writer2 collector1 collector2"
        .Split().ToDictionary(x => x, _ => Convert.ToHexString(RandomNumberGenerator.GetBytes(32)));

    async Task<string> Compose(params string[] args)
    {
        var info = new ProcessStartInfo("docker")
        {
            WorkingDirectory = root,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false
        };
        info.Environment["SIM_SECRET_DIR"] = root;
        info.RedirectStandardInput = args[0] == "cp";
        info.Environment["SIM_PORT"] = "0";
        // Give concurrent disposable stacks small, independent subnets even when
        // Docker Desktop's default address pools are fully allocated.
        info.Environment["SIM_TEST_PREFIX"] = $"10.{Convert.ToByte(project[3..5], 16)}.{Convert.ToByte(project[5..7], 16)}";
        foreach (var arg in new[] { "compose", "-p", project, "-f", "compose.yaml", "-f", "tests/Integration/compose.test.yaml" }.Concat(args))
            info.ArgumentList.Add(arg);
        using var process = Process.Start(info)!;
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        if (info.RedirectStandardInput)
        {
            using (var tar = new TarWriter(process.StandardInput.BaseStream, leaveOpen: true))
            {
                var service = args[^1].Split(':')[0];
                var roles = service switch
                {
                    "db" => "runtime owner",
                    "migrate" => "owner",
                    "api" => "runtime crm inventory eligibility operator billing admin reader1 reader2 writer1 writer2 collector1 collector2",
                    _ => throw new InvalidOperationException()
                };
                tar.WriteEntry(new PaxTarEntry(TarEntryType.Directory, "run/secrets/")
                {
                    Mode = (UnixFileMode)493
                });
                foreach (var role in roles.Split())
                    Add("run/secrets/" + role, keys[role]);
                if (service == "db")
                    Add("docker-entrypoint-initdb.d/runtime.sql", File.ReadAllText(Path.Combine(root, "deploy/runtime.sql")));

                void Add(string name, string content)
                {
                    using var data = new MemoryStream(System.Text.Encoding.UTF8.GetBytes(content));
                    tar.WriteEntry(new PaxTarEntry(TarEntryType.RegularFile, name)
                    {
                        Mode = UnixFileMode.UserRead | UnixFileMode.GroupRead | UnixFileMode.OtherRead,
                        DataStream = data
                    });
                }
            }
            process.StandardInput.Close();
        }
        await process.WaitForExitAsync();
        var diagnostic = await error;
        Assert.True(process.ExitCode == 0, diagnostic.Length > 1600 ? diagnostic[^1600..] : diagnostic);
        return (await output).Trim();
    }

    [Fact]
    public async Task IsolatedComposeRecovery()
    {
        try
        {
            await Compose("create", "--build");
            foreach (var service in new[] { "db", "migrate", "api" })
                await Compose("cp", "-", service + ":/");
            await Compose("up", "--no-recreate", "--wait", "--wait-timeout", "180");
            var address = await Compose("port", "api", "8080");
            Assert.StartsWith("127.0.0.1:", address);
            using var client = new HttpClient();
            var cancellation = TestContext.Current.CancellationToken;
            using var ready = await client.GetAsync($"http://{address}/ready", cancellation);
            ready.EnsureSuccessStatusCode();
            var spec = await client.GetFromJsonAsync<JsonObject>($"http://{address}/openapi/v1.json", cancellation);
            var paths = spec!["paths"]!.AsObject();
            Assert.Equal(45, paths.Count);
            foreach (var path in paths.Where(p => p.Key.Contains("/api/")))
                foreach (var entry in path.Value!.AsObject())
                {
                    Assert.NotNull(entry.Value!["security"]);
                    Assert.NotNull(entry.Value["responses"]!["401"]);
                }
            foreach (var path in paths.Where(p => !p.Key.Contains("/api/")))
            {
                var post = path.Value!["post"]!;
                Assert.NotNull(post["security"]);
                Assert.NotNull(post["responses"]!["401"]);
                Assert.NotNull(post["requestBody"]);
            }

            async Task<JsonNode> Call(string route, object body, int expected = 200, string run = "first", string? role = null,
                bool racingEdit = false)
            {
                using var request = new HttpRequestMessage(HttpMethod.Post, $"http://{address}/v1/{run}/{route}")
                { Content = JsonContent.Create(body) };
                var id = Guid.NewGuid().ToString();
                request.Headers.Add("X-Correlation-Id", id);
                if (role != "")
                    request.Headers.Add("X-Api-Key", keys[role ?? route.Split('/')[0]]);
                using var response = await client.SendAsync(request, cancellation);
                Assert.Equal(id, response.Headers.GetValues("X-Correlation-Id").Single());
                var answer = (await response.Content.ReadFromJsonAsync<JsonNode>(cancellation))!;
                if (racingEdit && (string?)answer["code"] == "REVISION_CONFLICT") expected = 409;
                Assert.True(expected == (int)response.StatusCode, $"{route} expected {expected}, got {response.StatusCode}");
                return answer;
            }

            const string iccid = "8900000000000000011";
            await Vendors(client, address, cancellation);
            const string customerReference = "demo-a";
            var empty = new { };
            var pair = new { customerReference, iccid };
            var operation = new { iccid, idempotencyKey = "same" };
            var activate = new { iccid, idempotencyKey = "same", tariff = "basic" };
            var billing = new { customerReference, iccid, idempotencyKey = "same", tariff = "basic" };
            await Call("admin/reset", empty, 401, role: "");
            await Call("admin/catalog", empty, 401, role: "crm");
            await Call("admin/evidence", empty, 401, role: "operator");
            Assert.Equal(20, (await Call("admin/catalog", empty))["catalog"]!["scenarios"]!.AsObject().Count);
            await Call("admin/evidence", empty, 404);
            var selection = new { dataset = "demo", scenario = "outage" };
            await Call("admin/reset", selection, 401, role: "billing");
            await Call("admin/reset", selection, run: "show");
            await Call("operator/activate", activate, 503, "show");
            await Call("operator/activate", activate, run: "show");
            await Call("admin/reset", new { dataset = "demo", scenario = "missing" }, 400, "show");
            var show = (await Call("admin/evidence", empty, run: "show"))["scenario"]!;
            Assert.True((bool)show["ready"]!);
            Assert.Equal(100, show["initial"]!["cards"]!.AsObject().Count);
            Assert.Equal("active", (string?)show["current"]!["cards"]![iccid]!["status"]);
            Assert.Equal(1, (int)show["appliedFaults"]!["Activate/Unavailable/" + iccid]!);
            await Call("admin/reset", selection, run: "show");
            var reset = (await Call("admin/evidence", empty, run: "show"))["scenario"]!;
            Assert.True(JsonNode.DeepEquals(show["initial"], reset["current"]));
            Assert.Empty(reset["appliedFaults"]!.AsObject());
            await Call("admin/reset", empty, 401, role: "operator");
            await Call("operator/activate", activate, 401, role: "admin");
            await Call("crm/customer", new { customerReference }, 404);
            await Call("admin/reset", empty);
            await Call("admin/reset", empty, run: "second");
            await Call("operator/activate", activate, 503, "show");
            Assert.Equal(15, (await Call("admin/evidence", empty))["scenario"]!["current"]!["cards"]!.AsObject().Count);
            await Call("operator/activate", new { iccid }, 400);
            Assert.False((bool)(await Call("crm/customer", new { customerReference = "missing" }))["accepted"]!);
            Assert.Equal("owned", (string?)(await Call("crm/ownership", pair))["status"]);
            Assert.True((bool)(await Call("eligibility/check", pair))["accepted"]!);
            Assert.True((bool)(await Call("eligibility/tariff", new { customerReference, iccid, tariff = "basic" }))["accepted"]!);
            await Call("admin/fault", new { action = "Activate", target = iccid, mode = "LostResponse" });
            await Call("admin/fault", new { action = "Activate", target = iccid, delayMs = 1 }, 400);
            await Call("admin/fault", new { target = iccid, mode = "Unavailable" }, 400);
            await Call("admin/fault", new { action = "Activate", target = "invalid", mode = "Unavailable" }, 400);
            await Call("operator/activate", activate, 504);
            const string site = "sources/east/";
            var seed = new { provider = "Jira", objectKind = "issue", reader = "reader1", writer = "writer1", destination = "Callback", fixture = "Retry" };
            var ticket = new { id = "ACT-100" };
            await Call(site + "reset", seed, 401, role: "reader1");
            await Call(site + "reset", seed, role: "admin");
            await Call("sources/west/reset", new { provider = "Jira", objectKind = "issue", reader = "reader2", fixture = "Standard" }, role: "admin");
            await Call(site + "get", ticket, 403, role: "reader2");
            await Call(site + "get", ticket, 401, role: "writer1");
            await Call(site + "fault", empty, 401, role: "writer1");
            var envelope = (await Call(site + "gateway", ticket, role: "reader1"))["gateway"]!;
            Assert.Equal(3, envelope["request"]!["iccids"]!.AsArray().Count);
            await Call(site + "receipt", new { deliveryId = (string?)envelope["deliveryId"], httpStatus = 202, acknowledged = true }, role: "admin");
            var update = new { id = "ACT-100", workflowId = "wf1", updateId = "u1", sequence = 1, expectedRevision = 1, status = "RUNNING" };
            await Call(site + "callback", update, 401, role: "reader1");
            await Call(site + "callback", update, 403, role: "writer2");
            await Call(site + "status", update, 403, role: "writer1");
            await Call("sources/west/status", update, 403, role: "writer1");
            await Call(site + "callback", update, 503, role: "writer1");
            await Call(site + "callback", update, 504, role: "writer1");
            const string stock = "stock/warehouse/all/";
            const string main = "stock/master/shared/";
            const string crm = "stock/customers/shared/";
            var group = new
            {
                primary = new { system = "Inventory", reader = "collector1", attributes = Array.Empty<string>() },
                contributors = new[]
                {
                    new { source = "customers", setup = new { system = "Crm", reader = "collector2", attributes = new[] { "customerRef" } } },
                    new { source = "network", setup = new { system = "Operator", reader = "collector1", attributes = new[] { "service" } } },
                    new { source = "plans", setup = new { system = "Billing", reader = "collector2", attributes = new[] { "tariffRef" } } }
                }
            };
            foreach (var role in new[] { "collector1", "reader1", "writer1" })
                await Call(main + "reset-group", group, 401, role: role);
            var shared = (string)(await Call(main + "reset-group", group, role: "admin"))["scopeRevision"]!;
            await Call(crm + "reset-group", group, 400, role: "admin");
            await Call(crm + "snapshot", empty, 403, role: "collector1");
            await Call(crm + "snapshot", empty, 404, run: "other", role: "collector2");
            await Call(crm + "fault", new { steps = new[] { "Delay" } }, 401, role: "collector2");
            await Call(crm + "status", empty, 401, role: "collector2");
            var member = await Call(main + "snapshot", empty, role: "collector1");
            var customer = await Call(crm + "snapshot", empty, role: "collector2");
            Assert.Equal(shared, (string?)member["scopeRevision"]);
            Assert.Equal(shared, (string?)customer["scopeRevision"]);
            Assert.NotEqual((string?)member["snapshotId"], (string?)customer["snapshotId"]);
            Assert.Equal((string?)member["records"]![0]!["iccid"], (string?)customer["records"]![0]!["iccid"]);
            Assert.Equal("customer-0", (string?)customer["records"]![0]!["customerRef"]);
            foreach (var contributor in group.contributors)
            {
                var info = await Call($"stock/{contributor.source}/shared/capabilities", empty, role: contributor.setup.reader);
                Assert.Equal(shared, (string?)info["scopeRevision"]);
                Assert.Equal(contributor.source, (string?)info["sourceId"]);
            }
            var baseline = new { cursor = (string)customer["throughCursor"]! };
            await Call(main + "changes", baseline, 410, role: "collector1");
            await Call(crm + "edit", new { index = 0, expectedCut = 0, action = "Reassign" }, role: "admin");
            var transfer = await Call(crm + "changes", baseline, role: "collector2");
            Assert.Equal("transfer-1", (string?)transfer["changes"]![0]!["record"]!["customerRef"]);
            await Call(crm + "edit", new { index = 0, expectedCut = 1, action = "Withdraw" }, role: "admin");
            var removed = await Call(crm + "snapshot", empty, role: "collector2");
            var redelivery = new { index = 0, expectedCut = 2, action = "Replay", replayVersion = 1 };
            await Call(crm + "edit", redelivery, 401, role: "collector2");
            await Call(crm + "edit", redelivery, role: "admin");
            var setup = new { system = "Inventory", reader = "collector1", pageSize = 3 };
            await Call(stock + "reset", setup, 401, role: "collector1");
            await Call(stock + "reset", setup, role: "admin");
            await Call("stock/warehouse/sub/reset", new { system = "Crm", reader = "collector2" }, role: "admin");
            await Call("stock/warehouse/sub/snapshot", empty, 403, role: "collector1");
            await Call(stock + "snapshot", empty, 401, role: "reader1");
            await Call(stock + "snapshot", empty, 403, role: "collector2");
            var firstPage = await Call(stock + "snapshot", empty, role: "collector1");
            var next = new { nextPage = (string)firstPage["nextPage"]! };
            await Call(stock + "edit", new { index = 4, action = "Activate", expectedCut = 0 }, role: "admin");
            await Call(stock + "fault", new { steps = new[] { "Outage" } }, role: "admin");
            const string warehouse = "stock/warehouse/demo/";
            const string customers = "stock/crm/demo/";
            const string observe = warehouse + "observe-group";
            var pairSetup = new
            {
                primary = setup,
                contributors = new[] { new { source = "crm", setup = group.contributors[0].setup } }
            };
            var revision = (string)(await Call(warehouse + "reset-group", pairSetup, role: "admin"))["scopeRevision"]!;
            var observation = new
            {
                expectedScopeRevision = revision,
                expectedWarehouseCut = 0,
                expectedCrmCut = 0,
                idempotencyKey = Guid.NewGuid()
            };
            await Call(observe, observation, 401, role: "collector1");
            await Call(observe, observation, 404, run: "other", role: "admin");
            await Call(observe, observation with { expectedWarehouseCut = 1 }, 409, role: "admin");
            await Call(observe, observation with { expectedCrmCut = 1 }, 409, role: "admin");
            var original = await Call(customers + "snapshot", empty, role: "collector2");
            await Call(customers + "fault", new { steps = new[] { "Outage" } }, role: "admin");
            await Call(observe, observation, 503, role: "admin");
            await Call(customers + "snapshot", empty, 503, role: "collector2");
            Assert.True(JsonNode.DeepEquals(original, await Call(customers + "snapshot", empty, role: "collector2")));
            var pending = await Call(warehouse + "snapshot", empty, role: "collector1");
            var reads = Call(customers + "snapshot", empty, role: "collector2");
            var receipts = await Task.WhenAll(Call(observe, observation, role: "admin"), Call(observe, observation, role: "admin"));
            Assert.True(JsonNode.DeepEquals(receipts[0], receipts[1]));
            await Call(observe, observation with { expectedCrmCut = 1 }, 409, role: "admin");
            var freshCrm = await Call(customers + "snapshot", empty, role: "collector2");
            var racingRead = await reads;
            Assert.True(JsonNode.DeepEquals(racingRead, original) || JsonNode.DeepEquals(racingRead, freshCrm));
            Assert.True(JsonNode.DeepEquals(original["records"], freshCrm["records"]));
            Assert.NotEqual((string?)original["snapshotId"], (string?)freshCrm["snapshotId"]);
            Assert.True(JsonNode.DeepEquals(receipts[0]["crm"]!["snapshotId"], freshCrm["snapshotId"]));
            Assert.True(JsonNode.DeepEquals(receipts[0]["observedAt"], freshCrm["observedAt"]));
            await Compose("restart", "api");
            await Compose("up", "--wait", "--no-deps", "api");
            // Docker can allocate a new ephemeral port on restart.
            address = await Compose("port", "api", "8080");
            Assert.True(JsonNode.DeepEquals(receipts[0], await Call(observe, observation, role: "admin")));
            Assert.True(JsonNode.DeepEquals(freshCrm, await Call(customers + "snapshot", empty, role: "collector2")));
            var prior = await Call(warehouse + "snapshot", new { nextPage = (string?)pending["nextPage"] }, role: "collector1");
            Assert.True(JsonNode.DeepEquals(pending["snapshotId"], prior["snapshotId"]));
            Assert.True(JsonNode.DeepEquals(pending["observedAt"], prior["observedAt"]));
            var current = await Call(warehouse + "snapshot", empty, role: "collector1");
            Assert.True(JsonNode.DeepEquals(receipts[0]["warehouse"]!["snapshotId"], current["snapshotId"]));
            Assert.True(JsonNode.DeepEquals(freshCrm["observedAt"], current["observedAt"]));
            await Call(warehouse + "reset-group", pairSetup, role: "admin");
            await Call(observe, observation, 409, role: "admin");
            var resume = new { cursor = (string)removed["throughCursor"]! };
            var replay = await Call(crm + "changes", resume, role: "collector2");
            Assert.Equal(shared, (string?)replay["scopeRevision"]);
            Assert.Equal(1, (int)replay["reportedCount"]!);
            Assert.True(JsonNode.DeepEquals(transfer["changes"], replay["changes"]));
            Assert.True(JsonNode.DeepEquals(replay, await Call(crm + "changes", resume, role: "collector2")));
            Assert.Equal(4, (int)(await Call(crm + "snapshot", empty, role: "collector2"))["reportedCount"]!);
            Assert.True(JsonNode.DeepEquals(member, await Call(main + "snapshot", empty, role: "collector1")));
            await Call(main + "fault", new { steps = new[] { "Delay" } }, role: "admin");
            await Call(main + "browse", empty, 401, role: "collector1");
            await Call(main + "browse", new { offset = -1 }, 400, role: "admin");
            var view = await Call(main + "browse", empty, role: "admin");
            Assert.Equal("Delay", (string?)view["faults"]![0]);
            Assert.Null(view["secret"]);
            Assert.Null(view["reader"]);
            Assert.Equal("row-0", (string?)view["rows"]![0]!["recordId"]);
            var delayed = Call(main + "snapshot", empty, role: "collector1");
            bool captured = false;
            for (int attempt = 0; attempt < 60 && !delayed.IsCompleted; attempt++)
            {
                captured = (int)(await Call(main + "status", empty, role: "admin"))["remaining"]! == 0;
                if (captured) break;
                await Task.Delay(50, cancellation);
            }
            Assert.True(captured);
            Assert.False(delayed.IsCompleted);
            await Call(main + "edit", new { index = 0, expectedCut = 0, action = "Withdraw" }, role: "admin");
            Assert.True(JsonNode.DeepEquals(member, await delayed));
            Assert.Equal(4, (int)(await Call(main + "snapshot", empty, role: "collector1"))["reportedCount"]!);
            Assert.NotEqual(shared, (string?)(await Call(main + "reset-group", group, role: "admin"))["scopeRevision"]);
            await Call(crm + "changes", baseline, 410, role: "collector2");
            await Call(stock + "snapshot", next, 503, role: "collector1");
            var terminal = await Call(stock + "snapshot", next, role: "collector1");
            Assert.Equal((string?)firstPage["snapshotId"], (string?)terminal["snapshotId"]);
            Assert.Equal("UNKNOWN", (string?)terminal["records"]![1]!["service"]);
            var start = new { cursor = (string)terminal["throughCursor"]! };
            var interval = await Call(stock + "changes", start, role: "collector1");
            Assert.Equal("ENABLED", (string?)interval["changes"]![0]!["record"]!["service"]);
            var batch = await Call(stock + "export", empty, role: "collector1");
            var bytes = Convert.FromBase64String((string)batch["payload"]!);
            Assert.Equal(Convert.ToHexStringLower(SHA256.HashData(bytes)), (string?)batch["manifest"]!["sha256"]);
            Assert.Equal(bytes.Length, (int)batch["manifest"]!["byteLength"]!);
            Assert.Equal(5, JsonNode.Parse(bytes)!["records"]!.AsArray().Count);
            await Call(stock + "expire", empty, role: "admin");
            await Call(stock + "changes", start, 410, role: "collector1");
            Assert.StartsWith("127.0.0.1:", address);
            Assert.Equal("active", (string?)(await Call("operator/status", operation))["status"]);
            var duplicate = await Call(site + "callback", update, role: "writer1");
            Assert.Equal("duplicate", (string?)duplicate["code"]);
            Assert.Null(duplicate["record"]);
            Assert.Equal(1, (int)(await Call(site + "evidence", empty, role: "admin"))["evidence"]!["effects"]!);
            var edits = await Task.WhenAll(Enumerable.Range(0, 2).Select(i =>
                Call(site + "edit", new { id = "ACT-100", expectedRevision = 2, ticket = new { title = $"edit-{i}" } },
                    role: "admin", racingEdit: true)));
            Assert.Single(edits, row => (string?)row["code"] == "REVISION_CONFLICT");
            Assert.Single(edits, row => (string?)row["code"] == "edited");
            Assert.Equal(3, (int)(await Call(site + "get", ticket, role: "reader1"))["record"]!["revision"]!);
            await Call(site + "reset", seed, role: "admin");
            await Call(site + "fault", new { operation = "Callback", steps = Array.Empty<object>() }, role: "admin");
            var applied = await Call(site + "callback", update, role: "writer1");
            Assert.Equal("applied", (string?)applied["code"]);
            Assert.Null(applied["record"]);
            Assert.Equal(1, (int)(await Call("sources/west/get", ticket, role: "reader2"))["record"]!["revision"]!);
            Assert.Equal("inactive", (string?)(await Call("operator/state", new { iccid }, run: "second"))["status"]);
            var results = await Task.WhenAll(Enumerable.Range(0, 5).Select(_ => Call("operator/activate", activate)));
            Assert.Single(results.Select(r => (string?)r["operationId"]).Distinct());
            const string fresh = "8900000000000000029";
            var concurrent = await Task.WhenAll(Enumerable.Range(0, 5).Select(_ =>
                Call("operator/activate", new { iccid = fresh, idempotencyKey = "race" })));
            Assert.False(string.IsNullOrEmpty(Assert.Single(concurrent.Select(r => (string?)r["operationId"]).Distinct())));
            await Call("operator/activate", operation, 409);
            await Call("admin/fault", new { action = "Synchronize", target = iccid, mode = "Unavailable" });
            await Call("billing/synchronize", billing, 503);
            Assert.Equal("not_executed", (string?)(await Call("billing/status", operation))["status"]);
            Assert.False((bool)(await Call("billing/verify", pair))["accepted"]!);
            await Call("admin/fault", new { action = "Synchronize", target = iccid, mode = "LostResponse" });
            await Call("billing/synchronize", billing, 504);
            Assert.True((bool)(await Call("billing/verify", pair))["accepted"]!);
            await Call("billing/synchronize", billing);
            var evidence = await Call("admin/evidence", empty);
            var counts = evidence["counters"]!;
            Assert.Equal(7, (int)counts["Activate/" + iccid]!["attempts"]!);
            Assert.Equal(6, (int)evidence["operations"]!["Activate/same"]!["attempts"]!);
            Assert.Equal(1, (int)counts["Activate/" + iccid]!["effects"]!);
            Assert.Equal(1, (int)counts["Activate/" + fresh]!["effects"]!);
            Assert.Equal(3, (int)counts["Synchronize/" + iccid]!["attempts"]!);
            Assert.Equal(1, (int)counts["Synchronize/" + iccid]!["effects"]!);
            await Call("admin/reset", empty);
            Assert.Empty((await Call("admin/evidence", empty))["counters"]!.AsObject());
            Assert.Equal("inactive", (string?)(await Call("inventory/lookup", new { iccid }))["status"]);
        }
        finally
        {
            await Compose("down", "--volumes", "--rmi", "local");
        }
    }
}
