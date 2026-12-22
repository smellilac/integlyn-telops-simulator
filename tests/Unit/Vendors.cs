using Simulator;
using Xunit;

namespace Unit;

public class Vendors
{
    static Registration Setup(Provider provider, Fixture fixture, VendorProfile profile) =>
        new(provider, "request", "reader1", Fixture: fixture, Profile: profile);

    [Fact]
    public void MappingsAreScopedAndUnambiguous()
    {
        Assert.False(Setup(Provider.Dynamics, Fixture.Empty, new(Columns: new() { ["new_kind"] = "new_stage" })).Valid());
        Assert.False(Setup(Provider.Jira, Fixture.Empty, new(Columns: new() { ["customfield_3"] = "status" })).Valid());
        Assert.False((Setup(Provider.Jira, Fixture.Empty, new()) with { Destination = Destination.Callback, Writer = "writer1" }).Valid());
        Assert.False(Setup(Provider.Gateway, Fixture.Empty, new()).Valid());
        Assert.True(Setup(Provider.Dynamics, Fixture.Empty, new(Table: "orders", Columns: new() { ["new_kind"] = "kind" })).Valid());
    }

    [Theory]
    [InlineData(Provider.Dynamics)]
    [InlineData(Provider.Jira)]
    public void ReproducibleLifecycleAndCorrection(Provider provider)
    {
        var config = Setup(provider, Fixture.Lifecycle, new());
        var s = Source.Seed(config);
        var again = Source.Seed(config);
        Assert.Equal(again.History.Select(x => (x.Id, x.Modified)), s.History.Select(x => (x.Id, x.Modified)));
        Assert.Equal(9, s.History.Count);
        Assert.Equal(s.History[0].Ticket!.Reference, s.History[7].Ticket!.Reference);
        Assert.NotEqual(s.History[0].Id, s.History[7].Id);
        Assert.Equal("plus", s.History[1].Ticket!.Items![1].Tariff);
        Assert.Equal("demo-b", s.History[8].Ticket!.CustomerReference);
        var broken = s.History[6];
        var corrected = broken.Ticket! with { Items = [new("8900000000000000011", "basic")] };
        Assert.Equal(200, s.Execute("site", Guid.NewGuid(), new Change(broken.Id, broken.Revision, corrected)).Status);
        Assert.Equal(409, s.Execute("site", Guid.NewGuid(), new Change(broken.Id, broken.Revision)).Status);
        Assert.Equal(200, s.Execute("site", Guid.NewGuid(), new Change(broken.Id, 10)).Status);
        Assert.Null(s.History.Last().Ticket);
        Assert.Equal(0, s.Effects);
    }

    [Fact]
    public void LargeSnapshotAndIndependentReset()
    {
        var config = Setup(Provider.Dynamics, Fixture.Large, new());
        var source = Source.Seed(config);
        var query = new VendorSearch("new_orders", "new_orderid", null, null, 100, true);
        SourceReply Run(Source s, VendorSearch search, string? token = null) =>
            s.Execute("a", Guid.NewGuid(), new VendorRequest(Provider.Dynamics, query.Table, Search: search, Token: token),
                OperationKind.Discover);
        Assert.Equal(250, source.History.Count);
        Assert.Equal(200, Run(source, query).Status);
        var first = Assert.Single(source.VendorPositions);
        Assert.Equal(100, first.Value.Offset);
        var resume = query with { Select = null };
        Assert.Equal(410, Run(Source.Seed(config), resume, first.Key.ToString()).Status);
        Assert.Equal(200, Run(source, resume, first.Key.ToString()).Status);
        var next = Assert.Single(source.VendorPositions, x => x.Value.Offset == 200);
        Assert.Equal(200, Run(source, resume, next.Key.ToString()).Status);
        Assert.Single(source.VendorPositions, x => x.Value.Delta);
    }
}
