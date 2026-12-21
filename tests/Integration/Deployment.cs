using System.Diagnostics;
using System.Formats.Tar;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text.Json.Nodes;
using Xunit;

namespace Integration;

public sealed class Deployment
{
    readonly string project = "sim" + Guid.NewGuid().ToString("N");
    readonly string root = Path.GetFullPath("../../../../../", AppContext.BaseDirectory);
    readonly Dictionary<string, string> keys = "owner runtime crm inventory eligibility operator billing admin"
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
                    "api" => "runtime crm inventory eligibility operator billing admin",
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
            Assert.Equal(17, paths.Count);
            foreach (var path in paths)
            {
                var post = path.Value!["post"]!;
                Assert.NotNull(post["security"]);
                Assert.NotNull(post["responses"]!["401"]);
                Assert.NotNull(post["requestBody"]);
            }

            async Task<JsonNode> Call(string route, object body, int expected = 200, string run = "first", string? role = null)
            {
                using var request = new HttpRequestMessage(HttpMethod.Post, $"http://{address}/v1/{run}/{route}")
                { Content = JsonContent.Create(body) };
                var id = Guid.NewGuid().ToString();
                request.Headers.Add("X-Correlation-Id", id);
                if (role != "")
                    request.Headers.Add("X-Api-Key", keys[role ?? route.Split('/')[0]]);
                using var response = await client.SendAsync(request, cancellation);
                Assert.Equal(id, response.Headers.GetValues("X-Correlation-Id").Single());
                Assert.True(expected == (int)response.StatusCode, $"{route} expected {expected}, got {response.StatusCode}");
                return (await response.Content.ReadFromJsonAsync<JsonNode>(cancellation))!;
            }

            const string iccid = "8900000000000000011";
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
            await Compose("restart", "api");
            await Compose("up", "--wait", "--no-deps", "api");
            // Docker can allocate a new ephemeral port on restart.
            address = await Compose("port", "api", "8080");
            Assert.StartsWith("127.0.0.1:", address);
            Assert.Equal("active", (string?)(await Call("operator/status", operation))["status"]);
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
