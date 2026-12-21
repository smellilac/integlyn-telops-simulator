using System.Security.Cryptography;
using System.Text.Json;
using Simulator;
using Xunit;

namespace Unit;

public class StockTests
{
    static Dictionary<string, object> Page(Stock stock, string route = "snapshot", StockQuery? query = null,
        StockFailure fault = default) =>
        Assert.IsType<Dictionary<string, object>>(stock.Read("warehouse", "all", route, query ?? new(), fault).Body);

    static Dictionary<string, object>[] Rows(Dictionary<string, object> page) =>
        Assert.IsType<Dictionary<string, object>[]>(page["records"]);

    [Fact]
    public void StableCuts()
    {
        var stock = new Stock(new(StockSystem.Inventory, "collector1", PageSize: 2));
        var page = Page(stock);
        StockQuery next = new(NextPage: (string)page["nextPage"]);
        Assert.True(stock.Apply(new(2, StockAction.Delete, 0)));
        Assert.False(stock.Apply(new(2, StockAction.Assign, 0)));
        var restored = JsonSerializer.Deserialize<Stock>(JsonSerializer.Serialize(stock))!;
        Assert.Equal("row-2", Rows(Page(restored, query: next))[0]["recordId"]);
        var fresh = new StockQuery(NextPage: (string)Page(stock)["nextPage"]);
        Assert.Equal("row-3", Rows(Page(stock, query: fresh))[0]["recordId"]);
        Assert.Equal(410, new Stock(stock.Setup).Read("x", "scope", "snapshot", next, default).Status);
        Assert.Equal(1, Page(restored, query: next, fault: StockFailure.DuplicatePage)["page"]);
        Assert.Equal(4, Page(restored)["reportedCount"]);
    }

    [Fact]
    public void BoundLifecycleReplay()
    {
        var stock = new Stock(new(StockSystem.Operator, "collector1"));
        for (int i = 0; i < 64; i++)
            Assert.True(stock.Apply(new(0, i % 2 == 0 ? StockAction.Suspend : StockAction.Reactivate, i)));
        Assert.False(stock.Apply(new(0, StockAction.Suspend, 64)));
        Assert.True(stock.Apply(new(1, StockAction.Suspend, 64)));
    }

    [Fact]
    public void IntervalSurvivesConcurrentEdit()
    {
        var stock = new Stock(new(StockSystem.Crm, "collector1", Size: 1, PageSize: 1));
        var query = new StockQuery((string)Page(stock)["throughCursor"]);
        Assert.True(stock.Apply(new(0, StockAction.Reassign, 0)));
        Assert.True(stock.Apply(new(0, StockAction.Tariff, 1)));
        var first = Page(stock, "changes", query);
        Assert.True(stock.Apply(new(0, StockAction.Withdraw, 2)));
        var last = Page(stock, "changes", query with { NextPage = (string)first["nextPage"] });
        Assert.Equal(first["intervalId"], last["intervalId"]);
        Assert.Equal(true, last["complete"]);
        Assert.Equal(2, Assert.Single((List<StockDelta>)last["changes"]).Record!["version"]);
        var next = Page(stock, "changes", new((string)last["throughCursor"]));
        Assert.Equal(3, Assert.Single((List<StockDelta>)next["changes"]).Version);
        Assert.Empty((List<StockDelta>)Page(stock, "changes", new((string)next["throughCursor"]))["changes"]);
    }

    [Fact]
    public void Reconcile()
    {
        var stock = new Stock(new(StockSystem.Gateway, "collector1", Size: 0));
        var initial = Page(stock);
        Assert.Empty(Rows(initial));
        Assert.Equal(true, initial["complete"]);
        StockQuery query = new((string)initial["throughCursor"]);
        foreach (var action in Enum.GetValues<StockAction>().Except([StockAction.Delete]))
            Assert.True(stock.Apply(new(0, action, stock.History.Count)));
        List<StockDelta> Changes(StockFailure fault) =>
            Assert.IsType<List<StockDelta>>(Page(stock, "changes", query, fault)["changes"]);
        var changes = Changes(default);
        Assert.Equal("DELETE", changes.Last().Operation);
        Assert.Equal("DISABLED", changes[^2].Record!["service"]);
        Assert.Equal(changes.Count, changes.Last().Version);
        Assert.Equal(changes.Count + 1, Changes(StockFailure.DuplicateChange).Count);
        Assert.Equal("DELETE", Changes(StockFailure.Reverse)[0].Operation);
        Assert.Empty(Rows(Page(stock)));
    }

    [Fact]
    public void EquivalentAndPartial()
    {
        var setup = new StockSetup(StockSystem.Inventory, "collector1");
        var stock = new Stock(setup);
        var rows = Rows(Page(stock));
        Assert.Equal("0000000000000000001", rows[0]["iccid"]);
        Assert.Equal("OFFLINE", rows[1]["connectivity"]);
        Assert.Equal("UNASSIGNED", rows[2]["assignment"]);
        Assert.Equal(JsonSerializer.Serialize(rows), JsonSerializer.Serialize(Rows(Page(new(setup with { System = StockSystem.Gateway })))));
        var partial = Rows(Page(new(setup with { Attributes = ["service"], Offset = 1 })));
        Assert.Equal(rows[1]["iccid"], partial[0]["iccid"]);
        Assert.False(partial[0].ContainsKey("assignment"));
        StockBatch Batch(StockFailure fault = default) =>
            Assert.IsType<StockBatch>(stock.Read("warehouse", "all", "export", new(), fault).Body);
        var batch = Batch();
        Assert.Equal(batch.Payload, Batch().Payload);
        Assert.Equal(JsonSerializer.Serialize(rows, JsonSerializerOptions.Web),
            JsonDocument.Parse(batch.Payload).RootElement.GetProperty("records").GetRawText());
        Assert.Null(Batch(StockFailure.MissingManifest).Manifest);
        Assert.Equal(6, Batch(StockFailure.Count).Manifest!["recordCount"]);
        Assert.Equal(batch.Manifest!["importId"], Batch(StockFailure.Reuse).Manifest!["importId"]);
        Assert.NotEqual(batch.Payload, Batch(StockFailure.Reuse).Payload);
        foreach (var fault in new[] { StockFailure.Partial, StockFailure.Corrupt })
            Assert.NotEqual(batch.Manifest["sha256"], Convert.ToHexStringLower(SHA256.HashData(Batch(fault).Payload)));
    }
}
