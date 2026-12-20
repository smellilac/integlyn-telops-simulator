namespace Simulator;

public static class Crm
{
    public static Reply Ownership(World world, Input input) =>
        Reply.Result(!world.Cards.TryGetValue(input.Iccid!, out var card) ? "not_found"
            : card.CustomerReference is null ? "unverified"
            : card.CustomerReference == input.CustomerReference ? "owned" : "other_customer");
}
