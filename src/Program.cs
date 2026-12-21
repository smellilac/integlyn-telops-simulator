using Microsoft.EntityFrameworkCore;
using Npgsql;
using Simulator;
using System.Text.Json.Serialization;

if (args is ["probe"])
{
    using var client = new HttpClient();
    using var response = await client.GetAsync("http://127.0.0.1:8080/ready");
    return response.IsSuccessStatusCode ? 0 : 1;
}

bool migrate = args is ["migrate"];
var connection = new NpgsqlConnectionStringBuilder
{
    Host = "db",
    Database = "simulator",
    Username = migrate ? "postgres" : "sim_runtime",
    Password = Api.Secret(migrate ? "owner" : "runtime")
};
var builder = WebApplication.CreateBuilder(args);
builder.Logging.ClearProviders();
builder.Logging.AddJsonConsole();
builder.Logging.AddFilter("Microsoft", LogLevel.None);
builder.Services.AddDbContext<Store>(o => o.UseNpgsql(connection.ConnectionString));
builder.WebHost.ConfigureKestrel(o => o.Limits.MaxRequestBodySize = 16384);
builder.Services.Configure<RouteHandlerOptions>(o => o.ThrowOnBadRequest = true);
builder.Services.ConfigureHttpJsonOptions(o =>
{
    o.SerializerOptions.Converters.Add(new JsonStringEnumConverter(allowIntegerValues: false));
    o.SerializerOptions.RespectRequiredConstructorParameters = true;
    o.SerializerOptions.UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow;
    o.SerializerOptions.DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull;
});
Api.Contracts(builder.Services);
var app = builder.Build();
if (migrate)
{
    using var scope = app.Services.CreateScope();
    var db = scope.ServiceProvider.GetRequiredService<Store>().Database;
    await db.MigrateAsync();
    await db.ExecuteSqlRawAsync("""
        GRANT SELECT, INSERT, UPDATE ON "Scenarios" TO sim_runtime;
        GRANT SELECT, INSERT, UPDATE ON sources TO sim_runtime;
        GRANT SELECT, INSERT, UPDATE ON stock TO sim_runtime;
        GRANT INSERT ON "Events" TO sim_runtime;
        GRANT SELECT ("Id") ON "Events" TO sim_runtime;
        """);
    return 0;
}
Api.Configure(app);
app.Run();
return 0;
