# SIM-003 external sources

The pins below describe SIM-003 at delivery. See [SIM-005](vendors.md) for
contracts-v1.2.0, AI-011 and the optional vendor API profiles.

## Scope and pins

MIXED. System main 427fb7916cda7103da89a4850583a78a8c9aa5b9, docs/business
BS-002 revision 1 BR01–10, AC01–10 and BS-001 revision 4 (especially BR01–07,
15, 29, 46–50 and 61) govern these inputs. See docs/external-request-intake.md
there for SYS-014. GitHub Releases on 2026-12-21 lists contracts-v1.1.0 as
latest. The EXTERNAL extension planned for 1.2.0 is unpublished. No protobuf
dependency or change to SYS-004 integration categories. SYS-012 can compare
operation ledgers. SYS-013 environments should use separate projects and secrets.
SIM-001 and SIM-002 still own operational fixtures.

AI main 1c98fe90dde53e50b991dcff68e49367368ee339 includes AI-006/007/008/009.
Use the AI business/sim_activation/request.py document shape. BS-002 supersedes
AI-009's manual-only recommendation. AI-010 must still publish the authenticated
push/receipt contract and qualify binding, policy, replay, immutable snapshots,
live checks, delivery recovery and both transports. No outbound traffic here.
AI-011 Dataverse and AI-012 Jira Cloud need adapter-specific field, query,
permission, cursor and conditional-write qualification. These are synthetic
case, issue and gateway fixtures with one common simulator API.

## Private setup

Generate a fresh secret directory as in [the runbook](simulator.md). Use
`docker compose -p intake -f compose.yaml -f compose.sources.yaml up --build --wait`.
The overlay mounts reader1, reader2, writer1 and writer2. Base Compose still
works without them. Never rotate existing database secrets by replacing the
directory. POST JSON under `/v1/{run}/sources/{instance}/` with X-Api-Key and
optional UUID X-Correlation-Id. Use simple ASCII IDs. See /openapi/v1.json.
Admin manages fixtures, faults, observations and resets. Assign one reader
and optionally one writer per instance. Roles may span runs and sites.
401 means missing or wrong role, 403 a different binding or delivery mode.
Use synthetic data only. Keep keys, tokens and real reports out of all fields.

Admin reset example

```json
{"provider":"Dynamics","objectKind":"case","reader":"reader1","marker":"submitted",
 "destination":"Callback","writer":"writer1","fixture":"Retry",
 "mapping":{"PARTIALLY_SUCCEEDED":"review","RUNNING":"busy"}}
```

Choose Dynamics, Jira or Gateway, with one stable kind per instance. Reset
the same instance with its registration to replay. Empty initializes no
records. ReadOnly defaults to no writer. Direct enables status, Callback
enables callback. Mapping uses outcome when final, status otherwise, with
identity fallback. Stop clients before reset and discard checkpoints.
Migration 20261221100000 adds sources keyed by run and instance. Each
transaction locks one JSONB document. History, cursors, queues and evidence
grow until reset. Use small bounded test runs. Activation reset is independent.

## Operations

* Admin edit takes id, expectedRevision (zero creates) and a replacement ticket.
  Omit ticket for deletion. Supply the tombstone revision to reopen. Example
  `{"id":"ACT-100","expectedRevision":0,"ticket":{"reference":"ABC-1","title":"Connect","reporter":"demo","customerReference":"demo-a","classification":"standard","marker":"draft","status":"open","expectedCount":1,"items":[{"iccid":"8900000000000000011","tariff":"basic"}]}}`.
  Reference and reporter are mutable metadata. Only instance, kind and id
  identify an occurrence. Edits preserve prior workflow projection metadata.
* Reader get and gateway take `{"id":"ACT-100"}`. Get returns current data
  or 404. Gateway requires the configured marker, complete membership,
  printable customer and optional tariffs, 1–100 unique normalized Luhn
  ICCIDs. enrichedCustomer overrides customerReference with gateway provenance.
  Invalid input returns 409 or 422. The gateway envelope includes source,
  objectKind, record with revision and provenance, deliveryId, customerOrigin
  and request. Standard request equals
  `{"customerReference":"demo-a","tariff":null,"iccids":["8900000000000000011"],"tariffOverrides":[{"iccid":"8900000000000000011","tariff":"basic"}]}`.
  Generate again for another attempt. Generation alone proves no delivery.
* Admin receipt records a synthetic observation by deliveryId, httpStatus,
  acknowledged and optional returned workflowId. Evidence retains caller
  correlation and observation time. Acknowledgment alone proves neither
  durable acceptance nor activation. Verify both with Engine evidence.
* Reader discover takes `{"since":0,"size":2,"marker":"submitted"}`.
  Repeat all parameters plus returned continuation until complete, even on
  empty pages. Size 1–100. The first page freezes the upper revision.
  Returns latest version per changed ID above since in ascending revision
  order. Commit checkpoint only on completion for that filter. Omit marker
  for reconciliation including withdrawals and tombstones. Restart from zero
  on 410. Use `{"parent":"ACT-100","revision":1,"size":1}` for child pages.
  Re-read parent on conflict. Compare expectedCount before submission.
* Writer status or callback takes e.g.
  `{"id":"ACT-100","expectedRevision":1,"workflowId":"wf1","updateId":"u1","sequence":1,"status":"COMPLETED","outcome":"PARTIALLY_SUCCEEDED","itemOutcomes":{"8900000000000000011":"FAILED","8900000000000000029":"SUCCEEDED","8900000000000000037":"SUCCEEDED"}}`.
  RUNNING, AWAITING_APPROVAL, RECONCILING and ATTENTION_REQUIRED omit outcomes.
  COMPLETED requires SUCCEEDED, PARTIALLY_SUCCEEDED, REJECTED or FAILED.
  Item labels are provider data. Identical workflow sequence replays acknowledge
  prior application without rewriting. Inspect current mapped values even on
  duplicate. Stale, divergent or conditional conflicts return 409. Invalid
  updates return 422. No automatic retry. Admin evidence {} exposes attempts,
  acceptedWrites, effects and history including selfGenerated revisions.
* Admin fault replaces a FIFO for Get, Discover, Gateway, Direct or Callback.
  Example `{"operation":"Discover","steps":[{"mode":"Pass"},{"mode":"RateLimit","remaining":2,"delayMs":50}]}`.
  Empty array clears, null remaining persists, default one. Delay up to 30000 ms
  after commit. Common modes include Pass, TimeoutBefore, Unavailable,
  RateLimit, Unauthorized and Forbidden. Get/Discover support Malformed.
  Discover supports Duplicate, Empty, Reverse (start), Expire (continuation).
  Writes support ConcurrentEdit, Reject and LostResponse (504 after apply).

## Replay matrix

For every row initialize a fresh run with admin/reset {} for operational data,
then admin source reset with the named fixture, Dynamics case and reader1
unless specified. Use marker submitted, no faults unless listed. For writes
use writer1. Inspect admin source evidence and separate activation counters.
Repeat source reset for cleanup. Engine columns are expectations for future tests.

| Fixture | Input and sequence | Simulator evidence | Expected Engine check |
|---|---|---|---|
| Standard | Gateway order, gateway ACT-100 | Single request above | Check live owner, eligibility and tariff before execution |
| Bulk | gateway ACT-100 | Three items basic/plus/basic | One batch |
| Classification | Same service reads ACT-100 through 104 | standard, exceptional, bulk two and three, unmapped | Configure automatic, manual, conditional above two, unresolved manual |
| Duplicate | Two Jira issue sites, discover then gateway twice | First page repeats ID, distinct deliveries | One workflow per site across routes |
| Modification | Edit tariff before intake, generate, record receipt, edit again, delete and reopen | Compare history to delivery revision | Preserve accepted snapshot |
| Recovery | discover size 2, retry second page | Pass then 503 then resume | No skipped work |
| Successful | Direct status with completion example | One mapped projection | Preserve partial result |
| Retry | Callback completion three times, restart after second | 503, lost 504, duplicate and one effect | Reconcile without repeated operations |
| Conflict | Direct completion at revision 1 | ConcurrentEdit, 409 and customer-edit | Hold ambiguous update |
| Invalid | Try reader2, then reader1 on ACT-101 through 104 | 403, missing child, unmapped, incomplete, missing references | Deny unauthorized, reject incomplete, require approval for unknown, live checks for missing references |

For AC01 correct ACT-101 with the Bulk ticket at revision 2. For AC04 set
enrichedCustomer to demo-a and use 8900000000000000060, then inject Eligibility
Unavailable separately. Verify that enrichment never substitutes for live checks.
