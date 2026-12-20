namespace Simulator;

public sealed class Operation(string id, string iccid, string? customerReference, string? tariff)
{
    public string Id { get; } = id;
    public string Iccid { get; } = iccid;
    public string? CustomerReference { get; } = customerReference;
    public string? Tariff { get; } = tariff;
    public string Status { get; set; } = "not_executed";
    public bool Rejected { get; set; }
    public int Attempts { get; set; }
    public bool Matches(Input input) => Iccid == input.Iccid && CustomerReference == input.CustomerReference && Tariff == input.Tariff;
    public Reply Current() => new(200, new(Status, OperationId: Id));
}

public static class Ledger
{
    public static Reply Write(World world, ActionId action, Input input, Reply? failure, FaultMode? mode)
    {
        string key = $"{action}/{input.Key}";
        if (!world.Operations.TryGetValue(key, out var op))
        {
            op = new($"external-{world.Operations.Count + 1}", input.Iccid!, input.CustomerReference, input.Tariff);
            world.Operations.Add(key, op);
        }
        if (!op.Matches(input))
            return Reply.Error(409, "KEY_CONFLICT");

        op.Attempts++;
        if (failure != null && mode != FaultMode.Reject) return failure;
        if (mode == FaultMode.LostResponse && (op.Status != "not_executed" || op.Rejected))
            return Reply.Error(504, "OUTCOME_UNKNOWN");
        if (op.Status != "not_executed") return op.Current();
        if (op.Rejected) return Reply.Error(422, "OPERATION_REJECTED");
        if (failure != null)
        {
            op.Rejected = mode == FaultMode.Reject;
            return failure;
        }
        bool accepted = action == ActionId.Activate
            ? Operator.Accept(world, op, mode == FaultMode.Pending)
            : BillingSystem.Synchronize(world, op);
        if (!accepted)
        {
            op.Rejected = true;
            return Reply.Error(422, "OPERATION_REJECTED");
        }
        return mode == FaultMode.LostResponse ? Reply.Error(504, "OUTCOME_UNKNOWN") : op.Current();
    }

    public static Reply Status(World world, ActionId action, Input input)
    {
        if (!world.Operations.TryGetValue($"{action}/{input.Key}", out var op) || op.Iccid != input.Iccid)
            return Reply.Result("unknown");
        // The first successful poll observes pending and advances the next observation.
        var reply = op.Current();
        if (op.Status == "pending") Operator.Complete(world, op);
        return reply;
    }
}
