namespace Simulator;

public record Card(string? CustomerReference, bool Eligible = true, string Status = "inactive",
    string? Tariff = null, bool BasicOnly = false)
{
    public bool Available => Status == "inactive";
}

public static class Inventory
{
    public static Reply Lookup(World world, string iccid) =>
        world.Cards.TryGetValue(iccid, out var card)
            ? new(200, new(card.Status, Inventory: card))
            : Reply.Result("not_found");
}
