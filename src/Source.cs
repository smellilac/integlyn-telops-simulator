using static Simulator.SourceReply;

namespace Simulator;

public sealed partial class Source
{
    public required Registration Config { get; init; }
    public List<Versioned> History { get; init; } = [];
    public Dictionary<Guid, Position> Positions { get; init; } = [];
    public Dictionary<OperationKind, List<Step>> Faults { get; init; } = [];
    public List<Trace> Attempts { get; init; } = [];
    public int AcceptedWrites { get; set; }
    public int Effects { get; set; }

    Versioned? Current(string id) => History.LastOrDefault(x => x.Id == id);

    Versioned Save(string id, Ticket? ticket, Update? write = null, VendorResult? result = null)
    {
        var old = Current(id);
        var now = Config.Profile == null ? DateTimeOffset.UtcNow :
            Config.Profile.Start.AddMinutes(History.Count);
        var row = new Versioned(id, History.Count + 1, old?.Created ?? now, now, ticket,
            write ?? old?.Projection, write != null || result != null, result ?? old?.Result);
        History.Add(row);
        return row;
    }

    public SourceReply Execute(string instance, Guid correlation, object body, OperationKind? operation = null)
    {
        if (body is Empty) return new(200, new("evidence", Evidence: this));
        var delivery = body is Receipt observation
            ? Attempts.Find(x => x.DeliveryId == observation.DeliveryId && x.Operation == nameof(OperationKind.Gateway))
            : null;
        string? id = body switch
        {
            Change c => c.Id,
            VendorRequest v => v.Id,
            Lookup l => l.Id,
            Search q => q.Parent,
            Update u => u.Id,
            Receipt => delivery?.Id,
            _ => null
        };
        if ((body is Lookup or Update or Change or Receipt || id != null) && !Fields.Valid(id))
            return Error(400, "INVALID_RECORD");
        var step = operation.HasValue ? Consume(operation.Value) : null;
        var result = step?.Mode switch
        {
            Disruption.TimeoutBefore => Error(504, "TIMEOUT"),
            Disruption.Unavailable => Error(503, "UNAVAILABLE"),
            Disruption.ServerError => Error(500, "SERVER_ERROR"),
            Disruption.RateLimit => Error(429, "RATE_LIMIT"),
            Disruption.Unauthorized => Error(401, "UNAUTHORIZED"),
            Disruption.Forbidden => Error(403, "FORBIDDEN"),
            Disruption.Reject => Error(422, "REJECTED"),
            Disruption.Malformed => Error(200, "MALFORMED"),
            _ => body switch
            {
                Change change => Edit(change),
                VendorRequest request => Handle(request, step?.Mode),
                Sequence sequence => Configure(sequence),
                Search query => Discover(query, step?.Mode),
                Lookup lookup => Read(instance, lookup.Id, operation == OperationKind.Gateway),
                Update update => Apply(update, step?.Mode),
                Receipt receipt when receipt.HttpStatus is >= 100 and <= 599 &&
                    (receipt.WorkflowId == null || Fields.Valid(receipt.WorkflowId)) => new SourceReply(200, new("observed")),
                _ => Error(400, "INVALID_INPUT")
            }
        };
        bool lost = step?.Mode == Disruption.LostResponse && result.Status is 200 or 204;
        Attempts.Add(new(correlation, DateTimeOffset.UtcNow, operation?.ToString() ?? body.GetType().Name,
            result.Body.Code, lost ? 504 : result.Status, step?.Mode, id,
            delivery?.Revision ?? result.Body.Record?.Revision ?? Current(id ?? "")?.Revision,
            result.Body.Gateway?.DeliveryId ?? (body as Receipt)?.DeliveryId, body as Update, body as Receipt));
        return (lost ? Error(504, "OUTCOME_UNKNOWN") : result) with { Delay = step?.DelayMs ?? 0 };
    }

    SourceReply Edit(Change change)
    {
        if (Config.Profile is { } profile && !profile.ValidChange(Config.Provider, change, History))
            return Error(400, "INVALID_RECORD");
        if ((Current(change.Id)?.Revision ?? 0) != change.ExpectedRevision)
            return Error(409, "REVISION_CONFLICT");
        if (change.ExpectedRevision == 0 && change.Ticket == null) return Error(404, "MISSING");
        return new(200, new("edited", Save(change.Id, change.Ticket)));
    }

    SourceReply Configure(Sequence sequence)
    {
        if (!sequence.Valid()) return Error(400, "INVALID_SEQUENCE");
        Faults[sequence.Operation] = [.. sequence.Steps];
        return new(200, new("configured"));
    }

    Step? Consume(OperationKind operation)
    {
        if (!Faults.TryGetValue(operation, out var queue) || queue.Count == 0) return null;
        var step = queue[0];
        if (step.Remaining == 1) queue.RemoveAt(0);
        else if (step.Remaining != null) queue[0] = step with { Remaining = step.Remaining - 1 };
        return step;
    }

    SourceReply Discover(Search query, Disruption? mode)
    {
        var start = query with { Continuation = null };
        var position = new Position(start, History.Count, 0, mode == Disruption.Reverse);
        if (query.Continuation is Guid key)
        {
            if (mode == Disruption.Expire) Positions.Remove(key);
            if (!Positions.TryGetValue(key, out position) || position.Query != start)
                return Error(410, "INVALID_CURSOR");
        }
        if (query.Size is < 1 or > 100 || query.Since < 0 || query.Since > position.Ceiling)
            return Error(400, "INVALID_RANGE");
        if (query.Parent != null)
        {
            var parent = Current(query.Parent);
            if (parent?.Ticket == null) return Error(404, "MISSING");
            if (parent.Revision != query.Revision) return Error(409, "REVISION_CONFLICT");
            return Slice(parent.Ticket.Items?.ToArray() ?? [], (items, next) => new(null, items, next, next == null, null));
        }
        var records = History.Take(position.Ceiling).Skip(query.Since).GroupBy(x => x.Id)
            .Select(g => g.Last()).Where(x => query.Marker == null || x.Ticket?.Marker == query.Marker)
            .OrderBy(x => x.Revision).ToArray();
        return Slice(records, (items, next) => new(items, null, next, next == null, next == null ? position.Ceiling : null));

        SourceReply Slice<T>(T[] data, Func<T[], Guid?, Page> page)
        {
            if (position.Reverse) Array.Reverse(data);
            int count = mode == Disruption.Empty ? 0 : query.Size;
            var batch = data.Skip(position.Offset).Take(count).ToArray();
            int offset = position.Offset + batch.Length;
            Guid? next = null;
            if (offset < data.Length)
            {
                next = Guid.NewGuid();
                Positions[next.Value] = position with { Offset = offset };
            }
            if (mode == Disruption.Duplicate && batch.Length > 0) batch = [.. batch, batch[0]];
            return new(200, new("page", Page: page(batch, next)));
        }
    }

    SourceReply Apply(Update update, Disruption? mode)
    {
        if (!update.Valid()) return Error(422, "INVALID_UPDATE");
        var row = Current(update.Id);
        if (row?.Ticket == null) return Error(404, "MISSING");
        var prior = History.Where(x => x.SelfGenerated && x.Projection != null && x.Id == update.Id)
            .Select(x => x.Projection!).FirstOrDefault(x => x.UpdateId == update.UpdateId ||
                (x.WorkflowId == update.WorkflowId && x.Sequence == update.Sequence));
        if (prior != null)
        {
            if (prior.WorkflowId != update.WorkflowId || prior.Sequence != update.Sequence ||
                prior.Status != update.Status || prior.Outcome != update.Outcome ||
                !(prior.ItemOutcomes ?? []).OrderBy(x => x.Key, StringComparer.Ordinal)
                    .SequenceEqual((update.ItemOutcomes ?? []).OrderBy(x => x.Key, StringComparer.Ordinal)))
                return Error(409, "CONTENT_CONFLICT");
            return new(200, new("duplicate", Id: row.Id, Revision: row.Revision));
        }
        if (row.Projection is { } last && (last.WorkflowId != update.WorkflowId ||
            last.Sequence >= update.Sequence || last.Status == "COMPLETED"))
            return Error(409, "STALE_OR_CONFLICTING");
        if (mode == Disruption.ConcurrentEdit)
            row = Save(row.Id, row.Ticket with { Status = "customer-edit" });
        if (row.Revision != update.ExpectedRevision) return Error(409, "REVISION_CONFLICT");
        string key = update.Outcome ?? update.Status;
        var mapped = Config.Mapping?.GetValueOrDefault(key) ?? key;
        AcceptedWrites++;
        Effects++;
        var saved = Save(row.Id, row.Ticket! with { Status = mapped }, update);
        return new(200, new("applied", Id: saved.Id, Revision: saved.Revision));
    }
}
