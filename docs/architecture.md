# Simulator responsibility

See [Russian management UI](management.md) for private Chromium administration,
source and inventory boundaries, startup and System launcher integration.

The simulator supports development and testing of TelOps integrations with
controlled inputs and reproducible scenarios. Behavior that represents an
external interface should trace to an approved contract or an explicit
simulation assumption. Preserve scenario determinism by controlling time,
randomness, and external dependencies where they affect the results.

Keep scenario configuration, generated records, and execution evidence distinct.
Use synthetic records and isolated destinations. Production authorization,
customer policy, source operational records, and execution in production systems
belong to their owning components.

SIM-001 serves CRM, inventory, eligibility, operator and billing through one
ASP.NET Core service. Each module acts on a synthetic World. The HTTP boundary
validates inputs and checks role credentials. Store serializes each run with a
PostgreSQL row lock. Its JSONB snapshot includes fixtures, keyed operations,
fault budgets, billing facts and counters. The ledger binds each key to its
original payload within a run and operation. Effects and an append-only event
commit together before delaying or withholding a successful response.

This trades within-run throughput for reproducibility. Use separate runs for
parallel suites. The snapshot grows with the number of keys until reset.
Audit events survive resets. Keep disposable databases separate from product
data. See [the runbook](simulator.md) for boundaries and integration mappings.
