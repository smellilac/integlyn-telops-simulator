using static Simulator.SourceReply;

namespace Simulator;

public sealed partial class Source
{
    public static Source Seed(Registration config)
    {
        var source = new Source { Config = config };
        if (config.Fixture == Fixture.Empty) return source;
        Line[] lines = [new("8900000000000000011", "basic"), new("8900000000000000029", "plus"),
            new("8900000000000000037", "basic")];
        void Add(int number, string classification, int size, int? expected = null)
        {
            string id = $"ACT-{number}";
            source.Save(id, new(id, "Activate SIM", "demo-reporter", "demo-a", classification,
                config.Marker, "open", lines[..size], expected ?? size));
        }
        bool bulk = config.Fixture is Fixture.Bulk or Fixture.Successful or Fixture.Retry;
        Add(100, bulk ? "bulk" : "standard", bulk ? 3 : 1);
        var write = config.Destination == Destination.Direct ? OperationKind.Direct : OperationKind.Callback;
        switch (config.Fixture)
        {
            case Fixture.Classification:
            case Fixture.Recovery:
                Add(101, "exceptional", 1);
                Add(102, "bulk", 2);
                Add(103, "bulk", 3);
                Add(104, "unmapped", 1);
                if (config.Fixture == Fixture.Recovery)
                    source.Faults[OperationKind.Discover] = [new(Disruption.Pass), new(Disruption.Unavailable)];
                break;
            case Fixture.Invalid:
                Add(101, "bulk", 2, 3);
                Add(102, "unmapped", 1);
                source.Save("ACT-103", new(Marker: config.Marker));
                source.Save("ACT-104", new(CustomerReference: "demo-missing", Marker: config.Marker,
                    Items: [new("8900000000000000169")]));
                break;
            case Fixture.Duplicate:
                source.Faults[OperationKind.Discover] = [new(Disruption.Duplicate)];
                break;
            case Fixture.Retry:
                source.Faults[write] = [new(Disruption.Unavailable), new(Disruption.LostResponse)];
                break;
            case Fixture.Conflict:
                source.Faults[write] = [new(Disruption.ConcurrentEdit)];
                break;
        }
        return source;
    }

    SourceReply Read(string instance, string id, bool gateway)
    {
        var row = Current(id);
        if (row?.Ticket is not Ticket ticket) return Error(404, "MISSING");
        if (!gateway) return new(200, new("record", row));
        if (ticket.Marker != Config.Marker) return Error(409, "NOT_SUBMITTED");
        var customer = ticket.EnrichedCustomer ?? ticket.CustomerReference;
        if (!Fields.BusinessText(customer) || ticket.Items is not { Length: > 0 and <= 100 } lines ||
            (ticket.ExpectedCount != null && ticket.ExpectedCount != lines.Length))
            return Error(422, "INCOMPLETE");
        List<string> ids = [];
        List<Line> overrides = [];
        foreach (var item in lines)
        {
            var digits = item?.Iccid?.Replace(" ", "").Replace("-", "");
            if (!Fields.Iccid(digits) || !Luhn(digits!) || ids.Contains(digits!) ||
                (item!.Tariff != null && !Fields.BusinessText(item.Tariff)))
                return Error(422, "INVALID_ITEM");
            ids.Add(digits!);
            if (item.Tariff != null) overrides.Add(new(digits, item.Tariff));
        }
        return new(200, new("generated", Gateway: new(instance, Config.ObjectKind, row, Guid.NewGuid(),
            ticket.EnrichedCustomer == null ? "source" : "gateway", new(customer!, [.. ids], [.. overrides]))));
    }

    static bool Luhn(string digits)
    {
        int total = 0;
        bool twice = false;
        foreach (char c in digits.Reverse())
        {
            int value = (c - '0') * (twice ? 2 : 1);
            total += value > 9 ? value - 9 : value;
            twice = !twice;
        }
        return total % 10 == 0;
    }
}
