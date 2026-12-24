namespace Simulator;

public enum StockSystem { Inventory, Crm, Operator, Connectivity, Billing, Gateway, Export }
public enum StockAction { Add, Assign, Reassign, Activate, Suspend, Reactivate, Deactivate, Tariff, Provider, Geography, Retire, Withdraw, Delete, Replay }
public enum StockFailure
{
    None, Outage, Throttle, Timeout, Lost, Malformed, MissingFinal, DuplicatePage, Boundary,
    InvalidRecord, Stale, InvalidToken, DuplicateChange, Reverse, Conflict, MissingManifest, Partial, Corrupt, Count, Reuse, Delay
}

public record StockSetup(StockSystem System, string Reader, int Size = 5, int PageSize = 100,
    int Offset = 0, bool Incremental = true, bool Subset = false, DateTime? Start = null,
    int Minutes = 60, int AgeDays = 30, int Coverage = 100, string[]? Attributes = null,
    int Customers = 2, int Providers = 2, int Operators = 2, int Tariffs = 2, int Regions = 2,
    int Assigned = 60, string[]? Services = null, int Variant = 0, int EquipmentKinds = 2)
{
    public static readonly string[] All = "imsi msisdn simType operatorRef serviceProviderRef supplierRef procurementBatchRef customerRef organizationRef departmentRef tariffRef productRef service availability assignment connectivity geography lifecycle metadata".Split();
    public static readonly string[] States = ["ENABLED", "ENABLED", "SUSPENDED", "DISABLED", "UNKNOWN"];
    public bool Valid() => Reader is "collector1" or "collector2" && Size is >= 0 and <= 50000
        && PageSize is >= 1 and <= 1000 && Offset is >= 0 and <= 100000000
        && (Start == null || Start is { Kind: DateTimeKind.Utc, Year: >= 2000 and <= 2100 })
        && Minutes is >= 1 and <= 1440 && AgeDays is >= 0 and <= 3650
        && Coverage is >= 0 and <= 100 && Assigned is >= 0 and <= 100 && Variant is >= 0 and <= 1000
        && new[] { Customers, Providers, Operators, Tariffs, Regions, EquipmentKinds }.All(x => x is >= 1 and <= 100)
        && (Attributes == null || Attributes.All(All.Contains))
        && (Services == null || Services.Length is > 0 and <= 100 && Services.All(States.Contains));
}

public record StockEdit(int Index, StockAction Action, int ExpectedCut, int? ReplayVersion = null);
public record StockFault(StockFailure[] Steps);
public record StockQuery(string? Cursor = null, string? NextPage = null);
public record StockEvent(string Kind, string EventId, DateTime EventAt);
public record StockDelta(string ChangeId, string Operation, DateTime EventAt,
    Dictionary<string, object>? Record = null, string? RecordId = null, string? Iccid = null, int? Version = null);

public sealed partial class Stock(StockSetup setup)
{
    public StockSetup Setup { get; } = setup;
    public Guid Generation { get; init; } = Guid.NewGuid();
    public Guid? SharedRevision { get; init; }
    internal string ScopeRevision => (SharedRevision ?? Generation).ToString("N");
    public List<StockEdit> History { get; init; } = [];
    public StockFailure[] Faults { get; set; } = [];
    public int Epoch { get; set; }
    public int Floor { get; set; }

    public Dictionary<int, DateTime> LiveEdits { get; init; } = [];

    DateTime Time(int cut) => LiveEdits.TryGetValue(cut, out var at) ? at :
        (Setup.Start ?? new DateTime(2026, 1, 1, 0, 0, 0, DateTimeKind.Utc))
        .AddMinutes(cut * Setup.Minutes);

    public bool Apply(StockEdit edit)
    {
        if (edit.ExpectedCut != History.Count || History.Count >= 10000 || edit.Index is < 0 or >= 50000) return false;
        // Full replacements include lifecycle evidence. Bound expansion on a long change page.
        if (History.Count(x => x.Index == edit.Index) >= 64) return false;
        if (edit.Action == StockAction.Replay)
        {
            if (!Stream || edit.ReplayVersion is not int version || version <= 0 || version > History.Count
                || History[version - 1].Index != edit.Index || History[version - 1].Action == StockAction.Replay) return false;
            return Append(edit);
        }
        if (edit.ReplayVersion != null) return false;
        var last = History.LastOrDefault(x => x.Index == edit.Index && x.Action != StockAction.Replay);
        bool exists = last == null ? edit.Index < Setup.Size : last.Action is not (StockAction.Withdraw or StockAction.Delete);
        if (exists == (edit.Action == StockAction.Add)) return false;
        return Append(edit);
    }

    bool Append(StockEdit edit)
    {
        if (Observations.Count > 0)
        {
            var now = SourceUtc();
            if (now <= Boundary(History.Count, Observations.Count)) return false;
            LiveEdits.Add(History.Count + 1, now);
        }
        History.Add(edit);
        return true;
    }

    string Card(int index) => (Setup.Offset + index + 1).ToString("D19");
    SortedSet<int> Indices(int cut)
    {
        var indices = new SortedSet<int>(Enumerable.Range(0, Setup.Size));
        foreach (var e in History.Take(cut))
        {
            if (e.Action == StockAction.Replay) continue;
            if (Removed(e)) indices.Remove(e.Index);
            else indices.Add(e.Index);
        }
        return indices;
    }

    public StockResult Browse(StockBrowse query)
    {
        var cut = History.Count;
        var edits = History.Where(e => e.Action != StockAction.Replay).ToLookup(e => e.Index);
        var indices = Indices(cut).Where(i => Card(i).Contains(query.Search, StringComparison.Ordinal)
            || Key(i).Contains(query.Search, StringComparison.Ordinal)).ToArray();
        var rows = indices.Skip(query.Offset).Take(100).Select(i => Row(i, cut, edits)).ToArray();
        return new(200, new { Setup.System, ScopeRevision, Faults, cut, total = indices.Length, rows });
    }

    static string Key(int index) => $"row-{index}";
    static bool Removed(StockEdit edit) => edit.Action is StockAction.Withdraw or StockAction.Delete;

    // Replay only the requested rows. An edit's ordinal is also its immutable source revision.
    Dictionary<string, object> Row(int i, int cut, ILookup<int, StockEdit> edits)
    {
        int n = i + Setup.Variant;
        var states = Setup.Services ?? StockSetup.States;
        string service = states[n % states.Length];
        bool assigned = i * 41 % 100 < Setup.Assigned;
        string customer = $"customer-{n % Setup.Customers}", tariff = $"plan-{n % Setup.Tariffs}";
        string provider = $"provider-{n % Setup.Providers}", region = $"region-{n % Setup.Regions}";
        var received = Time(0).AddDays(-Setup.AgeDays - i % 30);
        List<StockEvent> events = [new("RECEIPT", $"receipt-{i}", received)];
        int revision = 0;
        foreach (var e in edits[i])
        {
            if (e.ExpectedCut >= cut) break;
            revision = e.ExpectedCut + 1;
            var kind = e.Action switch
            {
                StockAction.Add => "RECEIPT",
                StockAction.Assign => "ASSIGNMENT",
                StockAction.Reassign => "REASSIGNMENT",
                StockAction.Activate => "ACTIVATION",
                StockAction.Reactivate => "REACTIVATION",
                StockAction.Suspend => "SUSPENSION",
                StockAction.Deactivate => "DEACTIVATION",
                StockAction.Retire => "RETIREMENT",
                _ => null
            };
            switch (e.Action)
            {
                case StockAction.Add:
                    events.Clear();
                    service = "DISABLED";
                    assigned = false;
                    break;
                case StockAction.Assign:
                case StockAction.Reassign:
                    assigned = true;
                    customer = $"transfer-{revision}";
                    break;
                case StockAction.Activate:
                case StockAction.Reactivate: service = "ENABLED"; break;
                case StockAction.Suspend: service = "SUSPENDED"; break;
                case StockAction.Deactivate:
                case StockAction.Retire: service = "DISABLED"; break;
                case StockAction.Tariff: tariff = $"renewal-{revision}"; break;
                case StockAction.Provider: provider = $"carrier-{revision}"; break;
                case StockAction.Geography: region = $"zone-{revision}"; break;
            }
            if (kind != null) events.Add(new(kind, $"event-{revision}", Time(revision).AddSeconds(-30)));
        }
        var modified = Time(revision);
        Dictionary<string, object> row = new()
        {
            ["recordId"] = Key(i),
            ["iccid"] = Card(i),
            ["version"] = revision,
            ["modifiedAt"] = modified
        };
        if (i * 37 % 100 >= Setup.Coverage) return row;
        void Put(string name, object value)
        {
            if (Setup.Attributes == null || Setup.Attributes.Contains(name)) row.Add(name, value);
        }
        Put("imsi", (Setup.Offset + i + 1).ToString("D15"));
        Put("msisdn", (Setup.Offset + i + 1).ToString("D12"));
        Put("simType", i % 2 == 0 ? "PHYSICAL" : "ESIM");
        Put("operatorRef", $"network-{n % Setup.Operators}");
        Put("serviceProviderRef", provider);
        Put("supplierRef", $"supply-{n % 3}");
        Put("procurementBatchRef", $"batch-{i / 100}");
        if (assigned)
        {
            Put("customerRef", customer);
            Put("organizationRef", "org-" + customer);
            Put("departmentRef", $"unit-{i % 3}");
        }
        Put("tariffRef", tariff);
        Put("productRef", "product-" + tariff);
        Put("service", service);
        Put("assignment", assigned ? "ASSIGNED" : "UNASSIGNED");
        Put("availability", assigned || events.Last().Kind == "RETIREMENT" ? "UNAVAILABLE" : "AVAILABLE");
        Put("connectivity", service == "UNKNOWN" ? "UNKNOWN" : service == "ENABLED" && i % 2 == 0 ? "ONLINE" : "OFFLINE");
        Put("geography", new[] { new { kind = "ASSIGNED_SERVICE", country = "ZZ", region, city = "city-" + region, observedAt = modified } });
        Put("lifecycle", events);
        Put("metadata", new[] { new { name = "equipment", value = $"model-{n % Setup.EquipmentKinds}" } });
        return row;
    }
}
