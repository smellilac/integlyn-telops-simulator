using System.Text.Json;
using System.Text.RegularExpressions;

namespace Simulator;

public record VendorProfile(
    string Table = "new_orders", string Children = "new_lines",
    string Project = "ACT", string ProjectId = "10", string IssueType = "Task",
    string Transition = "20", string Target = "Done", string IssueTypeId = "11",
    string StatusId = "12", string TargetId = "13", string FilterId = "17",
    string ReaderAccount = "reader-account-id", string WriterAccount = "writer-account-id",
    Dictionary<string, string>? Columns = null, DateTimeOffset? Epoch = null)
{
    internal DateTimeOffset Start => Epoch?.ToUniversalTime() ?? DateTimeOffset.UnixEpoch.AddYears(56);

    static readonly string[] Parent = ["new_orderid", "new_stage", "new_kind", "_new_customer_value",
        "new_count", "new_plan", "new_region", "new_cards", "new_reference", "new_enriched",
        "new_workflow", "new_revision", "new_status", "new_outcome", "new_results", "new_provider", "new_providerregion"];
    static readonly string[] Child = ["new_lineid", "_new_order_value", "new_card", "new_override"];
    static readonly string[] Custom = Enumerable.Range(1, 13).Select(i => $"customfield_{i}").ToArray();

    internal string Name(string key) => Columns?.GetValueOrDefault(key) ?? key;

    internal bool Valid(Provider provider)
    {
        if (provider == Provider.Gateway || Start.Year is < 2000 or > 2100 ||
            !Identifier(Table) || !Identifier(Children) || Table == Children ||
            !ProjectKey(Project) || !Numeric(ProjectId) || !Numeric(Transition) ||
            !Numeric(IssueTypeId) || !Numeric(StatusId) || !Numeric(TargetId) || TargetId == StatusId ||
            !Numeric(FilterId) || !Fields.Valid(ReaderAccount) || !Fields.Valid(WriterAccount) || ReaderAccount == WriterAccount ||
            !Fields.BusinessText(IssueType) || !Fields.BusinessText(Target)) return false;
        string[] names = provider == Provider.Jira ? Custom : [.. Parent, .. Child];
        return (Columns == null || Columns.All(x => names.Contains(x.Key) && Identifier(x.Value)
            && (provider == Provider.Jira ? Regex.IsMatch(x.Value, @"\Acustomfield_[0-9]+\z")
                : x.Value is not ("modifiedon" or "createdon"))))
            && names.Select(Name).Distinct(StringComparer.OrdinalIgnoreCase).Count() == names.Length;
    }

    static bool Identifier(string s) => Fields.Valid(s) && Regex.IsMatch(s, @"\A[a-z_][a-z0-9_]*\z");
    static bool Numeric(string s) => Fields.Valid(s) && Regex.IsMatch(s, @"\A[1-9][0-9]{0,17}\z");
    static bool ProjectKey(string s) => Fields.Valid(s) && Regex.IsMatch(s, @"\A[A-Z][A-Z0-9]{1,15}\z");

    internal string Key(Versioned row) => row.Ticket?.IssueKey ?? $"{Project}-{row.Id}";

    internal bool ValidChange(Provider provider, Change change, List<Versioned> history)
    {
        if (change.Ticket?.Items is { } items && (items.Length > 100 || items.Any(x => x == null))) return false;
        if (provider == Provider.Dynamics)
            return Guid.TryParseExact(change.Id, "D", out var id) && id.ToString() == change.Id;
        if (!Numeric(change.Id)) return false;
        if (change.Ticket == null) return true;
        string key = change.Ticket?.IssueKey ?? $"{Project}-{change.Id}";
        return key.StartsWith(Project + "-", StringComparison.Ordinal) && Numeric(key[(Project.Length + 1)..])
            && !history.Any(x => x.Ticket != null && x.Id != change.Id && Key(x) == key);
    }
}

public record VendorResult(string? Workflow, int? Sequence, string? Status, string? Outcome, string? Items);
public record VendorSearch(string Table, string? Select, string? Filter, string? Order, int Size, bool Track);
public record VendorCursor(VendorSearch Search, int Since, int Ceiling, int Offset, bool Delta, bool Reverse);

public sealed record VendorRequest(Provider Provider, string Table, string? Record = null,
    VendorSearch? Search = null, string? Token = null, bool Delta = false, bool Transition = false,
    JsonElement? Body = null, string? Match = null, bool Myself = false)
{
    public string? Id { get; private set; }
    public bool Writer { get; set; }
    public object? Output { get; set; }

    internal void Resolve(Source source)
    {
        Id = Record;
        if (Provider == Provider.Jira && Record?.Contains('-') == true)
            Id = source.History.AsEnumerable().Reverse().DistinctBy(x => x.Id)
                .FirstOrDefault(x => x.Ticket != null && source.Config.Profile!.Key(x) == Record)?.Id;
    }
}
