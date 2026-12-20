namespace Simulator;

public record Plan(bool Valid, string[] Customers);

public static class Eligibility
{
    public static Reply Check(World world, Input input) =>
        Reply.Check(world.Cards.TryGetValue(input.Iccid!, out var card)
            && card.CustomerReference == input.CustomerReference && card.Eligible, "NOT_ELIGIBLE");

    public static Reply Tariff(World world, Input input) =>
        Reply.Check(world.Cards.TryGetValue(input.Iccid!, out var card)
            && card.CustomerReference == input.CustomerReference
            && world.Plans.TryGetValue(input.Tariff!, out var plan) && plan.Valid
            && plan.Customers.Contains(input.CustomerReference!)
            && (!card.BasicOnly || input.Tariff == "basic"), "TARIFF_REJECTED");
}
