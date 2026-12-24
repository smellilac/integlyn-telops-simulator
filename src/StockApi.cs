using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Simulator;

public record StockPartition(string Source, StockSetup Setup);
public record StockGroup(StockSetup Primary, StockPartition[] Contributors);
public record StockStatus;
public record StockBrowse(int Offset = 0, string Search = "");

public static class StockApi
{
    public static void Map(WebApplication app)
    {
        Route<StockSetup>("reset", "Replace this partition, rotate its scope revision and revoke all cursors.", true);
        Route<StockGroup>("reset-group", "Atomically replace primary and listed contributors in this run and scope with one new scope revision.", true);
        Route<StockObservationRequest>("observe-group", "Re-observe warehouse and crm together from the warehouse partition. Retry with the identical key and preconditions.", true);
        Route<StockEdit>("edit", "Append one event at expectedCut. Index is zero based. Replay references a prior original edit by one-based replayVersion.", true);
        Route<StockStatus>("status", "Read cut, scopeRevision and remaining fault steps without consuming a step.", true);
        Route<StockBrowse>("browse", "Inspect up to 100 current synthetic rows without consuming collector faults.", true);
        Route<StockFault>("fault", "Replace the queue consumed by authorized data requests.", true);
        Route<Empty>("expire", "Invalidate continuations and require a new snapshot.", true);
        const string schema = "contracts-v1.2.0 integration/v1/inventory.schema.json#/$defs/";
        Route<StockQuery>("capabilities", "Returns sourceId, scopeId, scopeRevision, system, attributes, coverage percentage, subset, pageSize, snapshot, incremental, export and cut.");
        Route<StockQuery>("snapshot", schema + "snapshot. Direct or gateway. Repeat nextPage until complete. Use throughCursor for changes.");
        Route<StockQuery>("changes", schema + "changes. Repeat cursor and nextPage until complete. Resume at throughCursor. Rebaseline on 410.");
        Route<StockQuery>("export", "Base64 bytes of " + schema + "payload followed by " + schema + "manifest.");

        void Route<T>(string route, string description, bool admin = false) where T : class
        {
            var role = admin ? "admin" : "collector";
            var endpoint = app.MapPost("/v1/{run}/stock/{source}/{scope}/" + route,
                async (HttpContext http, Store db, string run, string source, string scope, [FromBody] T input) =>
                {
                    if (!Fields.Valid(run) || !Identifier(source) || !Identifier(scope)
                        || input is StockSetup config && !config.Valid()
                        || input is StockBrowse browse && (browse.Offset < 0 || browse.Search is not { Length: <= 128 })
                        || input is StockFault rule && rule.Steps is not { Length: <= 100 })
                        return Results.BadRequest(new { code = "INVALID_INPUT" });
                    var (result, fault) = await Execute(db, run, source, scope, route, input, (string)http.Items["credential"]!);
                    if (fault is StockFailure.Timeout or StockFailure.Delay) await Task.Delay(5000, http.RequestAborted);
                    if (fault == StockFailure.Lost)
                    {
                        http.Abort();
                        return Results.Empty;
                    }
                    if (fault == StockFailure.Malformed) return Results.Text("{", "application/json");
                    return Results.Json(result.Body, statusCode: result.Status);
                }).WithMetadata(new Access(role)).WithTags("stock").WithDescription($"Requires {role} key. {description}");
            if (route == "observe-group") endpoint.Produces<StockObservation>();
            else if (route == "export") endpoint.Produces<StockBatch>();
            else endpoint.Produces<Dictionary<string, object>>();
            foreach (int status in new[] { 400, 401, 403, 404, 409, 410, 413, 415, 429, 503, 504 })
                endpoint.Produces<Answer>(status);
        }
    }

    static bool Identifier(string s) => s is { Length: <= 63 } && Regex.IsMatch(s, @"\A[a-z0-9]+(-[a-z0-9]+)*\z");

    static async Task<StockResult> ResetGroup(Store db, string run, string source, string scope, StockGroup group)
    {
        if (group.Contributors is not { Length: >= 1 and <= 31 })
            return new(400, new { code = "INVALID_GROUP" });
        var partitions = group.Contributors.Append(new StockPartition(source, group.Primary)).ToArray();
        if (partitions.Any(p => p == null || !Identifier(p.Source) || p.Setup?.Valid() != true)
            || partitions.Select(p => p.Source).Distinct().Count() != partitions.Length
            || partitions.Any(p => p.Setup.Subset != group.Primary.Subset))
            return new(400, new { code = "INVALID_GROUP" });

        var revision = Guid.NewGuid();
        await using var tx = await db.Database.BeginTransactionAsync();
        foreach (var partition in partitions.OrderBy(p => p.Source, StringComparer.Ordinal))
        {
            var json = JsonSerializer.Serialize(new Stock(partition.Setup) { SharedRevision = revision });
            await db.Database.ExecuteSqlInterpolatedAsync(
                $"""
                INSERT INTO stock VALUES ({run},{partition.Source},{scope},{json}::jsonb)
                ON CONFLICT (run, source, scope) DO UPDATE SET data = EXCLUDED.data
                """);
        }
        await tx.CommitAsync();
        return new(200, new { cut = 0, scopeRevision = revision.ToString("N") });
    }

    static async Task<StockResult> ObserveGroup(Store db, string run, string source, string scope, StockObservationRequest request)
    {
        if (source != "warehouse" || request.IdempotencyKey == Guid.Empty
            || !Guid.TryParseExact(request.ExpectedScopeRevision, "N", out _)
            || request.ExpectedWarehouseCut < 0 || request.ExpectedCrmCut < 0)
            return new(400, new { code = "INVALID_INPUT" });

        await using var tx = await db.Database.BeginTransactionAsync();
        // Match reset-group's ordinal lock order, including when a reset is in flight.
        var crm = await Load(db, run, "crm", scope);
        var warehouse = await Load(db, run, source, scope);
        if (crm == null || warehouse == null) return new(404, new { code = "MISSING" });
        var count = warehouse.Observations.Count;
        var result = warehouse.Observe(crm, request);
        if (warehouse.Observations.Count != count)
        {
            await Save(db, run, "crm", scope, crm);
            await Save(db, run, source, scope, warehouse);
            await tx.CommitAsync();
        }
        return result;
    }

    static async Task<Stock?> Load(Store db, string run, string source, string scope)
    {
        var raw = await db.Database.SqlQuery<string>(
            $"""SELECT data::text AS "Value" FROM stock WHERE run={run} AND source={source} AND scope={scope} FOR UPDATE""")
            .SingleOrDefaultAsync();
        return raw == null ? null : JsonSerializer.Deserialize<Stock>(raw);
    }

    static Task Save(Store db, string run, string source, string scope, Stock state)
    {
        var json = JsonSerializer.Serialize(state);
        return db.Database.ExecuteSqlInterpolatedAsync(
            $"UPDATE stock SET data={json}::jsonb WHERE run={run} AND source={source} AND scope={scope}");
    }

    static async Task<(StockResult, StockFailure)> Execute(Store db, string run, string source, string scope,
        string route, object input, string credential)
    {
        if (input is StockObservationRequest request)
            return (await ObserveGroup(db, run, source, scope, request), StockFailure.None);
        if (input is StockGroup group)
            return (await ResetGroup(db, run, source, scope, group), StockFailure.None);
        await using var tx = await db.Database.BeginTransactionAsync();
        if (input is StockSetup)
            await db.Database.ExecuteSqlInterpolatedAsync(
                $"INSERT INTO stock VALUES ({run},{source},{scope},jsonb_build_object()) ON CONFLICT DO NOTHING");
        var state = input is StockSetup setup ? new Stock(setup) : await Load(db, run, source, scope);
        if (state == null) return (new(404, new { code = "MISSING" }), StockFailure.None);
        var fault = StockFailure.None;
        bool save = true;
        switch (input)
        {
            case StockStatus:
                return (new(200, new { cut = state.History.Count, state.ScopeRevision, remaining = state.Faults.Length }), fault);
            case StockBrowse browse:
                return (state.Browse(browse), fault);
            case StockEdit edit when !state.Apply(edit):
                return (new(409, new { code = "CUT_OR_RECORD_CONFLICT" }), fault);
            case StockFault sequence:
                state.Faults = sequence.Steps;
                break;
            case Empty:
                state.Floor = state.History.Count;
                state.Epoch++;
                break;
            case StockQuery:
                if (state.Setup.Reader != credential) return (new(403, new { code = "FORBIDDEN" }), fault);
                save = route != "capabilities" && state.Faults.Length > 0;
                if (save)
                {
                    fault = state.Faults[0];
                    state.Faults = state.Faults[1..];
                }
                break;
        }
        if (save) await Save(db, run, source, scope, state);
        await tx.CommitAsync();
        StockResult result = fault switch
        {
            StockFailure.Outage => new(503, new { code = "OUTAGE" }),
            StockFailure.Throttle => new(429, new { code = "THROTTLED" }),
            StockFailure.Timeout => new(504, new { code = "TIMEOUT" }),
            _ when input is StockQuery query => state.Read(source, scope, route, query, fault),
            _ => new(200, new { cut = state.History.Count, state.ScopeRevision })
        };
        return (result, fault);
    }
}
