using Simulator;
using Xunit;

namespace Unit;

public class Behavior
{
    const string Sim = "8900000000000000011";
    readonly World world = World.Seed();
    readonly Input activation = new(null, Sim, "plus", "key");

    [Theory]
    [InlineData("8900000000000000011", "owned")]
    [InlineData("8900000000000000052", "other_customer")]
    [InlineData("8900000000000000060", "unverified")]
    [InlineData("8900000000000000169", "not_found")]
    public void DistinguishesOwnership(string iccid, string expected) =>
        Assert.Equal(expected, world.Call(ActionId.Ownership, new("demo-a", iccid)).Body.Status);

    [Fact]
    public void PerSimCompatibility()
    {
        Assert.True(world.Call(ActionId.Tariff, new("demo-a", Sim, "plus")).Body.Accepted);
        Assert.False(world.Call(ActionId.Tariff, new("demo-a", "8900000000000000094", "plus")).Body.Accepted);
        Assert.False(world.Call(ActionId.Tariff, new("demo-a", Sim, "legacy")).Body.Accepted);
        Assert.False(world.Call(ActionId.Eligibility, new("demo-a", "8900000000000000045")).Body.Accepted);
    }

    [Fact]
    public void PendingAdvancesThroughState()
    {
        world.Call(ActionId.Fault, new(Rule: new(ActionId.Activate, Sim, FaultMode.Pending)));
        Assert.Equal("pending", world.Call(ActionId.Activate, activation).Body.Status);
        Assert.Equal("active", world.Call(ActionId.State, new(Iccid: Sim)).Body.Status);
        Assert.Equal("active", world.Call(ActionId.ActivationStatus, activation).Body.Status);
        Assert.Equal(1, world.Counter(ActionId.Activate, Sim).Effects);
    }

    [Theory]
    [InlineData(FaultMode.TimeoutBefore, "not_executed")]
    [InlineData(FaultMode.LostResponse, "active")]
    public void TimeoutsAreKeyed(FaultMode mode, string expected)
    {
        world.Call(ActionId.Fault, new(Rule: new(ActionId.Activate, Sim, mode)));
        Assert.Equal(504, world.Call(ActionId.Activate, activation).Status);
        Assert.Equal(expected, world.Call(ActionId.ActivationStatus, activation).Body.Status);
        Assert.Equal("unknown", world.Call(ActionId.ActivationStatus, activation with { Key = "other" }).Body.Status);
        Assert.Equal("active", world.Call(ActionId.Activate, activation).Body.Status);
        Assert.Equal(409, world.Call(ActionId.Activate, activation with { Tariff = null }).Status);
        Assert.Equal(1, world.Counter(ActionId.Activate, Sim).Effects);
    }

    [Theory]
    [InlineData("Démonstration client", true)]
    [InlineData("Plan +", true)]
    [InlineData(" trailing", false)]
    [InlineData("line\nbreak", false)]
    public void PrintableBusinessText(string text, bool valid)
    {
        Assert.Equal(valid, Fields.BusinessText(text));
        var result = world.Call(ActionId.Tariff, new("demo-a", Sim, text));
        Assert.Equal(valid ? 200 : 400, result.Status);
        if (valid) Assert.False(result.Body.Accepted);
    }

    [Fact]
    public void LostBillingReplayCanFailWithoutChangingHistory()
    {
        world.Call(ActionId.Activate, activation);
        var billing = activation with { CustomerReference = "demo-a" };
        world.Call(ActionId.Fault, new(Rule: new(ActionId.Synchronize, Sim, FaultMode.LostResponse)));
        Assert.Equal(504, world.Call(ActionId.Synchronize, billing).Status);
        world.Call(ActionId.Fault, new(Rule: new(ActionId.Synchronize, Sim, FaultMode.Unavailable)));
        Assert.Equal(503, world.Call(ActionId.Synchronize, billing).Status);
        Assert.Equal("synchronized", world.Call(ActionId.BillingStatus, billing).Body.Status);
        Assert.Equal(200, world.Call(ActionId.Synchronize, billing).Status);
        Assert.Equal(1, world.Counter(ActionId.Synchronize, Sim).Effects);
    }

    [Fact]
    public void PersistentReadFailureIsScopedAndRemovable()
    {
        Rule rule = new(ActionId.Customer, "demo-a", FaultMode.RateLimit, null);
        world.Call(ActionId.Fault, new(Rule: rule));
        for (int i = 0; i < 3; i++)
            Assert.Equal(429, world.Call(ActionId.Customer, new("demo-a")).Status);
        Assert.True(world.Call(ActionId.Customer, new("demo-b")).Body.Accepted);
        world.Call(ActionId.Fault, new(Rule: rule with { Remaining = 0 }));
        Assert.True(world.Call(ActionId.Customer, new("demo-a")).Body.Accepted);
    }
}
