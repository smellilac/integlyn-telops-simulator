using Microsoft.AspNetCore.Mvc;
using Microsoft.OpenApi;
using Microsoft.EntityFrameworkCore;
using System.Security.Cryptography;
using System.Text;

namespace Simulator;

public record CustomerRequest(string CustomerReference);
public record SimRequest(string Iccid);
public record PairRequest(string CustomerReference, string Iccid);
public record PlanRequest(string CustomerReference, string Iccid, string Tariff);
public record Activation(string Iccid, string IdempotencyKey, string? Tariff = null);
public record Synchronization(string CustomerReference, string Iccid, string IdempotencyKey, string? Tariff = null);
public record StatusRequest(string Iccid, string IdempotencyKey);
public record EligibilityChange(string Iccid, bool? Eligible);
public record Empty;
public record Access(string Role);

public static class Api
{
    public static void Contracts(IServiceCollection services)
    {
        services.AddOpenApi(options =>
        {
            options.AddDocumentTransformer((document, _, _) =>
            {
                document.Components ??= new();
                document.Components.SecuritySchemes = new Dictionary<string, IOpenApiSecurityScheme>
                {
                    ["RoleKey"] = new OpenApiSecurityScheme
                    {
                        Type = SecuritySchemeType.ApiKey,
                        Name = "X-Api-Key",
                        In = ParameterLocation.Header,
                        Description = "Separate file secret per route group. The route description names the role."
                    }
                };
                foreach (var path in document.Paths.Values)
                    foreach (var operation in path.Operations!.Values)
                        operation.Security = [new() { [new OpenApiSecuritySchemeReference("RoleKey", document)] = [] }];
                return Task.CompletedTask;
            });
        });
    }

    public static void Configure(WebApplication app)
    {
        var keys = new[] { "crm", "inventory", "eligibility", "operator", "billing", "admin" }
            .ToDictionary(role => role, role => Secret(role));
        foreach (var name in new[] { "reader1", "reader2", "writer1", "writer2", "collector1", "collector2" })
            if (File.Exists("/run/secrets/" + name)) keys.Add(name, Secret(name));
        if (keys.Values.Distinct().Count() != keys.Count) throw new InvalidOperationException("Use separate role keys.");
        SourceApi.Map(app);
        VendorApi.Map(app);
        StockApi.Map(app);
        app.UseRouting();
        app.Use(async (context, next) =>
        {
            var id = Guid.TryParse(context.Request.Headers["X-Correlation-Id"], out var supplied) ? supplied : Guid.NewGuid();
            context.TraceIdentifier = id.ToString();
            context.Response.Headers["X-Correlation-Id"] = context.TraceIdentifier;
            var role = context.GetEndpoint()?.Metadata.GetMetadata<Access>()?.Role;
            try
            {
                var match = role == null ? null : keys.FirstOrDefault(pair =>
                    (role == pair.Key || (role is "reader" or "writer" or "collector" && pair.Key.StartsWith(role, StringComparison.Ordinal))
                    || (role == "projection" && pair.Key is "reader1" or "reader2" or "writer1" or "writer2"))
                    && CryptographicOperations.FixedTimeEquals(Encoding.UTF8.GetBytes(pair.Value),
                        Encoding.UTF8.GetBytes(context.Request.Headers["X-Api-Key"].ToString()))).Key;
                if (role != null && match == null)
                {
                    await Send(context, Reply.Error(401, "UNAUTHORIZED"));
                    return;
                }
                context.Items["credential"] = match;
                await next();
            }
            catch (Exception ex) when (!context.Response.HasStarted && !context.RequestAborted.IsCancellationRequested)
            {
                context.Response.Clear();
                context.Response.Headers["X-Correlation-Id"] = context.TraceIdentifier;
                await Send(context, ex is BadHttpRequestException bad
                    ? Reply.Error(bad.StatusCode, "INVALID_REQUEST") : Reply.Error(503, "SERVICE_UNAVAILABLE"));
            }
            finally
            {
                app.Logger.LogInformation("Request {Correlation} {Role} {Route} {Status}",
                    id, role, context.GetEndpoint()?.DisplayName, context.Response.StatusCode);
            }
        });

        app.MapOpenApi();
        app.MapGet("/health", () => Results.Ok()).ExcludeFromDescription();
        app.MapGet("/ready", async (Store store) =>
        {
            await store.Scenarios.AnyAsync();
            return Results.Ok();
        }).ExcludeFromDescription();

        Map<CustomerRequest>("crm", "customer", ActionId.Customer, x => new(x.CustomerReference));
        Map<PairRequest>("crm", "ownership", ActionId.Ownership, x => new(x.CustomerReference, x.Iccid));
        Map<SimRequest>("inventory", "lookup", ActionId.Inventory, x => new(Iccid: x.Iccid));
        Map<PairRequest>("eligibility", "check", ActionId.Eligibility, x => new(x.CustomerReference, x.Iccid));
        Map<PairRequest>("crm", "eligibility", ActionId.Eligibility, x => new(x.CustomerReference, x.Iccid));
        Map<PlanRequest>("eligibility", "tariff", ActionId.Tariff, x => new(x.CustomerReference, x.Iccid, x.Tariff));
        Map<SimRequest>("operator", "state", ActionId.State, x => new(Iccid: x.Iccid));
        Map<Activation>("operator", "activate", ActionId.Activate, x => new(null, x.Iccid, x.Tariff, x.IdempotencyKey));
        Map<StatusRequest>("operator", "status", ActionId.ActivationStatus, x => new(null, x.Iccid, Key: x.IdempotencyKey));
        Map<Synchronization>("billing", "synchronize", ActionId.Synchronize,
            x => new(x.CustomerReference, x.Iccid, x.Tariff, x.IdempotencyKey));
        Map<StatusRequest>("billing", "status", ActionId.BillingStatus, x => new(null, x.Iccid, Key: x.IdempotencyKey));
        Map<PairRequest>("billing", "verify", ActionId.Verify, x => new(x.CustomerReference, x.Iccid));
        Map<Empty>("admin", "catalog", ActionId.Catalog, _ => new());
        Map<Selection>("admin", "reset", ActionId.Reset, x => new(Selection: x));
        Map<Rule>("admin", "fault", ActionId.Fault, x => new(Rule: x));
        Map<EligibilityChange>("admin", "eligibility", ActionId.SetEligibility, x => new(Iccid: x.Iccid, Eligible: x.Eligible));
        Map<Empty>("admin", "evidence", ActionId.Evidence, _ => new());

        void Map<T>(string role, string route, ActionId action, Func<T, Input> convert) where T : class
        {
            var description = $"Requires {role} key. {action}. " + (action switch
            {
                ActionId.Activate or ActionId.Synchronize => "Same key and payload replay the operation. Changed payload returns 409. Reconcile 504 by ICCID and key.",
                ActionId.ActivationStatus => "active, not_executed, pending or unknown for this ICCID and activation key.",
                ActionId.BillingStatus => "synchronized, not_executed or unknown for this ICCID and billing key.",
                ActionId.Reset => "Creates or replaces this run including counters, keys and faults.",
                ActionId.Fault => "Target customer for Customer, ICCID otherwise. Remaining null persists and zero removes.",
                _ => "Business refusals use accepted=false or a status. Technical errors never imply acceptance."
            });
            var endpoint = app.MapPost($"/v1/{{run}}/{role}/{route}",
                async (HttpContext http, Store store, string run, [FromBody] T body) =>
                {
                    var input = convert(body);
                    if (!Fields.Valid(run) || !Fields.Valid(action, input))
                    {
                        await Send(http, Reply.Error(400, "INVALID_INPUT"));
                        return;
                    }
                    var reply = action == ActionId.Catalog
                        ? new Reply(200, new(Catalog: Demonstrations.Catalog))
                        : await store.Execute(run, Guid.Parse(http.TraceIdentifier), action, input);
                    if (reply.DelayMs > 0) await Task.Delay(reply.DelayMs, http.RequestAborted);
                    await Send(http, reply);
                }).WithMetadata(new Access(role)).WithTags(role).WithDescription(description).Produces<Answer>();
            foreach (var status in new[] { 400, 401, 404, 409, 413, 415, 422, 429, 503, 504 })
                endpoint.Produces<Answer>(status);
        }
    }

    static Task Send(HttpContext context, Reply reply)
    {
        context.Response.StatusCode = reply.Status;
        return context.Response.WriteAsJsonAsync(reply.Body);
    }

    public static string Secret(string name)
    {
        var value = File.ReadAllText("/run/secrets/" + name).Trim();
        if (value.Length < 32 || !value.All(char.IsAsciiLetterOrDigit))
            throw new InvalidOperationException($"Invalid secret file for {name}");
        return value;
    }
}
