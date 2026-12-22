# SIM-005 vendor scenarios

## Scope and evidence

MIXED. System a3719e75a80499fa83d3545cfa87e6fee3a32c6e carries approved
BS-001 r4, BS-002 r1 and BS-003 r1. SYS-014 defines intake and delivery.
SYS-015 separates analytics. Shared exchange stays at contracts-v1.2.0
(d42d36330d42fca8394cca753aa8c3ab988c343d). This adds component-local HTTP
views of [SIM-003](sources.md). No shared messages change.

Automation main 3f088a02b8df8b69f240ad1c95fcbaf9dd5c89ba includes AI-010
and AI-011. Management e367556 includes BE-009 and BE-010. SYS-016 acceptance
evidence at d65e4bb uses the inventory correction in Simulator f7f0430.
That combination disabled EXTERNAL. SYS-017 still needs a compatible rollout
of registry, policy, submit identity, Automation, Management and UI,
plus actual adapter, monitoring and workflow evidence. Analytics Only keeps
using [SIM-004](stock.md). Automation Only and Full Platform can use these
fixtures independently. No production service is needed to run them.

## Local setup, observation and reset

Use [private keys and loopback port](simulator.md) with the [sources overlay](sources.md).
Call /openapi/v1.json for the route catalog. Every path below is relative to
/v1/{run}/sources/{instance}/. POST reset with the admin X-Api-Key, one site
per profile. For example, use west and east respectively.

```json
{"provider":"Dynamics","objectKind":"order","reader":"reader1","marker":"7",
 "destination":"Direct","writer":"writer1","fixture":"Lifecycle","profile":{}}
```

```json
{"provider":"Jira","objectKind":"issue","reader":"reader2","destination":"Direct",
 "writer":"writer2","marker":"14","fixture":"Lifecycle","profile":{"project":"OPS","projectId":"10",
 "issueType":"Task","transition":"44","target":"Done","columns":{"customfield_8":"customfield_12345"}}}
```

Omit profile for legacy behavior. Omit destination and writer for read-only.
Use dedicated role keys, never production tokens. Use reader for discovery
and retrieval, writer for mutations. Writers may read projection and scope
fields, plus Jira account and transition metadata. Vendor profiles disable
legacy status and callback delivery. Authentication failure returns 401,
wrong binding 403. Use an isolated test transport. Never send requests to
the synthetic origin or follow arbitrary links. Map only the exact synthetic
origin and API path to the same loopback instance, preserving query bytes.
No OAuth, tenant discovery, bearer exchange or external calls.

For **every case** below, POST evidence with {} as admin before and after.
Inspect history, attempts, faults, acceptedWrites and effects. A committed
projection changes the revision, a repeated identical value has zero extra
effects. Source edits and deletions never increment delivery counts. Use
one delivery interface per instance. SIM-003 status and callback retain their
own update ledger. Repeat the same reset to replace history, positions,
counters and queues for this run and instance. Use a fresh Automation scope
or its documented reconciliation process for repeat runs. Source reset
cannot clear a consumer ledger. Reset telecom separately via /v1/{run}/admin/reset.

## Catalog

Both profiles use the setups above unless indicated. Fixture numbers are Jira
immutable decimal IDs or the last twelve zero-padded digits of a Dynamics
GUID such as 00000000-0000-4000-8000-000000000100. Business references are
ACT-n. The default logical clock starts at 2026-01-01T00:00:00Z, configurable
with profile.epoch. Each committed revision advances one minute. Opaque handles
and trace IDs vary per run. Use returned handles verbatim. Keep runs bounded,
as the history, evidence and replayable positions grow until reset.

| ID and purpose | Initial state and expected observation | Fault, effect and recovery |
|---|---|---|
| Lifecycle/100 | One demo-a basic SIM, standard | No fault. Exercise an explicit EXTERNAL automatic rule and compare with manual fallback |
| Lifecycle/101 | Three SIMs, basic/plus/basic, bulk | No fault. Observe actual per-item results via write-back. For partial execution inject a scoped operator Reject on the second SIM before running Automation |
| Lifecycle/102 | Exceptional single | No fault. Configure manual approval in Automation and inspect its decision |
| Lifecycle/103 | Unmapped class | No fault. Check manual fallback |
| Lifecycle/104 | Already active demo-a card ending 078 | No fault. Compare with fresh SIM-001 operator state before execution |
| Lifecycle/105 and 106 | Missing mandatory fields and bad ICCID | No fault. Correct via edit below, then rescan |
| Lifecycle/107 | Same business reference and input as 100, different immutable ID | No fault. Compare distinct source identities with replay of 100 |
| Lifecycle/108 | demo-b, card ending 052, east | No fault. Verify scope filtering and independent site mapping |
| Large | 250 submitted records, IDs 100 through 349 | No fault. Page to completion, repeat incremental read with no changes, edit during scan and reconcile |
| Lifecycle/change | Read 100 then replace it during a scan | Snapshot stays stable. Next delta or overlapping window returns the revision |
| Lifecycle/remove | After durable acceptance omit ticket in edit | Read returns 404. Dataverse delta supplies deleted id, Jira search omits it. Reconcile against consumer evidence |
| Recovery | Five classification records, page size two | Existing Discover Pass then Unavailable. Replay same cursor after 503 |
| Duplicate | Single source record | First discovery returns a continuation. Next page repeats the same ID and completes |
| Retry | Existing three-item input | Direct Unavailable then LostResponse. Read projection before replay |
| Conflict | Existing single input | ConcurrentEdit on Direct. Inspect history and reread before retry |

These are inputs. Approval, classification, durable acceptance, duplicate
policy and partial outcomes are owned by Automation. Use isolated runs
when cases reuse a card. Customer region and provider region are separate
synthetic business attributes. Neither represents physical SIM location.

POST edit as admin for source creation, correction or deletion. Use the
latest evidence revision, zero for creation. Replace the entire ticket.
For Dynamics substitute the canonical lower-case GUID. Jira accepts a new
issueKey in the configured project while retaining the same ID.

```json
{"id":"106","expectedRevision":7,"ticket":{"reference":"ACT-106","title":"Corrected",
 "customerReference":"demo-a","classification":"standard","marker":"14",
 "status":"open","items":[{"iccid":"8900000000000000011","tariff":"basic"}],"expectedCount":1}}
```

## Dataverse v9.2

Follow AI-011 docs/dataverse.md with its synthetic environment and marker 7.
[Change tracking](https://learn.microsoft.com/en-us/power-apps/developer/data-platform/use-change-tracking-synchronize-data-external-systems)
uses GET api/data/v9.2/new_orders?$select=new_orderid with Prefer
odata.maxpagesize=2,odata.track-changes. Follow @odata.nextLink, then retain
@odata.deltaLink. Only tracked parent keys are supported. GET new_orders(GUID)
with optional $select reads current data. GET new_lines with
$filter=_new_order_value eq GUID and $orderby=new_lineid asc uses the same
page size without track-changes. Repeat child scan and parent read as AI-011 does.

Override profile.table and profile.children for entity sets. profile.columns
maps default names to distinct logical names, e.g. {"new_kind":"org_kind"}.
Parent fields include new_orderid, new_stage, new_kind (standard, exceptional
and bulk map to strings 1, 2 and 3), _new_customer_value, new_count,
new_plan (first line), new_cards (inline JSON text), new_reference,
new_enriched, new_region, new_provider and new_providerregion. createdon
and modifiedon are fixed. Children expose new_lineid, _new_order_value,
new_card, new_override and _new_customer_value. Use children for mixed tariffs.
[Conditional PATCH](https://learn.microsoft.com/en-us/power-apps/developer/data-platform/webapi/perform-conditional-operations-using-web-api)
requires exact weak If-Match, returns 204 or 412. Dedicated nullable fields
are new_workflow, new_revision (integer), new_status, new_outcome and
new_results (JSON text). No upsert, generic OData or untracked table scan.

## Jira Cloud REST v3 and the AI-012 development interface

The parallel AI-012 worktree observed on 2026-12-22 uses numeric scope IDs,
option objects, a UTC [myself](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-myself/)
check and expanded transition fields. This is provisional. For its docs/jira.md
example set marker 14 as above and use profile {} for the default mappings.
Map the exact synthetic gateway base including /ex/jira/{cloudId} to the
local instance in test transport. GET rest/api/3/myself returns an active
UTC account per role (readerAccount and writerAccount default to
reader-account-id and writer-account-id). Set profile.epoch relative to the
consumer's UTC test clock and advance the query ceiling beyond edits.

Use [enhanced search](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/)
via POST rest/api/3/search/jql. For example

```json
{"jql":"project in (10) AND issuetype in (11) AND status in (12) AND updated >= \"2026-01-01 00:00\" AND updated < \"2026-01-02 00:00\" ORDER BY updated ASC, key ASC","maxResults":2,"fields":["id"]}
```

Repeat the body with nextPageToken until isLast. Both UTC minute bounds
are optional. Repeat overlapping windows and reconcile immutable IDs.
Also accepts project = OPS with updated and key or id ordering.
No index delay, cross-project
moves, general JQL, comments, ADF, Data Center or native issue creation.
[Issue operations](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/)
use rest/api/3/issue/{idOrKey}. GET with optional fields returns id, key
and selected fields. Omitted fields selects all simulated fields, including
in search. Standard fields are project, issuetype, summary, status, created,
updated. Defaults are ACT, Task, projectId 10, issueTypeId 11, statusId 12
and targetId 13. customfield_1 through customfield_13 are marker option,
classification option (101 standard, 102 exceptional, 103 bulk, 999 unknown),
customer, lines as JSON text, count, tariff, filter option (filterId 17),
result text, reference, customer region, provider, provider region and single ICCID.
Override each via profile.columns. PUT {"fields":{"customfield_12345":"partial"}}
uses the example mapping. GET /transitions?expand=transitions.fields lists
the available transition with set permission on the result field
(default 20 to Done). POST /transitions with {"transition":{"id":"44"}}
and optional fields applies it once. Invalid edits return 400. Success
returns 204. No conditional ETag guarantee. Reread after ambiguity.

## Fault recipes and verification

For each mode below start either Lifecycle profile, no prior effects.
POST fault as admin, for example
`{"operation":"Discover","steps":[{"mode":"Pass"},{"mode":"Unavailable"}]}`.
Use Discover for search and child pages, Get for individual reads and
Direct for mutations. Each step runs once by default, remaining null
persists. Replace with steps [] to recover. Reset as above after each case.

| Mode | External behavior and recovery |
|---|---|
| Unauthorized, Forbidden | Simulate expired/rejected credentials (401) or denied rights (403). No mutation. Retry with authorized test identity |
| RateLimit | 429 with Retry-After 3 seconds. No mutation. Advance consumer test clock |
| ServerError, Unavailable, TimeoutBefore | 500, 503, 504 before mutation. Replay unchanged input |
| Malformed | Get or Discover returns truncated JSON. Keep last good cursor |
| Expire | Discover with valid token invalidates it. Restart after 410 Dynamics or 400 Jira |
| Duplicate | Discover on second page overlaps one record. Replay with a consumed step to resume |
| Empty, Reverse | Discover empty page with continuation or reverse snapshot order. Follow link or reconcile fresh |
| ConcurrentEdit | Direct commits customer edit only, returns 412 Dynamics or 409 Jira. Reread |
| LostResponse | Direct commits then returns synthetic 504. Reconcile current fields before retry. Use delayMs on a step for a bounded client deadline test |
| Reject | Direct returns synthetic 422 without mutation. Correct input and retry |

Run `py -3 -I -B scripts/check.py` for local unit and Docker HTTP coverage.
For optional AI-011 verification, use a trusted checkout at the pinned SHA,
Python 3.14 with AI dependencies and Docker Desktop. Run
`python -I -B scripts/ai011.py C:/Users/dmitrii/Projects/integlyn-telops-ai`.
It creates and removes a disposable stack and uses the real Client and
reader with local transport, synthetic token and stub budget. Windows
disables the unused POSIX file provider in that process. This excludes
Entra, leases, delivery queue and policy. For AI-012 repeat the Jira calls
above with its test transport when available. For SYS-017 compare source
evidence with immutable intake, policy, per-item execution, delivery and
Management records before and after interruption. Never infer adapter
acceptance from fixture effects.
