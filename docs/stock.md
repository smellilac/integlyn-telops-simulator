# SIM-004 inventory sources

BS-003 revision 1 AC01–06 and SYS-015 define the downstream oracles. BS-001 rev 4 and BS-002 rev 1 retain their independent operational APIs. Use in Analytics Only or Full Platform. No operational calls, consumer checkpoints, scheduling, authority resolution or reporting happen here. Live BE-009 and System integration remain pending.

Follow [local startup](simulator.md), provisioning two additional distinct random alphanumeric secret files collector1 and collector2 like the admin file. Add `-f compose.stock.yaml` after `-f compose.yaml` on Compose commands. Keep secrets outside the checkout. Use a private test host and TLS beyond loopback. Keep keys, rows and tokens out of logs. See [SYS-004 example](analytical-source.json) for the read grant reference. The adapter name is illustrative.

## Contract verification

From repo root with authenticated gh and the pinned SDK run

```powershell
gh release download contracts-v1.2.0 --repo smellilac/integlyn-telops --dir artifacts/contracts
uv run --with jsonschema==4.25.1 scripts/stock_contracts.py
```

The check uses contracts.lock.json and verifies the archive, detached and embedded manifest, System commit and generated exchange examples with offline schema resolution. No runtime System dependency. The release inventory.schema.json definitions snapshot, changes, manifest and payload specify exact JSON responses alongside /openapi/v1.json. A batch policy has incremental false and no HTTP credential. Its authorized exporter obtains the files separately.

## Requests

All operations POST JSON to /v1/{run}/stock/{source}/{scope}/{operation}. Use unique lower-case SYS-004 IDs for each source and scope. One gateway serves multiple contributors by exposing one such partition per contributor with its original sourceId. Configure each independently, including its reader. No cross-partition join. Restrict a reader to its assigned partitions. Use different run namespaces for independent tests and never combine generations across runs.

```powershell
$base = "http://127.0.0.1:$env:SIM_PORT/v1/demo/stock/warehouse/all"
function Invoke-StockSample($Operation, $Body = @{}, $Partition = $base) {
    $role = if ($Operation -in 'reset','reset-group','status','edit','fault','expire') { 'admin' } elseif ($Partition -match '/stock/(crm|billing)/') { 'collector2' } else { 'collector1' }
    $key = (Get-Content -Raw (Join-Path $env:SIM_SECRET_DIR $role)).Trim()
    Invoke-RestMethod -Method Post -Uri "$Partition/$Operation" -Headers @{'X-Api-Key'=$key} -ContentType application/json -Body ($Body | ConvertTo-Json -Depth 6)
}
$seed = @{system='Inventory'; reader='collector1'; pageSize=3}
$generation = Invoke-StockSample reset $seed
$capabilities = Invoke-StockSample capabilities
$p = Invoke-StockSample snapshot
$edit = Invoke-StockSample edit @{index=4; action='Activate'; expectedCut=0}
$q = Invoke-StockSample snapshot @{nextPage=$p.nextPage}
$d = Invoke-StockSample changes @{cursor=$q.throughCursor}
$batch = Invoke-StockSample export
$payload = [Convert]::FromBase64String($batch.payload)
```

For changes repeat the original cursor with each nextPage until complete. Use throughCursor only after verified completion. Page numbers start at 1. reportedCount covers the cut or interval. Count actual array entries independently. A 410 requires a new snapshot. Admin expire rotates the token epoch. Reset replaces this partition including history and faults, rotating scopeRevision and cursor key. Update downstream policy revision on reset. Use edit with current expectedCut for concurrent writes (409 on stale cut or invalid membership). History is limited to 10,000 edits per reset. Replay uses the original seed and ordered edits in PostgreSQL stock keyed by run, source and scope. Preserve the DB volume on restart. Keep simulator versions fixed during replay.

Reset accepts Inventory, Crm, Operator, Connectivity, Billing, Gateway or Export. Export only supports complete batch reads. Others offer snapshots, optional incremental and equivalent exports. Use size 0–50000 (default 5), offset for ICCID overlap, pageSize 1–1000, subset for AUTHORIZED_SUBSET, incremental false for snapshot only. Vary customers, operators, providers, tariffs, regions and equipmentKinds (1–100 distinct buckets each), services (repeating ENABLED, SUSPENDED, DISABLED, UNKNOWN list), variant (bucket shift), assigned and coverage (0–100 deterministic percentage patterns over 100 rows), attributes (allowlist from capabilities, [] for identity only). Start is UTC, minutes controls observation spacing, ageDays shifts receipt history. Business events precede observation by 30 seconds. Geography is synthetic assigned service only. Enable only with permission. Profile demo-v1 maps metadata[].equipment (name equipment, value string model-0 through model-99, maximum 100 categories) from inventory authority for restricted synthetic equipment grouping inside the granted scope.

## Acceptance recipes

Use the [SYS-016 commands](stock-recovery.md) for shared identity, disagreement and recovery. Independent resets always produce distinct revisions. DuplicateChange and Conflict intentionally violate interval integrity.

Start every row with the sample reset, applying overrides to a fresh seed. Use Invoke-StockSample with the named operation. S means snapshot to completion, D means changes from S, B means export. For edits use the given index and successive expectedCut values from zero. For fault names call `Invoke-StockSample fault @{steps=@('None','MissingFinal')}` substituting the listed sequence. Steps persist across restart, consume one per authorized data call and clear with an empty list. No fault unless listed.

| Scenario | Inputs and execution | Expected evidence and BS-003 oracle |
|---|---|---|
| Fleet | S | Five distinct ICCIDs across two providers (3/2), two observed enabled. Unknown service prevents a confirmed active total throughout these recipes until resolved |
| Shared identity | S plus Crm S on another source with attributes customerRef, assignment | Five matched keys, still five members. Offset 5 makes all enrichment unmatched and adds zero |
| Allocation | S | Assigned indices 0,1,3. Two confirmed unassigned. Removing assignment yields missing evidence |
| Offline | S | Enabled online and enabled offline both active. One suspended, one disabled and one unknown. Two observed active, incomplete service evidence |
| Dimensions | S | customer-0 has one, customer-1 two, two unassigned. Plan, operator and region buckets each split 3/2 |
| Transfer | S, Reassign then Tariff on 0, D | Five members at cuts 0,1,2. transfer-1 replaces customer-0 then renewal-2 replaces plan-0. Earlier attribution unchanged |
| Disagreement | S plus Billing S with variant 1 and attributes tariffRef. Repeat with Operator and service | Secondary disagreement never adds stock. Contradictory authoritative evidence leaves affected facts unresolved. Missing authoritative fields remain unknown |
| Empty | size 0, S and B | Complete zero, withdraw only this membership scope |
| Gap | None, MissingFinal then S, retry final page | 503 leaves previous complete cut intact. Retry confirms five. Also try DuplicatePage, Boundary or InvalidRecord on page two |
| Replay | S then Suspend and Reactivate on 0, D with Reverse then repeat with DuplicateChange or Conflict | Five members throughout, observed enabled 2→1→2. No regression or double counting. Divergent version requires reconciliation |
| Expiry | S, expire, D, S | 410, rebaseline five. Reset also fences old nextPage |
| Scheduled | Export system, B twice | Write exact decoded payload bytes then publish manifest JSON last. Five rows once, identical import ID and digest |
| Quarantine | B then repeat B with Reuse, Corrupt, Partial, Count or MissingManifest | Reject changed identity content, bad digest, truncation or wrong total. Ignore unfinished transfer |
| Recovery | Outage, None then S, restart api and retry S | 503 then same five after recovery. Also try Throttle, Timeout, Lost, Malformed or InvalidToken |
| Aging | ageDays 90, S, Add at 5 then Assign, Activate, Suspend, Reactivate, Deactivate, Retire, Withdraw at 5, D and S | Stock 5 then 6 through retirement then 5. Observed enabled 2,2,2,3,2,3,2,2,2. DELETE withdraws contribution only. Provider and Geography edits move dimensions. Stale returns preceding cut |
| Parity | Inventory S, Gateway S and Export B on separate sources with same seed | Same five observations and totals after independent ingestion. Use identical edits for later cuts |

Use pageSize 1000 and size 50000 for a larger scan. Each index allows 64 edits per reset to bound lifecycle replay. Verify source, scope, revision, coverage, freshness, contiguous pages and import integrity before accepting any result. Faults deliberately violate selected invariants. No real subscriber data is required.
