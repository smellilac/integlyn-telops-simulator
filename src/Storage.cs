using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Design;
using System.Text.Json;

namespace Simulator;

public sealed class Store(DbContextOptions<Store> options) : DbContext(options)
{
    public DbSet<Scenario> Scenarios => Set<Scenario>();
    public DbSet<Audit> Events => Set<Audit>();

    // One lock per isolated run. Fault consumption, effects and audit commit together.
    public async Task<Reply> Execute(string run, Guid correlation, ActionId action, Input input)
    {
        await using var tx = await Database.BeginTransactionAsync();
        if (action == ActionId.Reset)
            await Database.ExecuteSqlInterpolatedAsync(
                $"""INSERT INTO "Scenarios" ("Id","Data") VALUES ({run}, jsonb_build_object()) ON CONFLICT DO NOTHING""");

        var row = await Scenarios.FromSqlInterpolated(
            $"""SELECT * FROM "Scenarios" WHERE "Id" = {run} FOR UPDATE""").SingleOrDefaultAsync();
        if (row is null) return Reply.Error(404, "RUN_NOT_INITIALIZED");

        var state = action == ActionId.Reset ? Demonstrations.Create(input.Selection ?? new()) : JsonSerializer.Deserialize<World>(row.Data)!;
        var reply = state.Call(action, input);
        if (action != ActionId.Evidence && (reply.Status < 400 || !action.IsAdmin()))
            row.Data = JsonSerializer.Serialize(state);

        Events.Add(new Audit
        {
            Run = run,
            Correlation = correlation,
            At = DateTime.UtcNow,
            Action = input.Rule is { } rule ? $"Fault/{rule.Action}/{rule.Mode}" : action.ToString(),
            Target = input.Rule?.Target ?? input.Iccid ?? input.CustomerReference,
            Outcome = reply.Body.Code ?? reply.Body.Status ?? "OK"
        });
        await SaveChangesAsync();
        await tx.CommitAsync();
        return reply;
    }
}

public sealed class Scenario
{
    public required string Id { get; set; }
    [System.ComponentModel.DataAnnotations.Schema.Column(TypeName = "jsonb")]
    public required string Data { get; set; }
}

public sealed class Audit
{
    public long Id { get; set; }
    public required string Run { get; set; }
    public Guid Correlation { get; set; }
    public DateTime At { get; set; }
    public required string Action { get; set; }
    public string? Target { get; set; }
    public required string Outcome { get; set; }
}

public sealed class DesignFactory : IDesignTimeDbContextFactory<Store>
{
    public Store CreateDbContext(string[] args) =>
        new(new DbContextOptionsBuilder<Store>().UseNpgsql().Options);
}
