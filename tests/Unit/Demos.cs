using Simulator;
using System.Text.Json;
using Xunit;

namespace Unit;

public class Demos
{
    [Fact]
    public void ReproducibleCatalog()
    {
        Assert.False(new Selection("demo").Valid());
        Assert.False(new Selection("large", "single").Valid());
        foreach (var (dataset, size) in Demonstrations.Catalog.Datasets)
        {
            foreach (var (name, recipe) in Demonstrations.Catalog.Scenarios)
            {
                var selection = new Selection(dataset, name);
                Assert.True(selection.Valid());
                var world = Demonstrations.Create(selection);
                Assert.Equal(size, world.Cards.Count);
                Assert.Equal(size, world.Categories.Count);
                Assert.All(world.Cards.Keys, id => Assert.True(Fields.Iccid(id)));
                Assert.All(world.Billing, entry =>
                {
                    Assert.Equal("active", world.Cards[entry.Key].Status);
                    Assert.Equal(entry.Value, world.Cards[entry.Key].CustomerReference);
                });
                Assert.All(recipe.Rules, rule => Assert.True(rule.Valid()));
                Assert.Equal(recipe.Iccids.Length, recipe.Tariffs.Length);
                Assert.All(recipe.Iccids, id => Assert.Equal(name != "unknown-sim", world.Cards.ContainsKey(id)));
                Assert.Equal(JsonSerializer.Serialize(world), JsonSerializer.Serialize(Demonstrations.Create(selection)));
            }
        }
    }

    [Fact]
    public void UncertaintyMasksOneEffectUntilRestored()
    {
        var world = Demonstrations.Create(new("demo", "uncertain"));
        var activation = new Input(null, world.Faults.First().Target, "basic", "one");
        Assert.Equal("inactive", world.Call(ActionId.State, activation).Body.Status);
        Assert.Equal(504, world.Call(ActionId.Activate, activation).Status);
        Assert.Single(world.Faults);
        foreach (var rule in world.Faults.ToArray())
        {
            Assert.Equal("unknown", world.Call(rule.Action, activation).Body.Status);
            Assert.Equal("unknown", world.Call(rule.Action, activation).Body.Status);
            world.Call(ActionId.Fault, new(Rule: rule with { Remaining = 0 }));
            Assert.Equal("active", world.Call(rule.Action, activation).Body.Status);
        }
        Assert.Equal("active", world.Call(ActionId.Activate, activation).Body.Status);
        Assert.Equal(1, world.Counter(ActionId.Activate, activation.Iccid!).Effects);
    }

    [Fact]
    public void IndependentRecovery()
    {
        var world = Demonstrations.Create(new("test", "billing-recovery"));
        string id = Assert.Single(world.Faults).Target;
        var activation = new Input(null, id, "basic", "one");
        var billing = activation with { CustomerReference = "demo-a" };
        Assert.Equal("active", world.Call(ActionId.Activate, activation).Body.Status);
        Assert.Equal(503, world.Call(ActionId.Synchronize, billing).Status);
        Assert.Equal(503, world.Call(ActionId.Synchronize, billing).Status);
        Assert.Equal("synchronized", world.Call(ActionId.Synchronize, billing).Body.Status);
        Assert.Equal("synchronized", world.Call(ActionId.Synchronize, billing).Body.Status);
        Assert.Equal(1, world.Counter(ActionId.Activate, id).Attempts);
        Assert.Equal(1, world.Counter(ActionId.Synchronize, id).Effects);
        Assert.Equal(2, world.AppliedFaults["Synchronize/Unavailable/" + id]);
    }
}
