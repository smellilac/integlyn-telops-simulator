using System.Security.Cryptography;
using System.Text.Json;

namespace Simulator;

public record StockObservationRequest(string ExpectedScopeRevision, int ExpectedWarehouseCut,
    int ExpectedCrmCut, Guid IdempotencyKey);
public record StockEvidence(int Cut, int Count, string SnapshotId, string RecordsSha256);
public record StockObservation(StockObservationRequest Request, DateTime ObservedAt,
    StockEvidence Warehouse, StockEvidence Crm);

public sealed partial class Stock
{
    public List<StockObservation> Observations { get; init; } = [];

    [System.Text.Json.Serialization.JsonIgnore]
    public TimeProvider Clock { get; init; } = TimeProvider.System;

    // Match the precision of the consumer's persisted UTC boundary.
    DateTime SourceUtc()
    {
        var now = Clock.GetUtcNow().UtcDateTime;
        return now.AddTicks(-(now.Ticks % TimeSpan.TicksPerMicrosecond));
    }

    DateTime Boundary(int cut, int observation)
    {
        var at = Time(cut);
        if (observation == 0) return at;
        var receipt = Observations[observation - 1];
        var evidence = Setup.System == StockSystem.Inventory ? receipt.Warehouse : receipt.Crm;
        return evidence.Cut == cut ? receipt.ObservedAt : at;
    }

    string Publication(int cut, int observation)
    {
        var id = $"{Generation:N}-{Epoch}-{cut}";
        return observation == 0 ? id : $"{id}-o{observation}";
    }

    StockEvidence Scan()
    {
        // The immutable seed and edit prefix reproduce these rows on every page.
        var cut = History.Count;
        var edits = History.Where(e => e.Action != StockAction.Replay).ToLookup(e => e.Index);
        var indices = Indices(cut);
        using var digest = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (var index in indices)
            digest.AppendData(JsonSerializer.SerializeToUtf8Bytes(Row(index, cut, edits), JsonSerializerOptions.Web));
        return new(cut, indices.Count, Publication(cut, Observations.Count + 1), Convert.ToHexStringLower(digest.GetHashAndReset()));
    }

    public StockResult Observe(Stock crm, StockObservationRequest request)
    {
        if (Setup.System != StockSystem.Inventory || crm.Setup.System != StockSystem.Crm
            || SharedRevision == null || SharedRevision != crm.SharedRevision
            || ScopeRevision != request.ExpectedScopeRevision)
            return new(409, new { code = "SCOPE_CONFLICT" });
        var previous = Observations.Find(o => o.Request.IdempotencyKey == request.IdempotencyKey);
        if (previous != null)
            return previous.Request == request ? new(200, previous) : new(409, new { code = "KEY_CONFLICT" });
        if (History.Count != request.ExpectedWarehouseCut || crm.History.Count != request.ExpectedCrmCut)
            return new(409, new { code = "CUT_CONFLICT" });
        if (Observations.Count >= 10000)
            return new(409, new { code = "OBSERVATION_LIMIT" });
        if (Faults.FirstOrDefault() != StockFailure.None || crm.Faults.FirstOrDefault() != StockFailure.None)
            return new(503, new { code = "SOURCE_UNAVAILABLE" });

        var warehouse = Scan();
        var customers = crm.Scan();
        var now = SourceUtc();
        if (now <= Boundary(warehouse.Cut, Observations.Count)
            || now <= crm.Boundary(customers.Cut, crm.Observations.Count))
            return new(409, new { code = "CLOCK_CONFLICT" });
        var receipt = new StockObservation(request, now, warehouse, customers);
        Observations.Add(receipt);
        crm.Observations.Add(receipt);
        return new(200, receipt);
    }
}
