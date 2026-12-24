using System.Security.Cryptography;
using System.Text.Json;
using Simulator;
using Xunit;

namespace Unit;

public class StockTests
{
    [Fact]
    public void BrowseFiltersCurrentRowsWithoutChangingTheStream()
    {
        var stock = new Stock(new(StockSystem.Crm, "collector2", Size: 102));
        Assert.True(stock.Apply(new(0, StockAction.Withdraw, 0)));
        JsonElement Browse(StockBrowse query) => JsonSerializer.SerializeToElement(stock.Browse(query).Body);
        Assert.Equal(100, Browse(new()).GetProperty("rows").GetArrayLength());
        Assert.Equal(1, Browse(new(100)).GetProperty("rows").GetArrayLength());
        Assert.Equal(0, Browse(new(Search: "row-0")).GetProperty("total").GetInt32());
        Assert.Equal(1, Browse(new(Search: "0000000000000000102")).GetProperty("total").GetInt32());
        Assert.Single(stock.History);
    }

    static Dictionary<string, object> Page(Stock stock, string route = "snapshot", StockQuery? query = null,
        StockFailure fault = default) =>
        Assert.IsType<Dictionary<string, object>>(stock.Read("warehouse", "all", route, query ?? new(), fault).Body);

    static Dictionary<string, object>[] Rows(Dictionary<string, object> page) =>
        Assert.IsType<Dictionary<string, object>[]>(page["records"]);

    [Fact]
    public void InterruptedReplayReconcilesToCleanRows()
    {
        var setup = new StockSetup(StockSystem.Inventory, "collector1", Size: 2, PageSize: 1);
        var stock = new Stock(setup);
        var first = Page(stock);
        var baseline = Page(stock, query: new(NextPage: (string)first["nextPage"]));
        var query = new StockQuery((string)baseline["throughCursor"]);
        Assert.True(stock.Apply(new(0, StockAction.Suspend, 0)));
        Assert.True(stock.Apply(new(0, StockAction.Withdraw, 1)));
        var page = Page(stock, "changes", query);
        var next = query with { NextPage = (string)page["nextPage"] };
        Assert.Equal(503, stock.Read("warehouse", "all", "changes", next, StockFailure.MissingFinal).Status);
        Assert.True(stock.Apply(new(0, StockAction.Replay, 2, 1)));
        var terminal = Page(stock, "changes", next);
        Assert.Equal(page["intervalId"], terminal["intervalId"]);
        Assert.Equal(2, terminal["reportedCount"]);
        Assert.Equal("DELETE", Assert.Single((List<StockDelta>)terminal["changes"]).Operation);
        var replay = Page(stock, "changes", new((string)terminal["throughCursor"]));
        Assert.Equal(JsonSerializer.Serialize(page["changes"]), JsonSerializer.Serialize(replay["changes"]));
        var clean = new Stock(setup);
        Assert.True(clean.Apply(new(0, StockAction.Withdraw, 0)));
        Assert.Equal(JsonSerializer.Serialize(Rows(Page(clean))), JsonSerializer.Serialize(Rows(Page(stock))));
    }

    sealed class SourceClock : TimeProvider
    {
        public DateTimeOffset Now { get; set; } = DateTimeOffset.UnixEpoch.AddYears(56);
        public override DateTimeOffset GetUtcNow() => Now;
    }

    [Fact]
    public void ReobservationPinsPagesWithoutChangingRowsOrFeedPositions()
    {
        var clock = new SourceClock();
        var revision = Guid.NewGuid();
        var stock = new Stock(new(StockSystem.Inventory, "collector1", PageSize: 1,
            Start: clock.Now.UtcDateTime.AddDays(-2)))
        { SharedRevision = revision, Clock = clock };
        var crm = new Stock(new(StockSystem.Crm, "collector2", Attributes: ["customerRef"],
            Start: clock.Now.UtcDateTime.AddDays(-2)))
        { SharedRevision = revision };
        var initial = Page(stock);
        while (!(bool)initial["complete"])
            initial = Page(stock, query: new(NextPage: (string)initial["nextPage"]));
        var changes = new StockQuery((string)initial["throughCursor"]);
        var baseline = Page(crm);
        var cursor = new StockQuery((string)baseline["throughCursor"]);
        Assert.True(stock.Apply(new(0, StockAction.Provider, 0)));
        Assert.True(stock.Apply(new(0, StockAction.Tariff, 1)));
        var original = Page(stock);
        var request = new StockObservationRequest(revision.ToString("N"), 2, 0, Guid.NewGuid());
        var first = Assert.IsType<StockObservation>(stock.Observe(crm, request).Body);
        Assert.True(first.ObservedAt > ((DateTime)original["observedAt"]).AddSeconds(7200));
        var snapshot = Page(stock);
        Assert.Equal(first.Warehouse.SnapshotId, snapshot["snapshotId"]);
        Assert.Equal(JsonSerializer.Serialize(Rows(original)), JsonSerializer.Serialize(Rows(snapshot)));
        var idle = Page(crm, "changes", cursor);
        Assert.Equal(true, idle["complete"]);
        Assert.Empty((List<StockDelta>)idle["changes"]);
        Assert.Equal(cursor.Cursor, idle["throughCursor"]);
        Assert.Equal(first.ObservedAt, idle["observedAt"]);
        Assert.Equal(first.ObservedAt, Page(crm, "changes", cursor)["observedAt"]);
        var interval = Page(stock, "changes", changes);
        var repeat = request with { IdempotencyKey = Guid.NewGuid() };
        Assert.Equal(409, stock.Observe(crm, repeat).Status);
        clock.Now = clock.Now.AddMinutes(1);
        var second = Assert.IsType<StockObservation>(stock.Observe(crm, repeat).Body);
        Assert.True(second.ObservedAt > first.ObservedAt);
        Assert.Equal(first.Warehouse.RecordsSha256, second.Warehouse.RecordsSha256);
        Assert.NotEqual(first.Warehouse.SnapshotId, second.Warehouse.SnapshotId);
        var batch = Assert.IsType<StockBatch>(stock.Read("warehouse", "all", "export", new(), default).Body);
        Assert.Equal(second.Warehouse.SnapshotId, batch.Manifest!["importId"]);
        Assert.Equal(second.ObservedAt, batch.Manifest["observedAt"]);
        clock.Now = clock.Now.AddMinutes(1);
        Assert.True(stock.Apply(new(0, StockAction.Suspend, 2)));
        Assert.True((DateTime)Page(stock)["observedAt"] > second.ObservedAt);
        Assert.Equal(first, stock.Observe(crm, request).Body);
        var next = Page(stock, query: new(NextPage: (string)snapshot["nextPage"]));
        Assert.Equal(first.ObservedAt, next["observedAt"]);
        Assert.Equal(snapshot["snapshotId"], next["snapshotId"]);
        var terminal = Page(stock, "changes", changes with { NextPage = (string)interval["nextPage"] });
        Assert.Equal(interval["intervalId"], terminal["intervalId"]);
        Assert.Equal(first.ObservedAt, terminal["observedAt"]);
        Assert.Equal(true, terminal["complete"]);
        Assert.Equal("renewal-2", Assert.Single((List<StockDelta>)terminal["changes"]).Record!["tariffRef"]);
    }

    [Fact]
    public void IdleIntervalsKeepTheObservationUntilAnEdit()
    {
        var stock = new Stock(new(StockSystem.Inventory, "collector1"));
        var baseline = Page(stock);
        Assert.Equal(true, baseline["complete"]);
        var query = new StockQuery((string)baseline["throughCursor"]);
        for (int i = 0; i < 3; i++)
        {
            var idle = Page(stock, "changes", query);
            Assert.Equal(true, idle["complete"]);
            Assert.Equal(0, idle["reportedCount"]);
            Assert.Empty((List<StockDelta>)idle["changes"]);
            Assert.False(idle.ContainsKey("nextPage"));
            Assert.Equal(query.Cursor, idle["fromCursor"]);
            Assert.Equal(query.Cursor, idle["throughCursor"]);
            Assert.Equal(baseline["observedAt"], idle["observedAt"]);
        }
        Assert.True(stock.Apply(new(0, StockAction.Suspend, 0)));
        var changed = Page(stock, "changes", query);
        Assert.NotEqual(query.Cursor, changed["throughCursor"]);
        Assert.True((DateTime)changed["observedAt"] > (DateTime)baseline["observedAt"]);
        Assert.Equal("SUSPENDED", Assert.Single((List<StockDelta>)changed["changes"]).Record!["service"]);
    }

    [Fact]
    public void ReplayIsAFeedEntryOnly()
    {
        var stock = new Stock(new(StockSystem.Inventory, "collector1", Size: 1));
        var query = new StockQuery((string)Page(stock)["throughCursor"]);
        Assert.True(stock.Apply(new(0, StockAction.Suspend, 0)));
        Assert.False(stock.Apply(new(1, StockAction.Replay, 1, 1)));
        Assert.False(stock.Apply(new(0, StockAction.Replay, 1, 2)));
        Assert.False(stock.Apply(new(0, StockAction.Activate, 1, 1)));
        var malformed = Page(stock, "changes", query, StockFailure.DuplicateChange);
        Assert.Equal(1, malformed["reportedCount"]);
        Assert.Equal(2, ((List<StockDelta>)malformed["changes"]).Count);
        Assert.True(stock.Apply(new(0, StockAction.Replay, 1, 1)));
        Assert.False(stock.Apply(new(0, StockAction.Replay, 2, 2)));
        var valid = Page(stock, "changes", query);
        Assert.Equal(2, valid["reportedCount"]);
        var entries = (List<StockDelta>)valid["changes"];
        Assert.Equal(2, entries.Count);
        var original = JsonSerializer.Serialize(entries[0]);
        Assert.Equal(original, JsonSerializer.Serialize(entries[1]));
        Assert.Equal(JsonSerializer.Serialize(valid), JsonSerializer.Serialize(Page(stock, "changes", query)));
        foreach (var action in new[] { StockAction.Reactivate, StockAction.Withdraw })
        {
            Assert.True(stock.Apply(new(0, action, stock.History.Count)));
            var latest = Page(stock);
            Assert.True(stock.Apply(new(0, StockAction.Replay, stock.History.Count, 1)));
            stock = JsonSerializer.Deserialize<Stock>(JsonSerializer.Serialize(stock))!;
            var replay = Page(stock, "changes", new((string)latest["throughCursor"]));
            Assert.Equal(1, replay["reportedCount"]);
            Assert.Equal(original, JsonSerializer.Serialize(Assert.Single((List<StockDelta>)replay["changes"])));
            Assert.Equal(JsonSerializer.Serialize(Rows(latest)), JsonSerializer.Serialize(Rows(Page(stock))));
        }
        Assert.Empty(Rows(Page(stock)));
        Assert.False(stock.Apply(new(0, StockAction.Assign, 6)));
        Assert.True(stock.Apply(new(0, StockAction.Add, 6)));
    }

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
        foreach (var action in Enum.GetValues<StockAction>().Except([StockAction.Delete, StockAction.Replay]))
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
