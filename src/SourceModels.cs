namespace Simulator;

public enum Provider { Dynamics, Jira, Gateway }
public enum Destination { ReadOnly, Direct, Callback }
public enum Fixture { Empty, Standard, Bulk, Classification, Duplicate, Modification, Recovery, Successful, Retry, Conflict, Invalid, Lifecycle, Large }
public record Registration(Provider Provider, string ObjectKind, string Reader, string Marker = "submitted",
    Destination Destination = Destination.ReadOnly, string? Writer = null, Fixture Fixture = Fixture.Empty,
    Dictionary<string, string>? Mapping = null, VendorProfile? Profile = null)
{
    public bool Valid() => Enum.IsDefined(Provider) && Enum.IsDefined(Fixture) && Enum.IsDefined(Destination)
        && Fields.Valid(ObjectKind) && Fields.Valid(Marker) && Reader is "reader1" or "reader2"
        && (Destination == Destination.ReadOnly ? Writer == null : Writer is "writer1" or "writer2")
        && (Mapping == null || Mapping.All(x => Fields.Valid(x.Key) && Fields.BusinessText(x.Value)))
        && (Profile == null || Destination != Destination.Callback && Profile.Valid(Provider));
}

public record Line(string? Iccid = null, string? Tariff = null);
public record Ticket(string? Reference = null, string? Title = null, string? Reporter = null,
    string? CustomerReference = null, string? Classification = null, string? Marker = null,
    string? Status = null, Line[]? Items = null, int? ExpectedCount = null, string? EnrichedCustomer = null,
    string? IssueKey = null, string? Region = null);
public record Change(string Id, int ExpectedRevision, Ticket? Ticket = null);
public record Lookup(string Id);
public record Search(int Since = 0, int Size = 10, string? Marker = null, Guid? Continuation = null,
    string? Parent = null, int? Revision = null);
public record Position(Search Query, int Ceiling, int Offset, bool Reverse);
public record Page(Versioned[]? Records, Line[]? Children, Guid? Continuation, bool Complete, int? Checkpoint);
public record Versioned(string Id, int Revision, DateTimeOffset Created, DateTimeOffset Modified,
    Ticket? Ticket, Update? Projection = null, bool SelfGenerated = false, VendorResult? Result = null);
public record Canonical(string CustomerReference, string[] Iccids, Line[] TariffOverrides)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.Never)]
    public string? Tariff => null;
}
public record Envelope(string Source, string ObjectKind, Versioned Record, Guid DeliveryId,
    string CustomerOrigin, Canonical Request);
public record Receipt(Guid DeliveryId, int HttpStatus, bool Acknowledged, string? WorkflowId = null);
public record Update(string Id, string WorkflowId, string UpdateId, int Sequence, int ExpectedRevision,
    string Status, string? Outcome = null, Dictionary<string, string>? ItemOutcomes = null)
{
    public bool Valid() => Fields.Valid(Id) && Fields.Valid(WorkflowId) && Fields.Valid(UpdateId)
        && Sequence > 0 && ExpectedRevision > 0
        && (Status == "COMPLETED" ? Outcome is "SUCCEEDED" or "PARTIALLY_SUCCEEDED" or "REJECTED" or "FAILED"
            : Outcome == null && ItemOutcomes == null && Status is "RUNNING" or "AWAITING_APPROVAL" or "RECONCILING" or "ATTENTION_REQUIRED")
        && (ItemOutcomes == null || ItemOutcomes.All(x => Fields.Iccid(x.Key) && Fields.Valid(x.Value)));
}

public enum OperationKind { Get, Discover, Gateway, Direct, Callback }
public enum Disruption
{
    Pass, TimeoutBefore, Unavailable, RateLimit, Unauthorized, Forbidden, Malformed,
    Duplicate, Empty, Reverse, Expire, ConcurrentEdit, LostResponse, Reject, ServerError
}
public record Step(Disruption Mode, int? Remaining = 1, int DelayMs = 0);
public record Sequence(OperationKind Operation, Step[] Steps)
{
    public bool Valid() => Enum.IsDefined(Operation) && Steps != null && Steps.All(x => x != null
        && Enum.IsDefined(x.Mode) && x.Remaining is null or >= 1 and <= 10000 && x.DelayMs is >= 0 and <= 30000
        && x.Mode switch
        {
            Disruption.Empty or Disruption.Duplicate or Disruption.Reverse or Disruption.Expire => Operation == OperationKind.Discover,
            Disruption.ConcurrentEdit or Disruption.LostResponse or Disruption.Reject => Operation is OperationKind.Direct or OperationKind.Callback,
            Disruption.Malformed => Operation is OperationKind.Get or OperationKind.Discover,
            _ => true
        });
}
public record Trace(Guid Correlation, DateTimeOffset At, string Operation, string Result, int HttpStatus,
    Disruption? Fault, string? Id, int? Revision, Guid? DeliveryId, Update? Write, Receipt? Receipt);
public record SourceAnswer(string Code, Versioned? Record = null, Page? Page = null, Envelope? Gateway = null,
    Source? Evidence = null, string? Id = null, int? Revision = null);
public record SourceReply(int Status, SourceAnswer Body, int Delay = 0)
{
    public static SourceReply Error(int status, string code) => new(status, new(code));
}
