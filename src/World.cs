using System.Globalization;
using System.Text;

namespace Simulator;

public enum ActionId
{
    Customer, Ownership, Inventory, Eligibility, Tariff, State, Activate, ActivationStatus,
    Synchronize, BillingStatus, Verify, Reset, Fault, SetEligibility, Evidence, Catalog
}

public enum FaultMode { Delay, Unavailable, Reject, RateLimit, TimeoutBefore, LostResponse, Pending, Unknown }

public record Rule(ActionId Action, string Target, FaultMode Mode, int? Remaining = 1, int DelayMs = 0)
{
    public bool Valid() => Enum.IsDefined(Action) && Enum.IsDefined(Mode) && !Action.IsAdmin()
        && (Action == ActionId.Customer ? Fields.BusinessText(Target) : Fields.Iccid(Target))
        && Remaining is null or >= 0 and <= 10000 && DelayMs is >= 0 and <= 30000
        && Mode switch
        {
            FaultMode.Delay => DelayMs > 0,
            FaultMode.Reject or FaultMode.TimeoutBefore or FaultMode.LostResponse => Action.IsWrite(),
            FaultMode.Pending => Action == ActionId.Activate,
            FaultMode.Unknown => Action is ActionId.ActivationStatus or ActionId.State or ActionId.BillingStatus,
            _ => true
        };
}

public record Input(string? CustomerReference = null, string? Iccid = null, string? Tariff = null,
    string? Key = null, Rule? Rule = null, bool? Eligible = null, Selection? Selection = null);

public static class Fields
{
    public static bool IsWrite(this ActionId action) => action is ActionId.Activate or ActionId.Synchronize;
    public static bool IsAdmin(this ActionId action) => action is ActionId.Reset or ActionId.Fault
        or ActionId.SetEligibility or ActionId.Evidence or ActionId.Catalog;
    public static bool Valid(string? value) => value is { Length: > 0 and <= 128 }
        && value.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_' or '.' or ':');

    public static bool Iccid(string? value) => value is { Length: >= 18 and <= 22 } && value.All(char.IsAsciiDigit);

    public static bool BusinessText(string? value)
    {
        if (string.IsNullOrEmpty(value) || value[0] == ' ' || value[^1] == ' ') return false;
        int length = 0;
        foreach (var rune in value.EnumerateRunes())
        {
            if (++length > 128) return false;
            if (rune.Value != ' ' && Rune.GetUnicodeCategory(rune) is
                UnicodeCategory.Control or UnicodeCategory.Format or UnicodeCategory.OtherNotAssigned
                or UnicodeCategory.PrivateUse or UnicodeCategory.SpaceSeparator or UnicodeCategory.LineSeparator
                or UnicodeCategory.ParagraphSeparator) return false;
        }
        return true;
    }

    public static bool Valid(ActionId action, Input input)
    {
        if (action == ActionId.Reset) return input.Selection?.Valid() ?? true;
        if (action is ActionId.Catalog or ActionId.Evidence) return true;
        if (action == ActionId.Fault) return input.Rule?.Valid() == true;
        if (action is ActionId.Customer or ActionId.Ownership or ActionId.Eligibility or ActionId.Tariff
            or ActionId.Synchronize or ActionId.Verify && !BusinessText(input.CustomerReference)) return false;
        if (action == ActionId.Customer) return true;
        if (!Iccid(input.Iccid)) return false;
        if ((action.IsWrite() || action is ActionId.ActivationStatus or ActionId.BillingStatus)
            && !Valid(input.Key)) return false;
        if (action == ActionId.SetEligibility && input.Eligible is null) return false;
        return (action != ActionId.Tariff && input.Tariff is null) || BusinessText(input.Tariff);
    }
}

public record Answer(string? Status = null, bool? Accepted = null, string? Code = null,
    string? OperationId = null, Card? Inventory = null, Dictionary<string, Counts>? Counters = null,
    Dictionary<string, Operation>? Operations = null, DemoCatalog? Catalog = null, Observation? Scenario = null);

public record Reply(int Status, Answer Body, int DelayMs = 0)
{
    public static Reply Error(int status, string code) => new(status, new(Code: code));
    public static Reply Result(string status) => new(200, new(status));
    public static Reply Check(bool accepted, string reason) => new(200, new(Accepted: accepted, Code: accepted ? null : reason));
}

public sealed class Counts
{
    public int Attempts { get; set; }
    public int Effects { get; set; }
}

public sealed class World
{
    public Selection Selection { get; set; } = new();
    public Dictionary<string, string> Categories { get; init; } = [];
    public Dictionary<string, int> AppliedFaults { get; init; } = [];
    public required Dictionary<string, string> Customers { get; init; }
    public required Dictionary<string, Card> Cards { get; init; }
    public required Dictionary<string, Plan> Plans { get; init; }
    public Dictionary<string, Operation> Operations { get; init; } = [];
    public Dictionary<string, Counts> Counters { get; init; } = [];
    public List<Rule> Faults { get; init; } = [];
    public Dictionary<string, string> Billing { get; init; } = [];

    public static World Seed() => new()
    {
        Customers = new() { ["demo-a"] = "customer-1", ["demo-b"] = "customer-2" },
        Plans = new()
        {
            ["basic"] = new(true, ["demo-a", "demo-b"]),
            ["plus"] = new(true, ["demo-a"]),
            ["legacy"] = new(false, ["demo-a"])
        },
        Cards = new()
        {
            ["8900000000000000011"] = new("demo-a"),
            ["8900000000000000029"] = new("demo-a"),
            ["8900000000000000037"] = new("demo-a"),
            ["8900000000000000045"] = new("demo-a", Eligible: false),
            ["8900000000000000052"] = new("demo-b"),
            ["8900000000000000060"] = new(null),
            ["8900000000000000078"] = new("demo-a", Status: "active", Tariff: "basic"),
            ["8900000000000000086"] = new("demo-b", Status: "active", Tariff: "basic"),
            ["8900000000000000094"] = new("demo-a", BasicOnly: true),
            ["8900000000000000102"] = new("demo-a"),
            ["8900000000000000110"] = new("demo-a"),
            ["8900000000000000128"] = new("demo-a"),
            ["8900000000000000136"] = new("demo-a"),
            ["8900000000000000144"] = new("demo-a"),
            ["8900000000000000151"] = new("demo-a"),
        }
    };

    public Reply Call(ActionId action, Input input)
    {
        if (!Fields.Valid(action, input)) return Reply.Error(400, "INVALID_INPUT");
        switch (action)
        {
            case ActionId.Reset: return Reply.Result("initialized");
            case ActionId.Evidence:
                return new(200, new(Counters: Counters, Operations: Operations, Scenario: Demonstrations.Observe(this)));
            case ActionId.SetEligibility:
                if (!Cards.TryGetValue(input.Iccid!, out var card)) return Reply.Error(404, "SIM_NOT_FOUND");
                Cards[input.Iccid!] = card with { Eligible = input.Eligible!.Value };
                return Reply.Result("updated");
            case ActionId.Fault:
                var rule = input.Rule!;
                Faults.RemoveAll(r => r.Action == rule.Action && r.Target == rule.Target);
                if (rule.Remaining != 0) Faults.Add(rule);
                return Reply.Result("configured");
        }

        string target = input.Iccid ?? input.CustomerReference!;
        var counter = Counter(action, target);
        counter.Attempts++;
        var fault = Consume(action, target, input);
        var failure = fault?.Mode switch
        {
            FaultMode.Unavailable => Reply.Error(503, "UNAVAILABLE"),
            FaultMode.RateLimit => Reply.Error(429, "RATE_LIMITED"),
            FaultMode.TimeoutBefore => Reply.Error(504, "OUTCOME_UNKNOWN"),
            FaultMode.Reject => Reply.Error(422, "OPERATION_REJECTED"),
            FaultMode.Unknown => Reply.Result("unknown"),
            _ => null
        };
        var answer = action.IsWrite()
            ? Ledger.Write(this, action, input, failure, fault?.Mode)
            : failure ?? Read(action, input);
        return answer with { DelayMs = fault?.DelayMs ?? 0 };
    }

    public Counts Counter(ActionId action, string target)
    {
        var key = $"{action}/{target}";
        if (!Counters.TryGetValue(key, out var value)) Counters[key] = value = new();
        return value;
    }

    Rule? Consume(ActionId action, string target, Input input)
    {
        var index = Faults.FindIndex(r => r.Action == action && r.Target == target);
        if (index < 0) return null;
        var fault = Faults[index];
        if (action.IsWrite() && Operations.TryGetValue($"{action}/{input.Key}", out var op))
        {
            if (!op.Matches(input)) return null;
            if ((op.Status != "not_executed" || op.Rejected)
                && fault.Mode is FaultMode.Reject or FaultMode.Pending) return null;
        }
        var key = $"{action}/{fault.Mode}/{target}";
        AppliedFaults[key] = AppliedFaults.GetValueOrDefault(key) + 1;
        if (fault.Remaining == 1) Faults.RemoveAt(index);
        else if (fault.Remaining.HasValue) Faults[index] = fault with { Remaining = fault.Remaining - 1 };
        return fault;
    }

    Reply Read(ActionId action, Input input) => action switch
    {
        ActionId.Customer => Reply.Check(Customers.ContainsKey(input.CustomerReference!), "CUSTOMER_NOT_FOUND"),
        ActionId.Ownership => Crm.Ownership(this, input),
        ActionId.Inventory => Inventory.Lookup(this, input.Iccid!),
        ActionId.Tariff => Eligibility.Tariff(this, input),
        ActionId.Eligibility => Eligibility.Check(this, input),
        ActionId.State => Operator.State(this, input.Iccid!),
        ActionId.ActivationStatus => Ledger.Status(this, ActionId.Activate, input),
        ActionId.BillingStatus => Ledger.Status(this, ActionId.Synchronize, input),
        ActionId.Verify => BillingSystem.Verify(this, input),
        _ => throw new ArgumentOutOfRangeException(nameof(action))
    };
}
