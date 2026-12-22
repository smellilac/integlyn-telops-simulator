# SYS-016 inventory fixtures

Follow [stock setup](stock.md) and load Invoke-StockSample. Use a disposable project, fixed loopback port and fresh run per recipe. Keep response variables private. The commands below capture data without printing rows or cursors. Use a single collector during fault tests. When exercising Management let its scheduled reader perform the indicated reads and wait for each indicated complete publication before the next edit, except where edits are grouped. An extra probe can consume a fault.

## Registrations and reset

Load these helpers once in PowerShell. Each Start-StockCase creates a new run. Use the resulting $root and $generation.scopeRevision for registrations. Resetting the same group atomically replaces exactly the listed partitions, locks them in source order and issues a new random revision. Each keeps its own record namespace, generation, cursor key, edit history and fault queue. Identical row IDs are source-qualified. An ordinary reset detaches just that partition. Never mix the remaining old revision with the replacement. No caller supplies a revision. Only admin may reset, edit, expire, inspect status or configure faults. Use 1–31 distinct additional sources with the same subset flag and stay within the HTTP body limit.

```powershell
function Start-StockCase([switch]$Shared, [int]$Offset=0, [int]$PageSize=10) {
    $script:root = "http://127.0.0.1:$env:SIM_PORT/v1/$([guid]::NewGuid().ToString('N'))/stock"
    $script:base = "$root/warehouse/all"
    $start = [datetime]::UtcNow.AddMinutes(-30).ToString('yyyy-MM-ddTHH:mm:ssZ')
    $primary = @{system='Inventory'; reader='collector1'; start=$start; minutes=1; pageSize=$PageSize; attributes=@('service')}
    if ($Shared) {
        $primary.attributes = @()
        $group = @{primary=$primary; contributors=@(
            @{source='crm'; setup=@{system='Crm'; reader='collector2'; start=$start; minutes=1; offset=$Offset; assigned=100; attributes=@('customerRef','service'); services=@('DISABLED')}}
            @{source='operator'; setup=@{system='Operator'; reader='collector1'; start=$start; minutes=1; attributes=@('service')}}
            @{source='billing'; setup=@{system='Billing'; reader='collector2'; start=$start; minutes=1; attributes=@('tariffRef')}}
        )}
        $script:generation = Invoke-StockSample reset-group $group
    } else {
        $script:generation = Invoke-StockSample reset $primary
    }
}
function Add-StockStep($Action,$Cut,$Source='warehouse') {
    $body = @{index=0; action=$Action; expectedCut=$Cut}
    if ($Action -eq 'Replay') { $body.replayVersion = 1 }
    $null = Invoke-StockSample edit $body "$root/$Source/all"
}
function Read-StockDelta($Previous,$Source='warehouse') {
    Invoke-StockSample changes @{cursor=$Previous.throughCursor} "$root/$Source/all"
}
```

In the SYS-016 inventory.py registration pattern use separate slots, source IDs, approved HTTPS endpoints ending in /stock/{source}/all/ under the selected run, matching read grants and fresh policyRevision values. Register together before collection. Use DIRECT, SIM_INVENTORY, scope all, ENTIRE, incremental true, pollSeconds 3, reconcileSeconds 300 and freshnessSeconds 7200. Pin start to the same recent UTC minute for exact repeat runs. Refresh registrations after reset. Only synthetic simulator admin calls use the loopback helper. No admin credential goes to Management.

* **Shared** uses warehouse (collector1, membership), crm (collector2, customerRef), operator (collector1, service) and billing (collector2, tariffRef). CRM service is deliberately secondary. BE-009 filters it out under these grants. Never grant a fact twice.
* **Solo** uses only warehouse (collector1, membership and service). All commands below use Solo unless marked Shared. Default five rows fit one page. No faults unless specified. Capture the baseline with `$s = Invoke-StockSample snapshot` after each Solo start.

## Shared cases 1–5

For each case run the following block independently. For case 4 replace the first command with `Start-StockCase -Shared -Offset 5`.

```powershell
Start-StockCase -Shared
$s = Invoke-StockSample snapshot
$c = Invoke-StockSample snapshot @{} "$root/crm/all"
$o = Invoke-StockSample snapshot @{} "$root/operator/all"
$b = Invoke-StockSample snapshot @{} "$root/billing/all"
```

| Case | Additional commands | Source evidence and BS-003 assertions |
|---|---|---|
| 1 Shared fleet | None | Four complete snapshots, one scope revision, four source IDs. Five distinct members, plan-0/plan-1 split 3/2. |
| 2 CRM transfer | `Add-StockStep Reassign 0 crm; $d = Read-StockDelta $c crm` | Row zero changes customer-0 to transfer-1. Old customer visibility drops from three to two. Retain prior attribution. |
| 3 Secondary disagreement | None | CRM says disabled for all. Operator supplies two enabled, one suspended, one disabled and one unknown. Keep five members and withhold confirmed enabled total. |
| 4 Unmatched CRM | Offset override above | Five CRM keys outside inventory. Zero matches, fleet five. No inferred customer access. |
| 5 CRM withdrawal | `Add-StockStep Withdraw 0 crm; $d = Read-StockDelta $c crm` | One CRM DELETE v1. CRM snapshot now four, warehouse still five. Remove only that attribution and fail closed for unresolved restricted reads. |

## Solo cases 6–12

Start each with `Start-StockCase; $s = Invoke-StockSample snapshot`. Each Replay references the original one-based edit position on the same row. It appends a delivery at a new observation boundary with the original changeId, event time, version and content. It counts against edit limits. It cannot reference another replay. It leaves snapshots and exports at the actual record state. Repeating a read from the same cursor before another edit gives the same interval. Freeze a multi-page interval with its nextPage tokens.

| Case | Commands after baseline | Source evidence and BS-003 assertions |
|---|---|---|
| 6 Valid duplicate | `Add-StockStep Suspend 0; Add-StockStep Replay 1; $d = Read-StockDelta $s; $again = Read-StockDelta $s` | Group both edits before polling. Two equal v1 changes, reportedCount 2, one suspension, one observed enabled. Retrying the interval must not duplicate history. |
| 7 Malformed duplicate | `Add-StockStep Suspend 0; $null = Invoke-StockSample fault @{steps=@('DuplicateChange')}; $d = Read-StockDelta $s` | Two entries, count 1. Reject, retain prior cut and rebaseline. JSON Schema alone cannot verify the count. |
| 8 Older upsert | `Add-StockStep Suspend 0; $a = Read-StockDelta $s; Add-StockStep Reactivate 1; $b = Read-StockDelta $a; Add-StockStep Replay 2; $d = Read-StockDelta $b` | Separate intervals deliver v1, v2, v1. Keep v2 enabled, two observed enabled. For reversed delivery group the first two edits and arm Reverse before reading from $s. |
| 9 Withdrawal fence | Repeat 8 with Withdraw replacing Reactivate | DELETE v2 then old suspended UPSERT v1. Keep four members. No resurrection. |
| 10 Healthy idle | `$a = Read-StockDelta $s; $b = Read-StockDelta $a` | Both complete, empty, zero reported, original cursor and observedAt. Preserve age, checkpoint and dated history. Successful polling must not mark failure. |
| 11 Change after idle | Run 10 then `Add-StockStep Suspend 0; $d = Read-StockDelta $b` | One new v1 change, advanced cursor and observation by one minute. Five members and one observed enabled. |
| 12 Durable replay | Run 9, restart as below, then `$again = Read-StockDelta $b` | Same interval and change after restart. Still four members. |

For 12 preserve PostgreSQL and use the same project and secret files. Substitute your project name for sim001.

```powershell
docker compose -p sim001 -f compose.yaml -f compose.stock.yaml restart api
docker compose -p sim001 -f compose.yaml -f compose.stock.yaml up --wait --no-deps api
```

## 13 Interrupted incremental and clean reconciliation

Use Solo with one row per page. Follow snapshot tokens to completion, then stage two edits together. The final change page returns 503. Preserve the last confirmed publication. Retry the pinned page or expire the cursor and require 410 then a complete fresh snapshot.

```powershell
function Read-StockRows {
    $script:last = Invoke-StockSample snapshot
    while ($true) {
        $last.records
        if ($last.complete) { break }
        $script:last = Invoke-StockSample snapshot @{nextPage=$last.nextPage}
    }
}
Start-StockCase -PageSize 1
$before = Read-StockRows
$s = $last
Add-StockStep Suspend 0
Add-StockStep Withdraw 1
$null = Invoke-StockSample fault @{steps=@('None','MissingFinal')}
$first = Read-StockDelta $s
$next = @{cursor=$s.throughCursor; nextPage=$first.nextPage}
try { $null = Invoke-StockSample changes $next } catch { if ([int]$_.Exception.Response.StatusCode -ne 503) { throw } }
$terminal = Invoke-StockSample changes $next
$recovered = Read-StockRows
Start-StockCase -PageSize 1
Add-StockStep Suspend 0
Add-StockStep Withdraw 1
$clean = Read-StockRows
```

Compare ordered record IDs, versions, ICCIDs and service in recovered and clean, ignoring independent generation tokens. Both have rows 1–4 with one observed enabled. Compare Backend aggregates after recovery with a separate clean registration. For snapshot interruption arm MissingFinal before the scan (it must land on the last page, so precede it with four None steps). Substitute Lost to abort the connection after consuming the step. Use `$null = Invoke-StockSample expire` to revoke old cursors.

For concurrent edits arm `$null = Invoke-StockSample fault @{steps=@('Delay')}`. Start the page request asynchronously with a timeout above five seconds. Poll `(Invoke-StockSample status).remaining` until zero with a deadline. The authorized request has captured its cut and released the database lock. Edit before awaiting the delayed response. Finish the pinned scan and verify the edit in the following interval. For a barrier without timing assumptions pause the client after page one and edit before requesting page two. These controls cover acquisition and delivery only. Backend commit crashes, the idle health correction and live System acceptance remain separate.
