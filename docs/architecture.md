# Simulator responsibility

The simulator supports development and testing of TelOps integrations with
controlled inputs and reproducible scenarios. Behavior that represents an
external interface should trace to an approved contract or an explicit
simulation assumption. Preserve scenario determinism by controlling time,
randomness, and external dependencies where they affect the results.

Keep scenario configuration, generated records, and execution evidence distinct.
Use synthetic records and isolated destinations. Production authorization,
customer policy, source operational records, and execution in production systems
belong to their owning components.

SIM-000 defines engineering controls. The application structure and runtime
interfaces will be established by the application tasks.
