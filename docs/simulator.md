# Customer systems simulator

See [SIM-002 demonstrations](demonstrations.md) for named setups and replay.
See [SIM-003 external sources](sources.md) for intake fixtures and callbacks.
See [SIM-004 inventory](stock.md) for analytical sources and exports.
See [SIM-005 vendor scenarios](vendors.md) for Dataverse and Jira Cloud.

## Start a private deployment

Use Docker Compose with Linux containers. In PowerShell from the checkout,
choose a new private directory outside the repository. Use a user-only ACL.
The helper writes fourteen independent random values there and refuses reuse.
Four are used only by the optional external source overlay and two by the stock overlay.

```powershell
$env:SIM_SECRET_DIR = Join-Path $HOME "sim001-local"
py -3 -I -B scripts/keys.py $env:SIM_SECRET_DIR
$env:SIM_PORT = "5081"
docker compose -p sim001 up --build --wait
$base = "http://127.0.0.1:5081"
Invoke-RestMethod "$base/ready"
function Invoke-SimulatorCall([string]$Route, [hashtable]$Body) {
    $role = $Route.Split('/')[0]
    $key = Get-Content -Raw (Join-Path $env:SIM_SECRET_DIR $role)
    Invoke-RestMethod "$base/v1/demo/$Route" -Method Post -ContentType application/json -Headers @{"X-Api-Key"=$key} -Body ($Body | ConvertTo-Json)
}
Invoke-SimulatorCall admin/reset @{}
$sim = "8900000000000000011"
Invoke-SimulatorCall crm/ownership @{customerReference="demo-a"; iccid=$sim}
Invoke-SimulatorCall admin/fault @{action="Activate"; target=$sim; mode="LostResponse"}
$op = @{iccid=$sim; idempotencyKey="demo-1"}
Invoke-SimulatorCall operator/activate $op
# Expected 504. Reconcile before retrying.
Invoke-SimulatorCall operator/status $op
Invoke-SimulatorCall admin/evidence @{}
```

On Linux use `export SIM_SECRET_DIR="$HOME/sim001-local"`,
`python3 -I -B scripts/keys.py "$SIM_SECRET_DIR"` and `export SIM_PORT=5081`
before the same Compose command. Omit SIM_PORT to allocate a host port and
look it up with `docker compose -p sim001 port api 8080`. Keep the secret
directory and project name for subsequent starts. Use `docker compose -p sim001 down`
to stop and retain data. Separate projects need separate secrets, volumes and ports.
The migration job uses the owner file. PostgreSQL creates the restricted runtime
role at first volume initialization. Changing that password file alone does
not rotate the stored password. Never attach a product database or credentials.

The API binds on the development network and publishes to host loopback only.
GET /health checks liveness, /ready queries the migrated table and
[/openapi/v1.json](http://127.0.0.1:5081/openapi/v1.json) describes all operations.
These three reads are public. Use only a trusted local network for HTTP.
Keep admin credentials out of application profiles. Runs isolate tests within
one trusted deployment. Credentials span runs, so separate trust domains need
separate deployments. Quiesce clients before reset. Reset replaces only that
run including keys and counters. Prior audit events remain in PostgreSQL.

## AI-008 mapping

POST JSON to `/v1/{run}/{group}/{operation}`. Send the group's file value
in X-Api-Key using the existing api-key authentication provider and keyRef.
Send an optional UUID X-Correlation-Id. The service echoes or generates it.
Use printable customer references and tariffs (1–128 characters, no surrounding
spaces), ASCII run and key identifiers of up to 128 letters, digits or `._:-` and
18–22 digit ICCIDs. All keys are opaque and case sensitive. Use the engine's
operation key unmodified. Keep demo keys and real customer identifiers out of logs.
The 16 KiB request limit applies per call.

| Route | Request fields | Successful result |
|---|---|---|
| crm/customer | customerReference | accepted |
| crm/ownership | customerReference, iccid | status owned, other_customer, unverified or not_found |
| inventory/lookup | iccid | status and inventory with customerReference, available, eligible and assigned tariff when present, or not_found |
| eligibility/check or crm/eligibility | customerReference, iccid | accepted, optional code |
| eligibility/tariff | customerReference, iccid, tariff | accepted, optional code |
| operator/state | iccid | status inactive, pending, active or unknown |
| operator/activate | iccid, idempotencyKey, optional tariff | status active or pending and operationId |
| operator/status | iccid, idempotencyKey | status active, pending, not_executed or unknown |
| billing/synchronize | customerReference, iccid, idempotencyKey, optional tariff | status synchronized and operationId |
| billing/status | iccid, idempotencyKey | status synchronized, not_executed or unknown |
| billing/verify | customerReference, iccid | accepted indicates independent presence |
| admin/reset | {} | initialized |
| admin/eligibility | iccid, eligible | updated |
| admin/fault | action, target, mode, optional remaining and delayMs | configured |
| admin/evidence | {} | counters by Action/target and operations by Action/key |

Translate accepted and code into the port's boolean or BusinessAnswer.
The engine resolves a batch default and overrides, then calls per SIM.
It owns approvals, policy, retry limits and orchestration. Before activation
it must check ownership, eligibility and state. Operator.activate receives no
customer. This fixture requires billing to match the active owner and assigned
tariff. No billing call initiates activation.

Errors carry code. Handle 400/413/415 as invalid input, 401 as invalid role,
404 as absent run or SIM for an admin update, 409 as a changed payload on
an existing key and 422 as a cached business rejection. Treat 429 and injected
503 UNAVAILABLE as temporary non-effects. Treat 504, other infrastructure errors,
timeouts and lost connections during writes as uncertain. Failed reads are
technical failures. Poll operator/status with both original identifiers.
A missing or mismatched pair yields unknown, even on an active SIM.
Only not_executed guarantees the prior attempt cannot subsequently commit.
Retry transient non-effects with the original key. A pending activation
advances on a successful keyed poll (reports pending once) or operator/state
(reports active). Replays preserve the external ID. Billing uses a separate
key namespace. Check billing/verify even if the response was lost.

## Fixture and faults for SYS-012

Use one reset per scenario. The following ICCIDs are deterministic.

| ICCID | Synthetic fact or recipe |
|---|---|
| 8900000000000000011, 8900000000000000029, 8900000000000000037 | Eligible demo-a. Activate one or all three. Use basic and plus for mixed tariffs |
| 8900000000000000045 | Ineligible demo-a |
| 8900000000000000052 | Owned by demo-b, basic only |
| 8900000000000000060 | Unverified owner |
| 8900000000000000078, 8900000000000000086 | Already active for demo-a and demo-b respectively |
| 8900000000000000094 | demo-a accepts basic only. legacy is expired for everyone |
| 8900000000000000102 | Reject Activate here while activating the first SIM for partial success |
| 8900000000000000110 | TimeoutBefore on Activate, then reconcile and retry |
| 8900000000000000128 | LostResponse on Activate, then replay identical input |
| 8900000000000000136 | Pending on Activate, then poll |
| 8900000000000000144 | Activate, fail Synchronize with Unavailable, retry billing and verify |
| 8900000000000000151 | Change eligibility after approval or inject temporary read failures |
| 8900000000000000169 | Unknown SIM. Use demo-missing for unknown customer |

Rows with recipes start as eligible demo-a. Configure faults explicitly.
Actions are Customer, Ownership, Inventory, Eligibility, Tariff, State, Activate,
ActivationStatus, Synchronize, BillingStatus and Verify. Target Customer by
customer reference and the others by ICCID. Set remaining to 1–10000 (default
one), null for persistent or zero to clear the matching rule. Replacement is
atomic. Delay requires delayMs of 1–30000. Any mode can delay delivery after
commit. Unavailable and RateLimit apply to any business call. Reject,
TimeoutBefore and LostResponse apply to writes. LostResponse suppresses the
success body with a 504 after commit. Use delayMs above the client timeout for
an actual client disconnect. Pending applies to Activate. Unknown masks State,
ActivationStatus or BillingStatus. Check attempts separately from effects.
Action counts include conflicting requests. Keyed attempts count matching payloads only.
A new run is recommended for each concurrent test.

## Source boundaries

System revision `6c9a3a3e1ef853b9619699187d73ed361391bb69` includes SYS-006 through
SYS-010, docs/business/BS-001 revision 4 (BR20, BR33, BR46, BR48–50),
docs/integrations.md, docs/system-integration.md and tests/e2e/scenarios.tsv.
Published contracts-v1.1.0 owns integration configuration and product transports.
No shared REST type or broker is needed. Automation Engine
`19e1d0751cc7437c9859712c038737dfeaef5bc6` includes AI-006 ports.py and
AI-007 asynchronous processing. This simulator handles only synthetic external
facts. No product adapters, analytics paging, approval channel or messaging are deployed.
