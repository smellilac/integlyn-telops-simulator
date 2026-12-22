using System.Text.Json;
using static Simulator.SourceReply;
using Row = System.Collections.Generic.Dictionary<string, object?>;

namespace Simulator;

public sealed partial class Source
{
    VendorProfile Profile => Config.Profile!;
    string Column(string name) => Profile.Name(name);
    static string Tag(Versioned row) => $"W/\"{row.Revision}\"";

    SourceReply Handle(VendorRequest request, Disruption? mode)
    {
        if (request.Provider == Provider.Dynamics && request.Table != Profile.Table &&
            (request.Table != Profile.Children || request.Record != null)) return Error(404, "UNKNOWN_TABLE");
        if (request.Myself)
        {
            request.Output = new
            {
                accountId = request.Writer ? Profile.WriterAccount : Profile.ReaderAccount,
                active = true,
                timeZone = "UTC"
            };
            return new(200, new("account"));
        }
        if (request.Record == null) return Browse(request, mode);
        if (request.Id == null || Current(request.Id) is not { Ticket: not null } row) return Error(404, "MISSING");
        if (request.Body is JsonElement body)
        {
            if (!request.Writer) return Error(403, "FORBIDDEN");
            if (mode == Disruption.ConcurrentEdit)
            {
                Save(row.Id, row.Ticket with { Status = "customer-edit" });
                return Error(request.Provider == Provider.Jira ? 409 : 412, "CONFLICT");
            }
            if (!Unique(body)) return Error(400, "INVALID_BODY");
            return request.Provider == Provider.Jira ? JiraWrite(row, request, body) : Patch(row, request, body);
        }
        if (request.Transition)
        {
            var fields = new Row { [Column("customfield_8")] = new { operations = new[] { "set" } } };
            object[] transitions = row.Ticket.Status == Profile.Target ? [] :
                [new { id = Profile.Transition, name = Profile.Target, to = new { id = Profile.TargetId, name = Profile.Target }, fields, isAvailable = true }];
            request.Output = new { transitions };
        }
        else if (request.Provider == Provider.Jira)
        {
            var select = request.Search?.Select;
            if (request.Writer && (select == null || select.Split(',').Any(x =>
                x is not ("project" or "issuetype" or "status" or "updated") && x != Column("customfield_8"))))
                return Error(403, "FORBIDDEN");
            request.Output = Issue(row, select);
        }
        else
        {
            var fields = Parent(row, request.Writer);
            if (request.Search?.Select is string select)
            {
                if (select.Split(',').Any(x => !fields.ContainsKey(x)))
                    return request.Writer ? Error(403, "FORBIDDEN") : Error(400, "INVALID_COLUMN");
                fields = Select(fields, select, Column("new_orderid"));
            }
            request.Output = fields;
        }
        return new(200, new("record"));
    }

    static Row Select(Row fields, string? names, string primary)
    {
        if (names == null) return fields;
        var keep = names.Split(',').ToHashSet();
        keep.Add(primary);
        keep.Add("@odata.etag");
        return fields.Where(x => keep.Contains(x.Key)).ToDictionary();
    }

    Row Parent(Versioned row, bool writer)
    {
        var t = row.Ticket!;
        var fields = new Row
        {
            ["@odata.etag"] = Tag(row),
            [Column("new_orderid")] = row.Id,
            [Column("new_workflow")] = row.Result?.Workflow,
            [Column("new_revision")] = row.Result?.Sequence,
            [Column("new_status")] = row.Result?.Status,
            [Column("new_outcome")] = row.Result?.Outcome,
            [Column("new_results")] = row.Result?.Items
        };
        if (writer) return fields;
        fields["modifiedon"] = row.Modified;
        fields["createdon"] = row.Created;
        fields[Column("new_reference")] = t.Reference;
        fields[Column("new_kind")] = t.Classification switch
        {
            "standard" => "1",
            "exceptional" => "2",
            "bulk" => "3",
            _ => t.Classification
        };
        fields[Column("new_stage")] = t.Marker;
        fields[Column("_new_customer_value")] = t.CustomerReference;
        fields[Column("new_enriched")] = t.EnrichedCustomer;
        fields[Column("new_count")] = t.ExpectedCount;
        fields[Column("new_plan")] = t.Items?.FirstOrDefault()?.Tariff;
        fields[Column("new_cards")] = JsonSerializer.Serialize(t.Items?.Select(x => x.Iccid));
        fields[Column("new_region")] = t.Region ?? "west";
        fields[Column("new_provider")] = t.CustomerReference == "demo-b" ? "carrier-b" : "carrier-a";
        fields[Column("new_providerregion")] = t.CustomerReference == "demo-b" ? "south" : "north";
        return fields;
    }

    Row Child(Versioned row, Line item, int index) => new()
    {
        ["@odata.etag"] = Tag(row),
        [Column("new_lineid")] = $"{History.FindIndex(x => x.Id == row.Id):x8}-0001-4000-8000-{index:D12}",
        [Column("_new_order_value")] = row.Id,
        [Column("_new_customer_value")] = row.Ticket!.CustomerReference,
        [Column("new_card")] = item.Iccid,
        [Column("new_override")] = item.Tariff
    };

    string JiraStatus(Ticket ticket) => ticket.Status == Profile.Target ? Profile.TargetId : Profile.StatusId;

    object Issue(Versioned row, string? select)
    {
        var t = row.Ticket!;
        var fields = new Row
        {
            ["project"] = new { id = Profile.ProjectId, key = Profile.Project },
            ["issuetype"] = new { id = Profile.IssueTypeId, name = Profile.IssueType },
            ["summary"] = t.Title,
            ["status"] = new { id = JiraStatus(t), name = t.Status },
            ["updated"] = row.Modified.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'+0000'"),
            ["created"] = row.Created.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'+0000'"),
            [Column("customfield_1")] = t.Marker == null ? null : new { id = t.Marker },
            [Column("customfield_2")] = t.Classification == null ? null : new
            {
                id = t.Classification switch
                {
                    "standard" => "101",
                    "exceptional" => "102",
                    "bulk" => "103",
                    "unmapped" => "999",
                    _ => t.Classification
                }
            },
            [Column("customfield_3")] = t.CustomerReference,
            [Column("customfield_4")] = JsonSerializer.Serialize(t.Items, JsonSerializerOptions.Web),
            [Column("customfield_5")] = t.ExpectedCount,
            [Column("customfield_6")] = t.Items?.FirstOrDefault()?.Tariff,
            [Column("customfield_7")] = new { id = Profile.FilterId },
            [Column("customfield_8")] = row.Result?.Items,
            [Column("customfield_9")] = t.Reference,
            [Column("customfield_10")] = t.Region ?? "west",
            [Column("customfield_11")] = t.CustomerReference == "demo-b" ? "carrier-b" : "carrier-a",
            [Column("customfield_12")] = t.CustomerReference == "demo-b" ? "south" : "north",
            [Column("customfield_13")] = t.Items is [var single] ? single.Iccid : null
        };
        return new { id = row.Id, key = Profile.Key(row), fields = Select(fields, select, "") };
    }

    static bool Unique(JsonElement body) => body.ValueKind == JsonValueKind.Object &&
        body.EnumerateObject().Select(x => x.Name).Distinct().Count() == body.EnumerateObject().Count();

    SourceReply Patch(Versioned row, VendorRequest request, JsonElement body)
    {
        if (request.Match != Tag(row)) return Error(412, "PRECONDITION_FAILED");
        var old = row.Result;
        var result = old ?? new(null, null, null, null, null);
        if (!body.EnumerateObject().Any()) return Error(400, "EMPTY_PATCH");
        foreach (var field in body.EnumerateObject())
        {
            if (field.Name == Column("new_revision"))
            {
                if (field.Value.ValueKind != JsonValueKind.Number || !field.Value.TryGetInt32(out int n))
                    return Error(400, "INVALID_SEQUENCE");
                result = result with { Sequence = n };
                continue;
            }
            if (field.Value.ValueKind is not (JsonValueKind.String or JsonValueKind.Null)) return Error(400, "INVALID_VALUE");
            var value = field.Value.GetString();
            if (field.Name == Column("new_workflow")) result = result with { Workflow = value };
            else if (field.Name == Column("new_status")) result = result with { Status = value };
            else if (field.Name == Column("new_outcome")) result = result with { Outcome = value };
            else if (field.Name == Column("new_results")) result = result with { Items = value };
            else return Error(403, "FORBIDDEN");
        }
        return CommitVendor(row, result, row.Ticket!);
    }

    SourceReply JiraWrite(Versioned row, VendorRequest request, JsonElement body)
    {
        if (body.EnumerateObject().Any(x => x.Name != "fields" && !(request.Transition && x.Name == "transition")))
            return Error(400, "INVALID_FIELD");
        var ticket = row.Ticket!;
        if (request.Transition)
        {
            if (ticket.Status == Profile.Target || !body.TryGetProperty("transition", out var transition)
                || !Unique(transition) || !transition.TryGetProperty("id", out var id)
                || id.ValueKind != JsonValueKind.String || id.GetString() != Profile.Transition)
                return Error(400, "INVALID_TRANSITION");
            ticket = ticket with { Status = Profile.Target };
        }
        var result = row.Result;
        if (body.TryGetProperty("fields", out var fields))
        {
            if (!Unique(fields) || fields.EnumerateObject().Count() != 1 ||
                !fields.TryGetProperty(Column("customfield_8"), out var value) || value.ValueKind != JsonValueKind.String)
                return Error(400, "INVALID_FIELD");
            result = new(null, null, null, null, value.GetString());
        }
        else if (!request.Transition) return Error(400, "MISSING_FIELDS");
        return CommitVendor(row, result, ticket);
    }

    SourceReply CommitVendor(Versioned row, VendorResult? result, Ticket ticket)
    {
        AcceptedWrites++;
        if (result == row.Result && ticket == row.Ticket) return new(204, new("duplicate"));
        Save(row.Id, ticket, result: result ?? new(null, null, null, null, null));
        Effects++;
        return new(204, new("applied"));
    }
}
