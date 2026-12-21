using Simulator;
using Xunit;

namespace Unit;

public class Sources
{
    const string Id = "ACT-100";
    static Source Seed(Fixture fixture) => Source.Seed(new(Provider.Dynamics, "case", "reader1",
        Destination: Destination.Direct, Writer: "writer1", Fixture: fixture, Mapping: new() { ["PARTIALLY_SUCCEEDED"] = "review" }));
    static SourceReply Call(Source source, object request, OperationKind? op = null) =>
        source.Execute("north", Guid.NewGuid(), request, op);

    [Fact]
    public void Capture()
    {
        var s = Seed(Fixture.Classification);
        var envelopes = s.History.Select(x => Call(s, new Lookup(x.Id), OperationKind.Gateway).Body.Gateway!).ToList();
        Assert.Equal(["standard", "exceptional", "bulk", "bulk", "unmapped"], envelopes.Select(x => x.Record.Ticket!.Classification));
        Assert.Equal([1, 1, 2, 3, 1], envelopes.Select(x => x.Request.Iccids.Length));
        Assert.Equal("plus", envelopes[3].Request.TariffOverrides[1].Tariff);
        var first = envelopes[0];
        var again = Call(s, new Lookup(Id), OperationKind.Gateway).Body.Gateway!;
        Assert.NotEqual(first.DeliveryId, again.DeliveryId);
        Assert.Equal(first.Record, again.Record);
        var ticket = first.Record.Ticket!;
        Call(s, new Change(Id, 1, ticket with { CustomerReference = "changed" }));
        Call(s, new Receipt(first.DeliveryId, 202, true, "wf"));
        Assert.Equal(1, s.Attempts.Last().Revision);
        Assert.Equal("demo-a", first.Request.CustomerReference);
        Assert.Equal(409, Call(s, new Change(Id, 1)).Status);
        Call(s, new Change(Id, 6));
        Assert.Null(Assert.Single(Call(s, new Search(6), OperationKind.Discover).Body.Page!.Records!).Ticket);
        Call(s, new Change(Id, 7, ticket));
        Assert.Equal(8, Call(s, new Lookup(Id), OperationKind.Get).Body.Record!.Revision);
    }

    [Fact]
    public void ReverseChildren()
    {
        var s = Seed(Fixture.Bulk);
        var original = s.History.Single().Ticket!.Items!.ToArray();
        Call(s, new Sequence(OperationKind.Discover, [new(Disruption.Reverse)]));
        var q = new Search(Size: 2, Parent: Id, Revision: 1);
        var first = Call(s, q, OperationKind.Discover).Body.Page!;
        var last = Call(s, q with { Continuation = first.Continuation }, OperationKind.Discover).Body.Page!;
        Assert.Equal(original.Reverse(), first.Children!.Concat(last.Children!));
        Assert.Equal(original, Call(s, new Lookup(Id), OperationKind.Get).Body.Record!.Ticket!.Items);
        Assert.Equal(original.Select(x => x.Iccid), Call(s, new Lookup(Id), OperationKind.Gateway).Body.Gateway!.Request.Iccids);
    }

    [Fact]
    public void Children()
    {
        var s = Seed(Fixture.Invalid);
        const string parent = "ACT-101";
        SourceReply Generate() => Call(s, new Lookup(parent), OperationKind.Gateway);
        Assert.Equal(422, Generate().Status);
        var query = new Search(Size: 1, Parent: parent, Revision: 2);
        var page = Call(s, query, OperationKind.Discover).Body.Page!;
        Assert.Single(page.Children!);
        var ticket = Seed(Fixture.Bulk).History.Single().Ticket!;
        Call(s, new Change(parent, 2, ticket));
        Assert.Equal(409, Call(s, query with { Continuation = page.Continuation }, OperationKind.Discover).Status);
        Assert.Equal(3, Generate().Body.Gateway!.Request.Iccids.Length);
        Call(s, new Change(parent, 6, ticket with { Items = [ticket.Items![0], ticket.Items[1], new("89-00000000000000011")] }));
        Assert.Equal(422, Generate().Status);
        Call(s, new Change(parent, 7, ticket with { Marker = "draft" }));
        Assert.Equal(409, Generate().Status);
    }

    [Fact]
    public void Recovery()
    {
        var s = Seed(Fixture.Recovery);
        var q = new Search(Size: 2, Marker: "submitted");
        SourceReply Page(Search query) => Call(s, query, OperationKind.Discover);
        var first = Page(q).Body.Page!;
        var next = q with { Continuation = first.Continuation };
        Assert.Equal(503, Page(next).Status);
        Call(s, new Change("ACT-103", 4, new(Marker: "submitted")));
        var second = Page(next).Body.Page!;
        Assert.Equal(4, second.Records![1].Revision);
        var end = Page(q with { Continuation = second.Continuation }).Body.Page!;
        Assert.Equal(5, end.Checkpoint);
        Assert.Equal(6, Assert.Single(Page(new(5)).Body.Page!.Records!).Revision);
        Call(s, new Sequence(OperationKind.Discover, [new(Disruption.Expire), new(Disruption.Empty), new(Disruption.Duplicate)]));
        Assert.Equal(410, Page(next).Status);
        var empty = Page(q).Body.Page!;
        Assert.False(empty.Complete);
        Assert.Empty(empty.Records!);
        var duplicate = Page(q with { Continuation = empty.Continuation }).Body.Page!;
        Assert.Equal(duplicate.Records![0], duplicate.Records[2]);
    }

    [Fact]
    public void Delivery()
    {
        var s = Seed(Fixture.Conflict);
        var start = new Update(Id, "workflow", "u1", 2, 1, "RUNNING");
        SourceReply Write(Update u) => Call(s, u, OperationKind.Direct);
        Assert.Equal(409, Write(start).Status);
        Assert.Equal("customer-edit", s.History.Last().Ticket!.Status);
        Assert.Equal(0, s.Effects);
        Assert.Equal(200, Write(start with { ExpectedRevision = 2 }).Status);
        Assert.Equal(409, Write(start with { UpdateId = "old", Sequence = 1, ExpectedRevision = 3 }).Status);
        Assert.Equal(409, Write(start with { Status = "RECONCILING" }).Status);
        Assert.Equal("duplicate", Write(start).Body.Code);
        var final = new Update(Id, "workflow", "u2", 3, 3, "COMPLETED");
        Assert.Equal(422, Write(final).Status);
        Assert.Equal("applied", Write(final with
        {
            Outcome = "PARTIALLY_SUCCEEDED",
            ItemOutcomes = new() { ["8900000000000000011"] = "FAILED" }
        }).Body.Code);
        Assert.Equal("review", s.History.Last().Ticket!.Status);
        Assert.Equal(2, s.Effects);
        Assert.Equal(7, s.Attempts.Count);
    }
}
