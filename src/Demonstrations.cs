namespace Simulator;

public record Selection(string? Dataset = null, string? Scenario = null)
{
    public bool Valid() => (Dataset == null && Scenario == null)
        || (Dataset != null && Scenario != null && Demonstrations.Catalog.Datasets.ContainsKey(Dataset)
            && Demonstrations.Catalog.Scenarios.ContainsKey(Scenario));
}

public record Recipe(string CustomerReference, string[] Iccids, string[] Tariffs, string Expected, Rule[] Rules);
public record DemoCatalog(Dictionary<string, int> Datasets, Dictionary<string, Recipe> Scenarios);
public record Snapshot(Dictionary<string, Card> Cards, Dictionary<string, string> Billing, List<Rule> Faults);
public record Observation(bool Ready, Selection Selection, Recipe? Recipe, Dictionary<string, string> Customers,
    Dictionary<string, string> Categories, Dictionary<string, Plan> Plans, Snapshot Initial, Snapshot Current,
    Dictionary<string, int> AppliedFaults);

public static class Demonstrations
{
    public static DemoCatalog Catalog { get; } = new(
        new() { ["test"] = 20, ["demo"] = 100, ["explore"] = 1000 },
        new()
        {
            ["single"] = new("demo-a", ["8900000000000000011"],
                ["basic"], "Activate once for one active SIM",
                []),
            ["bulk"] = new("demo-a", ["8900000000000000011", "8900000000000000029", "8900000000000000037"],
                ["basic", "basic", "basic"], "Activate each for three active SIMs",
                []),
            ["mixed"] = new("demo-a", ["8900000000000000011", "8900000000000000029", "8900000000000000037"],
                ["basic", "plus", "basic"], "Activate each for basic, plus and basic",
                []),
            ["unknown-customer"] = new("demo-missing", ["8900000000000000011"],
                ["basic"], "CRM customer returns CUSTOMER_NOT_FOUND for demo-missing",
                []),
            ["unknown-sim"] = new("demo-a", ["8900000000000000169"],
                ["basic"], "Inventory returns not_found",
                []),
            ["ownership"] = new("demo-a", ["8900000000000000052"],
                ["basic"], "CRM ownership returns other_customer",
                []),
            ["ineligible"] = new("demo-a", ["8900000000000000045"],
                ["basic"], "Eligibility check returns NOT_ELIGIBLE",
                []),
            ["invalid-tariff"] = new("demo-a", ["8900000000000000094"],
                ["plus"], "Tariff check returns TARIFF_REJECTED",
                []),
            ["partial"] = new("demo-a", ["8900000000000000011", "8900000000000000102"],
                ["basic", "basic"], "First active, second rejected with 422",
                [new(ActionId.Activate, "8900000000000000102", FaultMode.Reject)]),
            ["outage"] = new("demo-a", ["8900000000000000011"],
                ["basic"], "503 once, retry same key for active",
                [new(ActionId.Activate, "8900000000000000011", FaultMode.Unavailable)]),
            ["before"] = new("demo-a", ["8900000000000000110"],
                ["basic"], "504, keyed status not_executed, retry for active",
                [new(ActionId.Activate, "8900000000000000110", FaultMode.TimeoutBefore)]),
            ["lost"] = new("demo-a", ["8900000000000000128"],
                ["basic"], "504, keyed status active, one effect",
                [new(ActionId.Activate, "8900000000000000128", FaultMode.LostResponse)]),
            ["pending"] = new("demo-a", ["8900000000000000136"],
                ["basic"], "Activation pending, poll twice for pending then active",
                [new(ActionId.Activate, "8900000000000000136", FaultMode.Pending)]),
            ["uncertain"] = new("demo-a", ["8900000000000000128"],
                ["basic"], "504, keyed status unknown until cleared",
                [new(ActionId.Activate, "8900000000000000128", FaultMode.LostResponse),
                 new(ActionId.ActivationStatus, "8900000000000000128", FaultMode.Unknown, null)]),
            ["duplicate"] = new("demo-a", ["8900000000000000011"],
                ["basic"], "Repeat identical activation for same ID and one effect",
                []),
            ["billing-failure"] = new("demo-a", ["8900000000000000144"],
                ["basic"], "Activate, billing returns 503 until cleared",
                [new(ActionId.Synchronize, "8900000000000000144", FaultMode.Unavailable, null)]),
            ["billing-recovery"] = new("demo-a", ["8900000000000000144"],
                ["basic"], "Activate once, billing returns 503 twice then synchronized",
                [new(ActionId.Synchronize, "8900000000000000144", FaultMode.Unavailable, 2)]),
            ["manual"] = new("demo-a", ["8900000000000000151"],
                ["basic"], "Eligible single input for external manual review",
                []),
            ["automatic"] = new("demo-a", ["8900000000000000011"],
                ["basic"], "Eligible single input for external automatic processing",
                []),
            ["conditional"] = new("demo-a", ["8900000000000000011", "8900000000000000029"],
                ["basic", "plus"], "Eligible mixed input for external conditional review",
                []),
        });

    public static World Create(Selection selection)
    {
        var world = World.Seed();
        if (selection.Dataset == null) return world;
        world.Selection = selection;
        world.Customers["demo-a"] = "Synthetic Harbor Logistics";
        world.Customers["demo-b"] = "Synthetic Alpine Utilities";
        foreach (var id in world.Cards.Keys) world.Categories[id] = "handset";
        world.Billing["8900000000000000078"] = "demo-a";
        for (int i = 0; world.Cards.Count < Catalog.Datasets[selection.Dataset]; i++)
        {
            string id = GeneratedId(i);
            string owner = i % 2 == 0 ? "demo-a" : "demo-b";
            bool active = i % 5 == 0;
            world.Categories[id] = i % 3 == 0 ? "fleet tracker" : "field tablet";
            world.Cards[id] = new(owner, Eligible: active || i % 7 != 0,
                Status: active ? "active" : "inactive", Tariff: active ? "basic" : null, BasicOnly: i % 4 == 1);
            if (active && i % 3 != 0) world.Billing[id] = owner;
        }
        world.Faults.AddRange(Catalog.Scenarios[selection.Scenario!].Rules);
        return world;
    }

    // Separate synthetic range with a Luhn check digit.
    static string GeneratedId(int index)
    {
        string prefix = FormattableString.Invariant($"890002{index:D12}");
        int sum = 0;
        for (int i = 0; i < prefix.Length; i++)
        {
            int value = (prefix[i] - '0') * (i % 2 + 1);
            sum += value > 9 ? value - 9 : value;
        }
        return prefix + (char)('0' + (10 - sum % 10) % 10);
    }

    public static Observation Observe(World world)
    {
        var selection = world.Selection;
        var recipe = selection.Scenario == null ? null : Catalog.Scenarios[selection.Scenario];
        return new(true, selection, recipe, world.Customers, world.Categories, world.Plans,
            Capture(Create(selection)), Capture(world), world.AppliedFaults);
    }

    static Snapshot Capture(World world) => new(world.Cards, world.Billing, world.Faults);
}
