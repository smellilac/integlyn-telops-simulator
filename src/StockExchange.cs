using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Simulator;

public record StockBatch(byte[] Payload, Dictionary<string, object>? Manifest);
public record StockResult(int Status, object Body);

public sealed partial class Stock
{
    public byte[] Secret { get; init; } = RandomNumberGenerator.GetBytes(32);
    bool Stream => Setup.Incremental && Setup.System != StockSystem.Export;

    string Token(string kind, int start, int cut, int page)
    {
        var prefix = $"{kind}.{Epoch}.{start}.{cut}.{page}";
        return prefix + "." + Convert.ToHexString(HMACSHA256.HashData(Secret, Encoding.UTF8.GetBytes(prefix)));
    }

    bool Parse(string token, string kind, int start, out int cut, out int page)
    {
        cut = page = 0;
        return token.Length <= 128 && token.Split('.') is [_, _, _, var c, var p, _]
            && int.TryParse(c, out cut) && cut >= Floor && cut <= History.Count && cut >= start
            && int.TryParse(p, out page) && CryptographicOperations.FixedTimeEquals(
                Encoding.UTF8.GetBytes(token), Encoding.UTF8.GetBytes(Token(kind, start, cut, page)));
    }

    public StockResult Read(string source, string scope, string route, StockQuery query, StockFailure fault)
    {
        var revision = Generation.ToString("N");
        if (route == "capabilities")
            return new(200, new
            {
                sourceId = source,
                scopeId = scope,
                scopeRevision = ScopeRevision,
                Setup.System,
                attributes = Setup.Attributes ?? StockSetup.All,
                Setup.Coverage,
                Setup.Subset,
                Setup.PageSize,
                snapshot = Setup.System != StockSystem.Export,
                incremental = Stream,
                export = true,
                cut = History.Count
            });
        bool changes = route == "changes", batch = route == "export";
        if (changes && !Stream || !batch && Setup.System == StockSystem.Export)
            return new(409, new { code = "UNSUPPORTED" });
        int start = 0, cut = History.Count, page = 1;
        if (changes != (query.Cursor != null) || batch && query.NextPage != null)
            return new(400, new { code = "INVALID_QUERY" });
        if (query.Cursor != null && !Parse(query.Cursor, "cursor", 0, out start, out _)
            || query.NextPage != null && !Parse(query.NextPage, route, start, out cut, out page))
            return new(410, new { code = "REBASELINE" });
        if (fault == StockFailure.Stale) cut = Math.Max(start, Math.Max(Floor, cut - 1));
        if (fault == StockFailure.DuplicatePage && page > 1) page--;
        var observed = Time(cut);
        var envelope = new Dictionary<string, object>
        {
            ["schemaVersion"] = "1.0",
            ["dataset"] = "SIM_INVENTORY",
            ["sourceId"] = source,
            ["scopeId"] = scope,
            ["scopeRevision"] = ScopeRevision,
            ["observedAt"] = observed,
            ["coverage"] = Setup.Subset ? "AUTHORIZED_SUBSET" : "ENTIRE"
        };
        // A redelivery occupies a feed position but never changes the source dataset.
        var edits = History.Take(cut).Where(e => e.Action != StockAction.Replay).ToLookup(e => e.Index);
        var id = $"{revision}-{Epoch}-{cut}";
        int offset = (page - 1) * Setup.PageSize;
        int total;
        if (changes)
        {
            total = cut - start;
            var deltas = History.Skip(start + offset).Take(Math.Min(Setup.PageSize, Math.Max(0, total - offset))).Select(e =>
            {
                if (e.ReplayVersion is int original) e = History[original - 1];
                var version = e.ExpectedCut + 1;
                var at = Time(version).AddSeconds(-30);
                var key = $"{revision}-{version}";
                return Removed(e)
                    ? new StockDelta(key, "DELETE", at, null, Key(e.Index), Card(e.Index), version)
                    : new StockDelta(key, "UPSERT", at, Row(e.Index, version, edits));
            }).ToList();
            if (fault == StockFailure.Reverse) deltas.Reverse();
            if (fault == StockFailure.DuplicateChange && deltas.Count > 0) deltas.Add(deltas[0]);
            if (fault == StockFailure.Conflict && deltas.FirstOrDefault()?.Record is { } record)
                deltas.Add(deltas[0] with { Record = new(record) { ["service"] = "UNKNOWN", ["tariffRef"] = "disputed" } });
            envelope["kind"] = "CHANGES";
            envelope["intervalId"] = $"{id}-{start}";
            envelope["fromCursor"] = query.Cursor!;
            envelope["changes"] = deltas;
        }
        else
        {
            var indices = new SortedSet<int>(Enumerable.Range(0, Setup.Size));
            foreach (var e in History.Take(cut))
            {
                if (e.Action == StockAction.Replay) continue;
                if (Removed(e)) indices.Remove(e.Index);
                else indices.Add(e.Index);
            }
            total = indices.Count;
            var rows = indices.Skip(offset).Take(batch ? total : Setup.PageSize).Select(i => Row(i, cut, edits)).ToArray();
            if (fault == StockFailure.InvalidRecord && rows.Length > 0) rows[0]["iccid"] = "invalid";
            if (batch) return Export(id, rows, envelope, fault);
            envelope["kind"] = "SNAPSHOT";
            envelope["snapshotId"] = id;
            envelope["records"] = rows;
        }
        bool complete = offset + Setup.PageSize >= total;
        if (fault == StockFailure.MissingFinal && complete) return new(503, new { code = "INTERRUPTED" });
        if (fault == StockFailure.Boundary) envelope["observedAt"] = observed.AddSeconds(1);
        envelope["page"] = page;
        envelope["reportedCount"] = total;
        envelope["complete"] = complete;
        if (!complete) envelope["nextPage"] = fault == StockFailure.InvalidToken ? "expired" : Token(route, start, cut, page + 1);
        else if (Stream) envelope["throughCursor"] = Token("cursor", 0, cut, 0);
        return new(200, envelope);
    }

    static StockResult Export(string id, Dictionary<string, object>[] rows, Dictionary<string, object> manifest, StockFailure fault)
    {
        if (fault == StockFailure.Reuse)
        {
            if (rows.Length > 0) rows[0]["tariffRef"] = "disputed";
        }
        var bytes = JsonSerializer.SerializeToUtf8Bytes(new { kind = "FULL_PAYLOAD", importId = id, records = rows }, JsonSerializerOptions.Web);
        manifest["kind"] = "FULL_IMPORT";
        manifest["importId"] = id;
        manifest["complete"] = true;
        manifest["recordCount"] = rows.Length + (fault == StockFailure.Count ? 1 : 0);
        manifest["byteLength"] = bytes.Length;
        manifest["sha256"] = Convert.ToHexStringLower(SHA256.HashData(bytes));
        if (fault == StockFailure.Partial) bytes = bytes[..(bytes.Length / 2)];
        if (fault == StockFailure.Corrupt) bytes[0] ^= 1;
        return new(200, new StockBatch(bytes, fault == StockFailure.MissingManifest ? null : manifest));
    }
}
