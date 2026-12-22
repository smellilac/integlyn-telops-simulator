using System.Globalization;
using System.Text.RegularExpressions;
using static Simulator.SourceReply;
using Row = System.Collections.Generic.Dictionary<string, object?>;

namespace Simulator;

public sealed partial class Source
{
    public Dictionary<Guid, VendorCursor> VendorPositions { get; init; } = [];

    SourceReply Browse(VendorRequest request, Disruption? mode)
    {
        var query = request.Search!;
        bool jira = request.Provider == Provider.Jira;
        var cursor = new VendorCursor(query, 0, History.Count, 0, false, mode == Disruption.Reverse);
        if (request.Token != null)
        {
            if (!Guid.TryParseExact(request.Token, "D", out var key) ||
                !VendorPositions.TryGetValue(key, out var saved) || saved.Delta != request.Delta ||
                (jira ? saved.Search != query : saved.Search.Table != query.Table ||
                    query.Select != null || query.Filter != null || query.Order != null))
                return Error(jira ? 400 : 410, "INVALID_CURSOR");
            if (mode == Disruption.Expire)
            {
                VendorPositions.Remove(key);
                return Error(jira ? 400 : 410, "INVALID_CURSOR");
            }
            cursor = saved.Delta ? cursor with { Since = saved.Ceiling, Search = saved.Search } : saved;
            query = cursor.Search;
        }
        if (query.Size is < 1 or > 5000) return Error(400, "INVALID_SIZE");
        var rows = History.Take(cursor.Ceiling).GroupBy(x => x.Id).Select(x => x.Last())
            .Where(x => x.Revision > cursor.Since).OrderBy(x => x.Revision).ToList();
        List<object> data;
        if (jira)
        {
            if (!Window(query.Filter!, out var start, out var end, out var statuses)) return Error(400, "INVALID_JQL");
            data = rows.Where(x => x.Ticket != null && x.Modified >= start && x.Modified < end &&
                    (statuses == null || statuses.Contains(JiraStatus(x.Ticket))))
                .Select(x => Issue(x, query.Select)).ToList();
        }
        else if (query.Table == Profile.Children)
        {
            var filter = query.Filter?.Split(' ');
            if (query.Track || query.Order != Column("new_lineid") + " asc" ||
                filter is not [var parent, "eq", var id] || parent != Column("_new_order_value") ||
                !Guid.TryParseExact(id, "D", out _)) return Error(400, "INVALID_JOIN");
            var row = rows.Find(x => x.Id == id);
            var children = (row?.Ticket?.Items ?? []).Select((item, index) => Child(row!, item, index));
            data = children.Select(x => (object)Select(x, query.Select, Column("new_lineid"))).ToList();
        }
        else
        {
            string primary = Column("new_orderid");
            if (!query.Track || query.Filter != null || query.Order != null || query.Select != primary)
                return Error(400, "TRACK_KEYS_ONLY");
            data = rows.Where(x => x.Ticket != null || cursor.Since > 0).Select(x => (object)(x.Ticket == null
                ? new Row { ["id"] = x.Id, ["reason"] = "deleted" }
                : new Row { [primary] = x.Id, ["@odata.etag"] = Tag(x) })).ToList();
        }
        if (cursor.Reverse) data.Reverse();
        int offset = cursor.Offset;
        if (mode == Disruption.Duplicate && offset > 0) offset--;
        var page = data.Skip(offset).Take(mode == Disruption.Empty ? 0 : query.Size).ToList();
        int next = offset + page.Count;
        // Even a single-record fixture can replay across a page boundary.
        if (mode == Disruption.Duplicate && cursor.Offset == 0 && page.Count > 0) next--;
        Guid? continuation = null;
        if (next < data.Count)
        {
            continuation = Guid.NewGuid();
            VendorPositions[continuation.Value] = cursor with { Offset = next };
        }
        if (jira) request.Output = new { issues = page, nextPageToken = continuation, isLast = continuation == null };
        else
        {
            var result = new Row { ["value"] = page };
            string root = $"https://synthetic.crm4.dynamics.com/api/data/v9.2/{query.Table}?";
            if (continuation != null) result["@odata.nextLink"] = root + "$skiptoken=" + continuation;
            else if (query.Track)
            {
                var delta = Guid.NewGuid();
                VendorPositions[delta] = cursor with { Delta = true };
                result["@odata.deltaLink"] = root + "$deltatoken=" + delta;
            }
            request.Output = result;
        }
        return new(200, new("page"));
    }

    bool Window(string jql, out DateTimeOffset start, out DateTimeOffset end, out string[]? statuses)
    {
        statuses = null;
        const string scope = """
            \Aproject in \(([1-9][0-9]*(?:,[1-9][0-9]*)*)\) AND issuetype in \(([1-9][0-9]*(?:,[1-9][0-9]*)*)\) AND status in \(([1-9][0-9]*(?:,[1-9][0-9]*)*)\)
            """;
        const RegexOptions options = RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.NonBacktracking;
        var ids = Regex.Match(jql, scope, options);
        if (ids.Success && jql.EndsWith(" ORDER BY updated ASC, key ASC", StringComparison.Ordinal))
        {
            statuses = ids.Groups[1].Value.Split(',').Contains(Profile.ProjectId) &&
                ids.Groups[2].Value.Split(',').Contains(Profile.IssueTypeId) ? ids.Groups[3].Value.Split(',') : [];
            jql = "project=" + Profile.Project + jql[ids.Length..];
        }
        start = DateTimeOffset.MinValue;
        end = DateTimeOffset.MaxValue;
        const string pattern = """
            \Aproject\s*=\s*(?:"([A-Z0-9]+)"|([A-Z0-9]+))(?:\s+AND\s+updated\s*>=\s*"([^"]+)")?(?:\s+AND\s+updated\s*<\s*"([^"]+)")?\s+ORDER BY updated ASC,\s*(?:id|key) ASC\z
            """;
        var match = Regex.Match(jql, pattern, options);
        return match.Success && string.Equals(match.Groups[1].Value + match.Groups[2].Value, Profile.Project, StringComparison.OrdinalIgnoreCase)
            && (!match.Groups[3].Success || Parse(match.Groups[3].Value, out start))
            && (!match.Groups[4].Success || Parse(match.Groups[4].Value, out end)) && start < end;

        static bool Parse(string value, out DateTimeOffset result) => DateTimeOffset.TryParseExact(value,
            "yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out result);
    }
}
