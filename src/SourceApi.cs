using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using System.Text.Json;
using static Simulator.SourceReply;

namespace Simulator;

public static class SourceApi
{
    public static void Map(WebApplication app)
    {
        Route<Registration>("reset", "admin", "Replace only this instance and seed its fixture.");
        Route<Change>("edit", "admin", "Replace ticket at expected revision. Zero creates. Omit ticket to delete.");
        Route<Sequence>("fault", "admin", "Replace ordered steps for one operation. Null remaining persists.");
        Route<Empty>("evidence", "admin", "Inspect history, attempts, effects and pending steps.");
        Route<Receipt>("receipt", "admin", "Record an externally observed response for a generated delivery.");
        Route<Lookup>("get", "reader", "Current record by immutable ID.", OperationKind.Get);
        Route<Search>("discover", "reader", "Repeat query with continuation until complete. Parent requires revision.", OperationKind.Discover);
        Route<Lookup>("gateway", "reader", "Generate a synthetic envelope without sending.", OperationKind.Gateway);
        Route<Update>("status", "writer", "Conditional direct projection.", OperationKind.Direct);
        Route<Update>("callback", "writer", "Conditional gateway projection.", OperationKind.Callback);

        void Route<T>(string path, string role, string description, OperationKind? operation = null) where T : class
        {
            var endpoint = app.MapPost("/v1/{run}/sources/{instance}/" + path,
                async (HttpContext http, Store db, string run, string instance, [FromBody] T input) =>
                {
                    var reply = !Fields.Valid(run) || !Fields.Valid(instance) || input is Registration r && !r.Valid()
                        ? Error(400, "INVALID_INPUT")
                        : await Execute(db, run, instance, (string)http.Items["credential"]!,
                            Guid.Parse(http.TraceIdentifier), input, operation);
                    if (reply.Delay > 0) await Task.Delay(reply.Delay, http.RequestAborted);
                    http.Response.StatusCode = reply.Status;
                    if (reply.Body.Code == "MALFORMED") await http.Response.WriteAsync("{");
                    else await http.Response.WriteAsJsonAsync(reply.Body);
                }).WithMetadata(new Access(role)).WithTags("sources")
                .WithDescription($"Requires {role} key. {description}").Produces<SourceAnswer>();
            foreach (int status in new[] { 400, 401, 403, 404, 409, 410, 413, 415, 422, 429, 503, 504 })
                endpoint.Produces<SourceAnswer>(status);
        }
    }

    internal static async Task<SourceReply> Execute(Store db, string run, string instance, string credential,
        Guid correlation, object input, OperationKind? operation)
    {
        await using var tx = await db.Database.BeginTransactionAsync();
        if (input is Registration)
            await db.Database.ExecuteSqlInterpolatedAsync(
                $"INSERT INTO sources VALUES ({run},{instance},jsonb_build_object()) ON CONFLICT DO NOTHING");
        var raw = await db.Database.SqlQuery<string>(
            $"""SELECT data::text AS "Value" FROM sources WHERE run={run} AND instance={instance} FOR UPDATE""")
            .SingleOrDefaultAsync();
        if (raw == null) return Error(404, "MISSING");
        var source = input is Registration config ? Source.Seed(config) : JsonSerializer.Deserialize<Source>(raw)!;
        if (input is VendorRequest vendor)
        {
            if (source.Config.Profile == null || vendor.Provider != source.Config.Provider)
                return Error(404, "MISSING");
            if (credential == source.Config.Writer && source.Config.Destination == Destination.Direct)
                vendor.Writer = true;
            else if (credential != source.Config.Reader || operation == OperationKind.Direct)
                return Error(403, "FORBIDDEN");
            vendor.Resolve(source);
        }
        else if (credential != "admin" && !(operation switch
        {
            OperationKind.Direct => source.Config.Profile == null && source.Config.Destination == Destination.Direct && credential == source.Config.Writer,
            OperationKind.Callback => source.Config.Destination == Destination.Callback && credential == source.Config.Writer,
            _ => credential == source.Config.Reader
        })) return Error(403, "FORBIDDEN");
        var reply = input is Registration ? new SourceReply(200, new("initialized")) :
            source.Execute(instance, correlation, input, operation);
        if (input is not Empty)
        {
            var json = JsonSerializer.Serialize(source);
            await db.Database.ExecuteSqlInterpolatedAsync(
                $"UPDATE sources SET data={json}::jsonb WHERE run={run} AND instance={instance}");
        }
        await tx.CommitAsync();
        return reply;
    }
}
