using Microsoft.AspNetCore.Mvc;
using System.Text.Json;

namespace Simulator;

public record JiraSearch(string Jql, string[]? Fields = null, int MaxResults = 50, string? NextPageToken = null);

public static class VendorApi
{
    public static void Map(WebApplication app)
    {
        const string root = "/v1/{run}/sources/{instance}";
        const string data = root + "/api/data/v9.2/{table}";
        const string issue = root + "/rest/api/3/issue/{record}";
        const string transitions = issue + "/transitions";

        Describe(app.MapGet(data, (HttpContext http, Store db, string table) =>
        {
            var q = http.Request.Query;
            var preferences = http.Request.Headers["Prefer"].ToString().Split(',', StringSplitOptions.TrimEntries);
            var size = preferences.FirstOrDefault(x => x.StartsWith("odata.maxpagesize=", StringComparison.Ordinal));
            if (q.Any(x => x.Value.Count != 1 || x.Key is not ("$select" or "$filter" or "$orderby" or "$skiptoken" or "$deltatoken"))
                || q.ContainsKey("$skiptoken") && q.ContainsKey("$deltatoken"))
                throw new BadHttpRequestException("Unsupported query");
            var search = new VendorSearch(table, q["$select"], q["$filter"], q["$orderby"],
                size == null ? 50 : int.TryParse(size.Split('=')[1], out int n) ? n : 0,
                preferences.Contains("odata.track-changes"));
            bool delta = q.ContainsKey("$deltatoken");
            return Run(http, db, new(Provider.Dynamics, table, Search: search,
                Token: q[delta ? "$deltatoken" : "$skiptoken"], Delta: delta), OperationKind.Discover);
        }), "reader", "Tracked parent keys or ordered children. See docs/vendors.md for Prefer and query options.");

        Describe(app.MapGet(data + "({record})", (HttpContext http, Store db, string table, string record) =>
            Run(http, db, new(Provider.Dynamics, table, record, new(table, http.Request.Query["$select"], null, null, 1, false)),
                OperationKind.Get)), "projection", "Read by GUID. Direct writer can select only primary and projection fields.");
        Describe(app.MapPatch(data + "({record})", (HttpContext http, Store db, string table, string record, [FromBody] JsonElement body) =>
            Run(http, db, new(Provider.Dynamics, table, record, Body: body, Match: http.Request.Headers.IfMatch),
                OperationKind.Direct)), "writer", "Patch configured projection columns with exact If-Match.", true);

        Describe(app.MapPost(root + "/rest/api/3/search/jql", (HttpContext http, Store db, [FromBody] JiraSearch query) =>
        {
            if (query.Fields?.Any(x => !Fields.Valid(x)) == true || string.IsNullOrWhiteSpace(query.Jql))
                throw new BadHttpRequestException("Invalid search");
            return Run(http, db, new(Provider.Jira, "", Search: new("",
                query.Fields == null ? null : string.Join(',', query.Fields), query.Jql, null, query.MaxResults, false),
                Token: query.NextPageToken), OperationKind.Discover);
        }), "reader", "Enhanced search by project and optional updated window, ordered by updated and id.");
        Describe(app.MapGet(root + "/rest/api/3/myself", (HttpContext http, Store db) =>
            Run(http, db, new(Provider.Jira, "", Myself: true), OperationKind.Get)),
            "projection", "Active synthetic UTC account for the bound role.");
        Describe(app.MapGet(issue, (HttpContext http, Store db, string record) =>
            Run(http, db, new(Provider.Jira, "", record, new("", http.Request.Query["fields"], null, null, 1, false)),
                OperationKind.Get)), "projection", "Issue by immutable ID or current key. Writer may select only projection and scope.");
        Describe(app.MapGet(transitions, (HttpContext http, Store db, string record) =>
            Run(http, db, new(Provider.Jira, "", record, Transition: true), OperationKind.Get)),
            "projection", "Available workflow transition.");
        Describe(app.MapPut(issue, (HttpContext http, Store db, string record, [FromBody] JsonElement body) =>
            Run(http, db, new(Provider.Jira, "", record, Body: body), OperationKind.Direct)),
            "writer", "Edit dedicated result field.", true);
        Describe(app.MapPost(transitions, (HttpContext http, Store db, string record, [FromBody] JsonElement body) =>
            Run(http, db, new(Provider.Jira, "", record, Transition: true, Body: body), OperationKind.Direct)),
            "writer", "Apply configured transition and optional result field.", true);
    }

    static void Describe(RouteHandlerBuilder route, string role, string description, bool write = false)
    {
        route.WithMetadata(new Access(role)).WithTags("vendors").WithDescription($"Requires {role} key. {description}")
            .Produces(write ? 204 : 200);
        foreach (int status in new[] { 400, 401, 403, 404, 409, 410, 412, 413, 415, 422, 429, 500, 503, 504 })
            route.Produces(status);
    }

    static async Task Run(HttpContext http, Store db, VendorRequest request, OperationKind operation)
    {
        string run = (string)http.Request.RouteValues["run"]!;
        string instance = (string)http.Request.RouteValues["instance"]!;
        if (!Fields.Valid(run) || !Fields.Valid(instance)) throw new BadHttpRequestException("Invalid scope");
        var reply = await SourceApi.Execute(db, run, instance, (string)http.Items["credential"]!,
            Guid.Parse(http.TraceIdentifier), request, operation);
        if (reply.Delay > 0) await Task.Delay(reply.Delay, http.RequestAborted);
        http.Response.StatusCode = reply.Status;
        if (reply.Status == 429) http.Response.Headers.RetryAfter = "3";
        if (reply.Status == 204) return;
        if (reply.Body.Code == "MALFORMED")
        {
            http.Response.ContentType = "application/json";
            await http.Response.WriteAsync("{");
            return;
        }
        object error = request.Provider == Provider.Jira
            ? new { errorMessages = new[] { reply.Body.Code }, errors = new { } }
            : new { error = new { code = reply.Body.Code, message = reply.Body.Code } };
        await http.Response.WriteAsJsonAsync(reply.Status == 200 ? request.Output : error);
    }
}
