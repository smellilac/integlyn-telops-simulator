using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.EntityFrameworkCore.Migrations;

namespace Simulator.Migrations;

[DbContext(typeof(Store))]
[Migration("20261221100000_Sources")]
public sealed class Sources : Migration
{
    protected override void Up(MigrationBuilder migrationBuilder) => migrationBuilder.Sql("""
        CREATE TABLE sources (run text, instance text, data jsonb NOT NULL, PRIMARY KEY(run, instance));
        """);

    protected override void Down(MigrationBuilder migrationBuilder) => migrationBuilder.Sql("DROP TABLE sources");
}
