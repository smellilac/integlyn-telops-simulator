namespace Simulator;

public static class BillingSystem
{
    public static bool Synchronize(World world, Operation op)
    {
        if (!world.Cards.TryGetValue(op.Iccid, out var card) || card.Status != "active"
            || card.CustomerReference != op.CustomerReference || card.Tariff != op.Tariff) return false;
        if (world.Billing.TryAdd(op.Iccid, op.CustomerReference!))
            world.Counter(ActionId.Synchronize, op.Iccid).Effects++;
        op.Status = "synchronized";
        return true;
    }

    public static Reply Verify(World world, Input input) =>
        Reply.Check(world.Billing.GetValueOrDefault(input.Iccid!) == input.CustomerReference, "NOT_SYNCHRONIZED");
}
