using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Migrations;

namespace Simulator.Migrations;

[DbContext(typeof(Store))]
[Migration("20261221220000_StockTable")]
public sealed class StockTable : Migration
{
    protected override void Up(MigrationBuilder migrationBuilder) => migrationBuilder.Sql("""
        CREATE TABLE stock (run text, source text, scope text, data jsonb NOT NULL, PRIMARY KEY(run, source, scope));
        """);

    protected override void Down(MigrationBuilder migrationBuilder) => migrationBuilder.Sql("DROP TABLE stock");
}
