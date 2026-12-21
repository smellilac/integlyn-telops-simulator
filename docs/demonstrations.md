# SIM-002 demonstrations

Start the [private Compose deployment](simulator.md#start-a-private-deployment)
and define Invoke-SimulatorCall through the closing brace. Its run is demo.
Choose a fresh run in the helper URL for each concurrent audience. All calls
below use POST and role keys. Quiesce that run before replacing it.

```powershell
$catalog = (Invoke-SimulatorCall admin/catalog @{}).catalog
$catalog.datasets
$catalog.scenarios
$setup = @{dataset="demo"; scenario="mixed"}
Invoke-SimulatorCall admin/reset $setup
$view = (Invoke-SimulatorCall admin/evidence @{}).scenario
$view.ready
$r = $view.recipe
$r.expected
for ($i=0; $i -lt $r.iccids.Count; $i++) {
    $op = @{iccid=$r.iccids[$i]; tariff=$r.tariffs[$i]; idempotencyKey="show-$i"}
    Invoke-SimulatorCall operator/activate $op
}
Invoke-SimulatorCall admin/evidence @{} | ConvertTo-Json -Depth 10
Invoke-SimulatorCall admin/reset $setup
```

Catalog works before initialization. Evidence returns 404 for an absent run.
Ready means initialized, including runs with planned outages. Repeat the same
selection to restore its baseline or send {} for the original SIM-001 fixture.
Supply both names exactly. Invalid names return 400 before replacement.
Stop with `docker compose -p sim001 down`.

## Data and recipes

test (20), demo (100) and explore (1,000) include the original 15 cards.
Each represents two synthetic corporations in one installation. Handsets,
fleet trackers and tablets are presentation labels. Basic, plus and expired
legacy use the existing compatibility checks. Active inventory includes
previously synchronized and unsynchronized cards. These opening balances
have no run attempts or effects. Use test for CI and demo for presentations.
Explore increases JSONB rewrite cost on each business call.

The table abbreviates ICCIDs by dropping the leading 890 and padding zeros.
Use the full values from the recipe. A trailing + selects plus, otherwise
use basic. Use demo-a unless indicated. Select the corresponding route from
[the mapping](simulator.md#ai-008-mapping). Run validation reads separately
from activation. Approval examples supply inputs only to externally configured
workflows. The simulator makes no policy decisions.

| Scenario | SIMs | Expected demonstration |
|---|---|---|
| single | 11 | Activate once for one active SIM |
| bulk | 11 29 37 | Activate each for three active SIMs |
| mixed | 11 29+ 37 | Activate each for basic, plus and basic |
| unknown-customer | 11 | CRM customer returns CUSTOMER_NOT_FOUND for demo-missing |
| unknown-sim | 169 | Inventory returns not_found |
| ownership | 52 | CRM ownership returns other_customer |
| ineligible | 45 | Eligibility check returns NOT_ELIGIBLE |
| invalid-tariff | 94+ | Tariff check returns TARIFF_REJECTED |
| partial | 11 102 | First active, second rejected with 422 |
| outage | 11 | 503 once, retry same key for active |
| before | 110 | 504, keyed status not_executed, retry for active |
| lost | 128 | 504, keyed status active, one effect |
| pending | 136 | Activation pending, poll twice for pending then active |
| uncertain | 128 | 504, keyed status unknown until cleared |
| duplicate | 11 | Repeat identical activation for same ID and one effect |
| billing-failure | 144 | Activate, billing returns 503 until cleared |
| billing-recovery | 144 | Activate once, billing returns 503 twice then synchronized |
| manual | 151 | Eligible single input for external manual review |
| automatic | 11 | Eligible single input for external automatic processing |
| conditional | 11 29+ | Eligible mixed input for external conditional review |

## Recovery and inspection

For billing-recovery select that name and reset as above. Execute each
line separately so the two expected HTTP errors are visible.

```powershell
$sim = "8900000000000000144"
$op = @{iccid=$sim; tariff="basic"; idempotencyKey="show-0"}
Invoke-SimulatorCall operator/activate $op
$bill = $op.Clone()
$bill.customerReference = "demo-a"
Invoke-SimulatorCall billing/synchronize $bill
Invoke-SimulatorCall billing/synchronize $bill
Invoke-SimulatorCall billing/synchronize $bill
Invoke-SimulatorCall billing/verify @{customerReference="demo-a"; iccid=$sim}
$report = Invoke-SimulatorCall admin/evidence @{}
$report.counters."Activate/$sim"
$report.counters."Synchronize/$sim"
$report.operations."Synchronize/show-0"
```

Expect one activation attempt, three billing attempts and one effect each.
To customize before billing, replace the rule with
`Invoke-SimulatorCall admin/fault @{action="Synchronize"; target=$sim; mode="Unavailable"; remaining=4}`.
Use $null for persistent or 0 to restore service. For uncertain, clear the
Unknown rule with remaining=0 on ActivationStatus targeting the
recipe ICCID. Reconcile via operator/status using only iccid and the original
idempotencyKey. Evidence never advances pending operations.

Compare scenario.initial and scenario.current cards, billing and fault budgets.
scenario.appliedFaults counts consumed rules by action/mode/target since reset.
The PostgreSQL Events audit retains configuration actions and outcomes across
resets. See [fault semantics](simulator.md#fixture-and-faults-for-sys-012).
Extend Demonstrations.Catalog with a stable name, parallel ICCIDs and tariffs,
expected result and valid SIM-001 rules. Keep published seeds stable because
initial evidence regenerates them. Add a regression test for new sequences.

Reviewed SIM-001 9c5400bf, AI-008 439b4f84 (integrations/simulator.py and
tests/test_simulator.py) and system 28ec4c8e (SYS-006 deployment, BS-001
revision 4, SYS-010 scenarios and SYS-011 transport verification).
Business responses retain the strict adapter fields. No transport or
full-platform setup is required for these standalone demonstrations.
