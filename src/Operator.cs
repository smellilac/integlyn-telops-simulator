namespace Simulator;

public static class Operator
{
    public static Reply State(World world, string iccid)
    {
        if (!world.Cards.TryGetValue(iccid, out var card)) return Reply.Result("unknown");
        if (card.Status == "pending")
        {
            var pending = world.Operations.Values.Single(o => o.Iccid == iccid && o.Status == "pending");
            Complete(world, pending);
        }
        return Reply.Result(world.Cards[iccid].Status);
    }

    public static bool Accept(World world, Operation op, bool pending)
    {
        if (!world.Cards.TryGetValue(op.Iccid, out var card) || !card.Available
            || card.CustomerReference is null || !card.Eligible) return false;
        if (op.Tariff != null && Eligibility.Tariff(world, new(card.CustomerReference, op.Iccid, op.Tariff))
            .Body.Accepted != true) return false;
        if (pending)
        {
            op.Status = "pending";
            world.Cards[op.Iccid] = card with { Status = "pending" };
        }
        else Complete(world, op);
        return true;
    }

    public static void Complete(World world, Operation op)
    {
        world.Cards[op.Iccid] = world.Cards[op.Iccid] with { Status = "active", Tariff = op.Tariff };
        op.Status = "active";
        world.Counter(ActionId.Activate, op.Iccid).Effects++;
    }
}
