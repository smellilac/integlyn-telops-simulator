using System.Net.Http.Json;
using System.Text.Json.Nodes;
using Xunit;

namespace Integration;

public sealed partial class Deployment
{
    async Task Vendors(HttpClient client, string address, CancellationToken cancellation)
    {
        string site = "west";
        async Task<JsonNode> Send(string path, string role = "reader1", object? body = null, int status = 200,
            string? method = null, string? tag = null)
        {
            using var request = new HttpRequestMessage(new HttpMethod(method ?? (body == null ? "GET" : "POST")),
                $"http://{address}/v1/qa/sources/{site}/{path}");
            if (role != "") request.Headers.Add("X-Api-Key", keys[role]);
            if (tag != null) request.Headers.Add("If-Match", tag);
            request.Headers.Add("Prefer", path.StartsWith("api/data/v9.2/new_orders?")
                ? "odata.maxpagesize=2,odata.track-changes" : "odata.maxpagesize=2");
            if (body != null) request.Content = JsonContent.Create(body);
            using var response = await client.SendAsync(request, cancellation);
            Assert.True((int)response.StatusCode == status, $"{method} {path}: {response.StatusCode}, expected {status}");
            if (status == 429) Assert.Equal(TimeSpan.FromSeconds(3), response.Headers.RetryAfter!.Delta);
            return status == 204 ? new JsonObject() : (await response.Content.ReadFromJsonAsync<JsonNode>(cancellation))!;
        }

        Task<JsonNode> Fault(string operation, params string[] modes) =>
            Send("fault", "admin", new { operation, steps = modes.Select(mode => new { mode }) });
        Task<JsonNode> Evidence() => Send("evidence", "admin", new { });
        var reset = new
        {
            provider = "Dynamics",
            objectKind = "order",
            reader = "reader1",
            destination = "Direct",
            writer = "writer1",
            fixture = "Lifecycle",
            marker = "7",
            profile = new { columns = new { new_kind = "org_kind" } }
        };
        await Send("reset", "admin", reset);
        const string orders = "api/data/v9.2/new_orders";
        const string search = orders + "?$select=new_orderid";
        const string origin = "https://synthetic.crm4.dynamics.com/";
        await Send(search, "", status: 401);
        await Send(search, "reader2", status: 403);
        var page = await Send(search);
        string first = (string)page["value"]![0]!["new_orderid"]!;
        string second = (string)page["value"]![1]!["new_orderid"]!;
        string record = $"{orders}({first})";
        Assert.Equal("1", (string?)(await Send(record))["org_kind"]);
        await Send(record + "?$select=new_stage", "writer1", status: 403);
        var projection = await Send(record + "?$select=new_orderid,new_status", "writer1");
        Assert.True(projection.AsObject().ContainsKey("new_status"));
        Assert.Null(projection["new_status"]);
        var child = await Send($"api/data/v9.2/new_lines?$filter=_new_order_value%20eq%20{second}&$orderby=new_lineid%20asc");
        Assert.Equal("plus", (string?)child["value"]![1]!["new_override"]);
        Assert.Single((await Send(((string)child["@odata.nextLink"]!)[origin.Length..]))["value"]!.AsArray());
        await Send("edit", "admin", new { id = second, expectedRevision = 2 });
        await Fault("Discover", "Unavailable", "Duplicate");
        string next = ((string)page["@odata.nextLink"]!)[origin.Length..];
        await Send(next, status: 503);
        page = await Send(next);
        Assert.Equal(second, (string?)page["value"]![0]!["new_orderid"]);
        while (page["@odata.nextLink"] != null)
            page = await Send(((string)page["@odata.nextLink"]!)[origin.Length..]);
        string delta = ((string)page["@odata.deltaLink"]!)[origin.Length..];
        var changes = await Send(delta);
        Assert.Equal(second, (string?)changes["value"]![0]!["id"]);
        Assert.Empty((await Send(((string)changes["@odata.deltaLink"]!)[origin.Length..]))["value"]!.AsArray());
        await Fault("Discover", "Expire");
        await Send(delta, status: 410);
        await Send(delta, status: 410);
        await Send(search);
        await Fault("Direct", "TimeoutBefore", "LostResponse");
        var patch = new { new_workflow = "wf", new_revision = 1, new_status = "RUNNING", new_results = (string?)null };
        string tag = (string)projection["@odata.etag"]!;
        await Send(record, "writer1", patch, 504, "PATCH", tag);
        Assert.Equal(0, (int)(await Evidence())["evidence"]!["effects"]!);
        await Send(record, "writer1", patch, 504, "PATCH", tag);
        await Send(record, "writer1", patch, 412, "PATCH", tag);
        var read = await Send(record, "writer1");
        Assert.Equal("RUNNING", (string?)read["new_status"]);
        await Fault("Direct", "ConcurrentEdit");
        await Send(record, "writer1", patch, 412, "PATCH", (string?)read["@odata.etag"]);
        Assert.Equal(1, (int)(await Evidence())["evidence"]!["effects"]!);

        site = "east";
        var jira = new
        {
            provider = "Jira",
            objectKind = "issue",
            reader = "reader1",
            destination = "Direct",
            writer = "writer1",
            fixture = "Lifecycle",
            marker = "14",
            profile = new { project = "OPS", transition = "44", columns = new { customfield_8 = "customfield_12345" } }
        };
        await Send("reset", "admin", jira);
        const string jql = "project = OPS ORDER BY updated ASC, id ASC";
        const string find = "rest/api/3/search/jql";
        const string issue = "rest/api/3/issue/100";
        const string scoped = "project in (10) AND issuetype in (11) AND status in (12) AND updated < \"2026-01-01 01:00\" ORDER BY updated ASC, key ASC";
        var scope = new { jql = scoped, fields = new[] { "id" } };
        Assert.Equal(9, (await Send(find, body: scope))["issues"]!.AsArray().Count);
        Assert.Equal("reader-account-id", (string?)(await Send("rest/api/3/myself"))["accountId"]);
        Assert.Equal("writer-account-id", (string?)(await Send("rest/api/3/myself", "writer1"))["accountId"]);
        await Send(issue + "?fields=customfield_3", "writer1", status: 403);
        var input = (await Send(issue))["fields"]!;
        Assert.Equal("14", (string?)input["customfield_1"]!["id"]);
        Assert.Equal("101", (string?)input["customfield_2"]!["id"]);
        Assert.Equal(1, (int)input["customfield_5"]!);
        var screen = (await Send(issue + "/transitions?expand=transitions.fields", "writer1"))["transitions"]![0]!;
        Assert.Equal("13", (string?)screen["to"]!["id"]);
        Assert.Equal("set", (string?)screen["fields"]!["customfield_12345"]!["operations"]![0]);
        var query = new { jql, maxResults = 2 };
        await Fault("Discover", "Unauthorized", "Forbidden", "RateLimit", "ServerError");
        foreach (int status in new[] { 401, 403, 429, 500 }) await Send(find, body: query, status: status);
        var results = await Send(find, body: query);
        Assert.Equal("OPS-100", (string?)results["issues"]![0]!["key"]);
        string token = (string)results["nextPageToken"]!;
        var resume = new { jql, maxResults = 2, nextPageToken = token };
        Assert.Equal("102", (string?)(await Send(find, body: resume))["issues"]![0]!["id"]);
        await Send(find, body: new { jql, nextPageToken = token }, status: 400);
        Assert.Equal("100", (string?)(await Send("rest/api/3/issue/OPS-100"))["id"]);
        Assert.Equal("44", (string?)(await Send(issue + "/transitions"))["transitions"]![0]!["id"]);
        var fields = new { customfield_12345 = "partial" };
        await Send(issue, "writer2", new { fields }, 403, "PUT");
        await Send(issue, "writer1", new { fields = new { summary = "bad" } }, 400, "PUT");
        await Fault("Direct", "LostResponse");
        await Send(issue, "writer1", new { fields }, 504, "PUT");
        await Send(issue, "writer1", new { fields }, 204, "PUT");
        Assert.Equal(1, (int)(await Evidence())["evidence"]!["effects"]!);
        var transition = new { transition = new { id = "44" }, fields };
        await Send(issue + "/transitions", "writer1", transition, 204);
        await Send(issue + "/transitions", "writer1", transition, 400);
        await Send("status", "writer1", new
        {
            id = "100",
            workflowId = "wf",
            updateId = "legacy",
            sequence = 1,
            expectedRevision = 11,
            status = "RUNNING"
        }, 403);
        Assert.Equal(8, (await Send(find, body: scope))["issues"]!.AsArray().Count);
        var output = (await Send(issue + "?fields=project,issuetype,status,updated,customfield_12345", "writer1"))["fields"]!;
        Assert.Equal("partial", (string?)output["customfield_12345"]);
        Assert.Equal("13", (string?)output["status"]!["id"]);
        var changed = await Send(find, body: new { jql = "project=OPS AND updated >= \"2026-01-01 00:09\" ORDER BY updated ASC, id ASC" });
        Assert.Single(changed["issues"]!.AsArray());
        Assert.Equal("Done", (string?)changed["issues"]![0]!["fields"]!["status"]!["name"]);
        await Send("reset", "admin", jira);
        await Send(find, body: resume, status: 400);
        Assert.Equal(0, (int)(await Evidence())["evidence"]!["effects"]!);
        await Send("reset", "admin", new
        {
            provider = "Jira",
            objectKind = "issue",
            reader = "reader1",
            profile = new { project = "OPS" }
        });
        await Send("edit", "admin", new { id = "100", expectedRevision = 0, ticket = new { issueKey = "OPS-101" } });
        await Send("edit", "admin", new { id = "101", expectedRevision = 0, ticket = new { issueKey = "OPS-102" } });
        await Send("edit", "admin", new { id = "101", expectedRevision = 2 });
        await Send("rest/api/3/issue/OPS-102", status: 404);
        Assert.Equal("100", (string?)(await Send("rest/api/3/issue/OPS-101"))["id"]);
        site = "west";
        Assert.Equal(1, (int)(await Evidence())["evidence"]!["effects"]!);
        await Send("reset", "admin", reset);
        await Send(next, status: 410);
        await Send("reset", "admin", new
        {
            provider = "Dynamics",
            objectKind = "order",
            reader = "reader1",
            fixture = "Duplicate",
            profile = new { }
        });
        var repeat = await Send(search);
        var replay = await Send(((string)repeat["@odata.nextLink"]!)[origin.Length..]);
        Assert.Equal(first, (string?)repeat["value"]![0]!["new_orderid"]);
        Assert.Equal(first, (string?)replay["value"]![0]!["new_orderid"]);
        Assert.NotNull(replay["@odata.deltaLink"]);
        await Send("reset", "admin", new
        {
            provider = "Jira",
            objectKind = "issue",
            reader = "reader1",
            fixture = "Duplicate",
            profile = new { project = "OPS" }
        });
        repeat = await Send(find, body: new { jql, maxResults = 1 });
        replay = await Send(find, body: new { jql, maxResults = 1, nextPageToken = (string?)repeat["nextPageToken"] });
        Assert.Equal("100", (string?)repeat["issues"]![0]!["id"]);
        Assert.Equal("100", (string?)replay["issues"]![0]!["id"]);
        Assert.True((bool)replay["isLast"]!);
    }
}
