# Server Scan — architecture (arc42)

Follows the [arc42](https://arc42.org) template. Written 2026-08-30
against commit `e570fa8`.

**How this relates to the other documents.** This is the structured
overview: what the system is for, what constrains it, how it is put
together, and what is risky about it. It deliberately does **not**
restate the detail that already lives elsewhere, because a second copy
of a technical explanation is a second copy to keep true:

| For | Read |
|---|---|
| Why a decision was made | `docs/adr/` — records 0001 to 0048, cited throughout below |
| How a subsystem actually works | `docs/architecture.md` |
| Verified Cisco implementation facts | `docs/cisco-collectors.md` |
| Working in this repo | `CLAUDE.md` |
| Air-gapped mirroring | `docs/air-gap.md` |
| A picture of the runtime, and one per collector | the in-app **Architecture** page (`/architecture`), or open `frontend/public/architecture/*.html` directly — sources are `docs/diagrams/*.json`, regenerated with the archify skill. The eight diagrams (full flow, six collectors, `nodes-status`) are listed under "Diagrams" in §5 |

Sections 4–8 therefore read as maps with pointers, not as prose
duplicates. Where this document is the only place a fact is written
down, it says so.

---

## 1. Introduction and Goals

An **inventory of record for a heterogeneous, air-gapped bare-metal
fleet**: what servers exist, where they are, what manages them, how they
are classified, and how healthy they are.

The platform does not configure, provision or control hardware. It reads
from vendor management systems and BMCs, normalises what they report
into one vendor-neutral shape, and makes that queryable, classifiable and
alertable.

### Top three quality goals

| Priority | Goal | Why it dominates |
|---|---|---|
| 1 | **Correctness of reported state** | An inventory that is confidently wrong is worse than one that admits it does not know. This drives the `None`-means-unread contract, `parse_site_code` returning `None` rather than guessing, and recording classification conflicts instead of resolving them by luck. |
| 2 | **Scale to the real estate: ~2,500 servers today, at most 5,000 within one to two years** | The operator's figure (corrected 2026-09-14; the earlier 5k→10k was an overestimate). The API is verified far beyond it, against genuine 10k and 50k datasets (ADR-0007), so the headroom is measured rather than assumed. The real figure is what decides the UI's design (ADR-0033: the fleet is filtered in the browser); the headroom decides the API's (keyset pagination, projections, caching). |
| 3 | **Operability in an air-gapped site** | No internet at runtime *or* build time. Decides dependency choices, image bases, and how configuration reaches a deployment. |

### Stakeholders

| Role | Cares about |
|---|---|
| Infrastructure/platform operator | Is the inventory complete and current; which servers are unhealthy; can I find a machine by serial or MAC |
| Datacenter engineer | Per-server hardware detail, BMC address, fabric connectivity |
| Platform team (rule/policy author) | Classification rules and health policies behave predictably, and a change can be previewed before it lands |
| This repo's maintainers | Adding a vendor is "write a provider", not "change the core" |

---

## 2. Architecture Constraints

These are given, not chosen. Several architectural decisions only make
sense against them.

| Constraint | Consequence |
|---|---|
| **Air-gapped deployment.** No internet at runtime, and dependencies come from a local mirror. | `requirements.txt`/`pylock.toml` are generated exports (`docs/air-gap.md`); dependency versions are pinned to *what the mirror carries*, not to the newest release (`ucsmsdk==0.9.18`, `ucscsdk==0.9.0.8`). A 57.6 MB SDK is a real cost, which is why the Intersight collector does not use one (ADR-0017). |
| **~2,500 servers today, at most 5,000 in one to two years; the API verified at 10,000 and 50,000.** | Keyset pagination and lean projections on the API, cache-aside Redis, collector designs judged on requests-per-fleet rather than per-server — and, because the real fleet fits in a browser tab, an inventory UI that loads it once and filters locally (ADR-0033). |
| **OpenShift/Kubernetes as the runtime.** | Helm chart; UBI9 base images; `Route` rather than `Ingress`; collectors are `CronJob`s. |
| **Python ≥3.12** (ADR-0015). | The compatibility floor for the target platform's available interpreter. |
| **Everything configurable must be configurable without a rebuild.** | Reinforced by ADR-0018: pushing a new image through an air-gapped mirror to rename a site is not acceptable, so the site list is configuration. |
| **The user is the sole visible contributor**, Conventional Commits. | CI derives published image versions from commit messages (ADR-0010). |

---

## 3. Context and Scope

### Business context

```
   Cisco UCS Central ─┐                                    ┌─ Operator (browser)
   Cisco Intersight ──┤                                    │
   Dell OpenManage ───┼──▶  Server Scan                ────┤
   HPE OneView ───────┤         (this system)              └─ Prometheus (scrape)
   Standalone BMCs ───┤
   (Redfish)          │
   kubevirt-redfish ──┘
   (OpenShift Virtualization VMs)
```

| External | Direction | Exchanged |
|---|---|---|
| Cisco UCS Central + each domain's UCS Manager | in | Registered domains, service profiles, per-server inventory (XML API, `ucscsdk`/`ucsmsdk`) |
| Cisco Intersight (on-prem appliance) | in | Fleet inventory over an OData REST API, HTTP-Signature signed |
| Dell OpenManage Enterprise + each server's iDRAC | in | Names, deployment templates and iDRAC addresses from the appliance; measured hardware from each BMC over Redfish (ADR-0020) |
| HPE OneView (one appliance) | in | Server profiles and complete per-server hardware over its REST API. The **only** HPE source — no iLO/Redfish pass at any generation (ADR-0022) |
| Standalone BMCs | in | Per-server inventory over DMTF Redfish |
| kubevirt-redfish (one facade per cluster) | in | OpenShift Virtualization VMs as Redfish ComputerSystems, HTTP Basic, one listing then per-VM reads (ADR-0058) |
| BCS (internal REST backend in front of the Cisco ACI controllers) | in | A MAC's leaf and port (`/leaf_port_by_mac` for a switch-port MAC, `/mac_location` for a NIC's own), and that port's AEP, policy, static bindings and neighbours, for the weekly ACI job only; the two lookups are rate-limited per account per BCS pod (ADR-0073) |
| Operator's warranty collection (`MongoDB-Nitur.warranty-excel-new`, possibly another cluster) | in | `Serial` and `Warranty` (end date) per server, read-only (ADR-0070) |
| Operator | in/out | React admin UI over the REST API |
| Prometheus | out | `/metrics` |

**Explicitly out of scope:** provisioning, firmware management, power
control, and any *write* to a vendor manager. Every collector is
read-only, and that is a safety property rather than a missing feature.

### Technical context

- **Inbound:** HTTPS to the FastAPI backend (`/api/v1/...`), plus
  unversioned `/health/live`, `/health/ready`, `/metrics` — unversioned
  on purpose, since the orchestrator consumes them and they must not move
  if `/api/v1` becomes `/api/v2`.
- **Outbound:** MongoDB (source of truth), Redis (cache), and vendor APIs
  — from collector pods for collection, and since ADR-0032 from the API
  pod for two purposes: `POST /servers/available`'s per-candidate live
  recheck and, since ADR-0064, the admin's one-server `POST /servers/{id}/refresh`
  (both `get_one()`, a single-object read, never a bulk one). The operator's
  warranty collection, read-only, from the API pod ("Fetch now"), the
  collectors (a server they create) and the monthly sync (ADR-0070).
  BCS and each Dell iDRAC from the weekly ACI job's pod, and from the API pod only with the opt-in live recheck (ADR-0073).
- **A collector never talks to the API, and the API reaches a vendor only
  through `ServerInventoryProvider.get_one()` on those two endpoints.**
  MongoDB is otherwise the only thing connecting them. This is the single
  most load-bearing structural fact about the system, and ADR-0032
  (extended by ADR-0064) is its deliberate, bounded exception.

---

## 4. Solution Strategy

| Goal | Approach |
|---|---|
| Add a vendor without touching the core | A `ServerInventoryProvider` port producing a vendor-neutral `ProviderServer`. A new vendor is a new `infrastructure/providers/<vendor>` module plus a `CronJob`. Nothing in the API, either engine, or the frontend changes. |
| Keep collection and serving independent | Separate processes with MongoDB between them. A collector failure degrades freshness, never availability. |
| Make classification and health *declarative* | Two engines over persisted rules/policies, editable in the UI, with deterministic resolution and preview-before-save. |
| Never let user input become an attack | No user regex ever reaches MongoDB; regex runs in Python under a timeout; search is anchored, escaped prefix matching; no `eval`/`exec` anywhere in the policy grammar. |
| Prove scale rather than assume it | Seed and load-test against genuine 10k/50k datasets (ADR-0007). |
| Exercise the real pipeline before real hardware exists | The fake generator implements the *same* provider port, so ingestion is exercised end to end by dev data exactly as by a collector. |

---

## 5. Building Block View

### Level 1 — the deployable units

| Block | Responsibility |
|---|---|
| **Backend API** (`backend/app`) | Serves the REST API; owns classification, health evaluation, search, pagination, caching. Contacts a vendor only for `POST /servers/available`'s live recheck and `POST /servers/{id}/refresh` (ADR-0032, 0064). |
| **Collectors** (`tools/run_collector.py` + a provider) | One process per manager type, on a schedule. Reads a vendor, normalises, ingests. Never serves traffic. |
| **nodes-status jobs** (`tools/collect_openshift.py`, chart `deploy/helm/nodes-status`) | Two per cluster at most, on a schedule. Run *inside* each OpenShift cluster, not beside the API, and deployed from their own chart. Read that cluster's own Kubernetes API and write only `Server.openshift`. Never contact a vendor, never serve traffic, never use `IngestService`. |
| **Prune tool** (`tools/prune_servers.py`) | Helm CronJob `collectors.prune`, off and report-only by default (or run by hand). Deletes servers no manager has listed for `INVENTORY_PRUNE_AFTER_SECONDS` (`listed_at`), dry-run unless `--apply`, guarded by a per-manager clean-run check and a deletion cap, one `SERVER_PRUNED` audit event each (ADR-0037). |
| **Audit retention tool** (`tools/prune_events.py`) | Helm CronJob `collectors.auditRetention`, weekly, report-only until `reportOnly: false`. Deletes audit events (any type, `SERVER_PRUNED` included) older than `retentionDays` (default 180, 0 keeps everything), in bounded batches, and records one `AUDIT_PURGED` event (ADR-0045). |
| **Warranty sync** (`tools/sync_warranty.py`) | Helm CronJob `warranty.sync`, monthly, on when a warranty URI or Secret is set. Copies each physical server's warranty end date from the operator's collection with a revision CAS, writing only a changed server; exits 1 on an unreadable or empty collection (ADR-0070). |
| **Fleet rename sweep** (`tools/rename_fleet.py`) | Helm CronJob `renamer.job`, every 5 minutes, on when `renamer.url` and credentials are set. Sends free, reachable, unreserved, out-of-maintenance Dell (OpenManage) and Cisco (UCS Central) servers not named by the fleet convention to the renamer service's batch routes; report-only (`dry_run`) by default; one `RENAME_REQUESTED` event per answered server, which is also the 24 h cooldown (ADR-0071). |
| **ACI leaf-port job** (`tools/collect_aci.py`) | `server-scan` chart CronJob `aci-map` (values `aci`), weekly, off by default. Not a collector: reads each Dell iDRAC's `DellSwitchConnections` (its own `aci.idracUsername` login), resolves each switch-port MAC to an ACI leaf and port through BCS (rate-limited, cached in `aci_mac_cache`) and writes `Server.aci`, with a revision CAS and only when changed, then rebuilds that server's search tokens and health; one `ACI_CHANGED` event per write, plus `HEALTH_CHANGED` when the verdict moves. An iDRAC with no switch-connection view is read by its NICs' own MACs through `/mac_location` (ADR-0073). With `aci.liveRecheck.enabled` the API pod re-reads one Dell server's `aci` on "Fetch now" and `/servers/available` (iDRAC, cached MACs, `interface_info`, never a rate-limited lookup). Eight tuning knobs (concurrency, rate-limit waits, retries, timeout) are re-read mid-run from the mounted `aci-tuning` ConfigMap. |
| **Frontend** (`frontend/`) | React admin UI. Talks only to the backend API. |
| **MongoDB** | Source of truth. |
| **Redis** | Cache only, cache-aside, never authoritative. |

### Level 2 — backend layering

```
backend/app/
  domain/           pure logic: models, ports, engines, value objects — no I/O, no framework
  application/      use-case orchestration (IngestService, ClassificationService, …)
  infrastructure/   MongoDB, Redis, logging, credentials, vendor providers
  api/              FastAPI routers — thin, no business logic
  middleware/       request id + timing
  observability/    Prometheus metrics
```

**Dependency direction is strictly inward.** `domain` imports nothing
from the other layers; `infrastructure` implements `Protocol`s declared
in `domain`. ADR-0018 kept this honest under pressure: the site catalog
is threaded in as a parameter rather than letting the domain read
`Settings`.

Detail for each subsystem is in `docs/architecture.md`: search/pagination/
caching, the classification engine, the health policy engine, and how
ingestion wires both together.

### Level 3 — the collector seam (the part built most often)

```
ServerInventoryProvider (ABC)                       # ADR-0023
    ├── provider_type: str
    ├── collect() -> AsyncGenerator[ProviderServer]  # template method
    ├── collection_errors() -> tuple[str, ...]
    ├── servers_seen / server_failures: int            # ADR-0062
    ├── _contain_server_failure(...)                   # logs, records, counts, returns the stub
    ├── health_check() -> None                       # abstract
    ├── get_one(ServerIdentity) -> ProviderServer | None  # abstract, ADR-0032
    └── _list_servers() -> AsyncGenerator[...]       # abstract
```

`get_one()` (ADR-0032) is the single-server counterpart to `collect()`:
a live recheck for `GET /servers/available` fetches one server directly
(a scoped query, a direct-by-URI/DN fetch, or a single-host recollect,
per provider) rather than re-running the bulk path and filtering.

The `nodes-status` jobs deliberately do **not** sit behind this seam. It
exists to normalise a *vendor* into `ProviderServer` for `IngestService`;
a cluster reports membership, not hardware, and writes `Server.openshift`
directly (ADR-0024).

| Provider | Status | Shape |
|---|---|---|
| `ucs_central` (+ `ucs_manager` as its engine) | Implemented, validated against a live UCS Central and a UCS Platform Emulator | Central lists domains; each domain's own UCS Manager supplies inventory |
| `intersight` | Implemented, validated against a live on-prem PVA (2026-09-01, 2026-09-07) — a narrower OperState/Health vocabulary gap remains (ADR-0017) | Fleet-wide OData list queries joined in memory |
| `redfish` | Implemented, validated | One BMC at a time from an inventory file |
| `openmanage` | Implemented; validated against a live OME appliance and iDRAC9 on 2026-09-08, which found the Service Tag defect (ADR-0020) | OME says who exists and what it is called; each iDRAC says what it is, over Redfish |
| `oneview` | Implemented, validated against a live appliance (2026-09-07) — GPU field mapping remains unverified (ADR-0022) | Three bulk calls per appliance, `expand=all`; the only HPE source at any iLO generation |
| `kubevirt` | Implemented, validated against OpenShift Virtualization 4.22 (2026-11-08, ADR-0058) | One `GET /Systems` through the kubevirt-redfish facade, then each VM's sub-resources; VMs, not hardware |
| `fake` | Implemented | Deterministic dev/CI data through the same port |

Every `ManagerType` now has an entry in `PROVIDER_FACTORIES` except
`UCS_MANAGER`, whose absence is deliberate rather than pending: it is
reached through `UCS_CENTRAL`, which discovers each domain's address at
runtime.

Three rules of this seam matter more than the rest:

1. **`None` means "could not read", and is not `0` or `()`.**
   `IngestService` carries the stored value forward for `None` and
   overwrites for a real value. Collapsing the two once wrote zeros over
   good data and reported a failed drive as recovered.
2. **What could not be read is recorded, not just carried forward.**
   `Server.unread_fields` lists the dotted paths (`hardware.gpus`,
   `hardware.storage.drives`, `identity.nic_macs`, …) the most recent
   collection returned `None` for, rebuilt from scratch on every ingest
   and returned by `GET /api/v1/servers/{id}`. Without it a first ingest
   of an iLO-4 server is indistinguishable from a server with genuinely
   zero drives — `Hardware` has no "unknown" state of its own.
3. **A provider never declares a server's site.** It is parsed from the
   server's own name, so a misconfigured manager cannot mislabel
   everything it collects.

### Frontend

React 19 + react-router 8, TanStack Query for server state, TanStack
Table, Tailwind 4, Vite. Pages: sites overview (landing), inventory
(Reason and Warranty filters, ADR-0070), server detail (overview/hardware/network/connectivity tabs),
confs (server configurations, read-only, ADR-0061), classification rules,
health policies, and an audit history panel.

**Dark only.** There is no light palette and no `prefers-color-scheme`
query anywhere in the built stylesheet — the console is watched on wall
displays in dim rooms, so the theme is not the viewer's to choose. Four
things enforce it together: the dark values are the only token values,
`color-scheme: dark` carries the browser's own controls, an `index.html`
meta plus `html` background stop the pre-stylesheet white frame, and
`@custom-variant dark (&)` makes Tailwind's `dark:` utilities
unconditional rather than media-query gated.

The sites overview leads with six fleet-wide cards above the per-site
cards, ordered so a three-column grid reads as two rows: `Across all
sites` / `UPI` / `Hosted cluster`, then `MCE` / `Available` /
`Installed`. Each links into the pre-filtered server list
(`/servers?installation_type=UPI`, `/servers?openshift_state=AVAILABLE`), and so does every count on a
card (critical, major, warning, unknown, maintenance).

They are a sum over `GET /api/v1/sites`, which carries two slice objects
per site row rather than needing a second endpoint: `by_installation_type`
(`HOSTED_CLUSTER`/`MCE`/`UPI`/`UNCLASSIFIED`) and `by_openshift_state`
(`AVAILABLE`/`INSTALLED`/`INSTALLED_TO_INVENTORY`), each carrying the same
total/health/vendor/maintenance counts a site does. The two answer
different questions on purpose — what a server's *name* claims it is,
against what a cluster reports actually holding it (ADR-0024).

`INSTALLED_TO_INVENTORY` has no card of its own: the landing page asks
"what is in use and what is free", and a third state on that row would
dilute it. It is still filterable and still in the per-site slice.

It holds **no** copy of the site list — it reads that from
`GET /api/v1/sites`, which is what let ADR-0018 change the site model
with no frontend change at all. It does still hold hardcoded copies of
`ManagerType`, guarded by `tests/unit/test_frontend_manager_types.py`
after those copies silently drifted.

---

### Diagrams

Interactive archify HTML served by the in-app Architecture page from
`frontend/public/architecture/`; specs are `docs/diagrams/*.json` (a sequence
diagram per collector and `nodes-status`, plus the full-flow architecture
diagram). Refreshed 2026-11-22. The page's first tab, **How it works**, is plain text for a new reader and embeds two more
sequence diagrams that are not tabs: `how-it-works-flow` (collect, store, judge, serve) and `server-lifecycle` (healthy,
degraded, stale, pruned, events age out).

| Diagram | What it shows |
|---|---|
| [runtime-architecture.html](../frontend/public/architecture/runtime-architecture.html) | Vendors, the CronJobs (collectors, prune, nodes-status), API, MongoDB, Redis, UI, Prometheus and AD |
| [ucs-central.html](../frontend/public/architecture/ucs-central.html) | UCS Central lists domains, each domain's UCS Manager supplies the servers; Cisco BMCs not probed |
| [intersight.html](../frontend/public/architecture/intersight.html) | Signed Intersight API reads joined in memory; UCSM-managed servers skipped |
| [openmanage.html](../frontend/public/architecture/openmanage.html) | OME identity plus per-iDRAC Redfish hardware; failed iDRAC becomes a stub |
| [oneview.html](../frontend/public/architecture/oneview.html) | OneView bulk calls plus the unauthenticated iLO reachability probe |
| [redfish-standalone.html](../frontend/public/architecture/redfish-standalone.html) | Inventory TOML to direct BMC Redfish; failures become serial-less stubs |
| [kubevirt.html](../frontend/public/architecture/kubevirt.html) | One collector per KubeVirt cluster, VMs read as Redfish Systems through the kubevirt-redfish facade |
| [nodes-status.html](../frontend/public/architecture/nodes-status.html) | Cluster read, hostname then serial match, reconcile with protected ids |
| [how-it-works-flow.html](../frontend/public/architecture/how-it-works-flow.html) | Embedded in the How it works tab: vendor managers, collector, ingest, MongoDB, rules and health, API and UI |
| [server-lifecycle.html](../frontend/public/architecture/server-lifecycle.html) | Embedded in the How it works tab: a server going degraded, Stale, pruned, with the audit events each step leaves |

## 6. Runtime View

### 6.1 A collection run

```
CronJob fires
  → resolve endpoint + credential from env      (ManagerNotConfiguredError names the missing vars)
  → provider.health_check()
  → for each server the vendor reports:
        normalize → ProviderServer
        name filter (INVENTORY_COLLECTOR_NAME_PATTERN)
        parse site from name (fallback: UCS org DN)
        correlate → classify → health-evaluate → upsert     ← ONE write per server (revision-checked, ≤3 attempts; unchanged → `touch_seen` only)
        audit only a new server or a changed verdict
  → write the Manager projection
  → exit 0 (complete) | 2 (not configured) | 3 (PARTIAL) | 1 (failed)
```

**Exit code 3 is the interesting one.** A run that wrote some servers but
could not see the whole fleet (or could not map a server) is neither success nor failure, and
reporting it as success is how a bad credential on one domain stays
invisible for weeks. For a fleet of independent BMCs it is the *normal*
outcome — which is why the guidance is to alert on staleness, never on
Job status. Since 2026-11-15 a single server whose mapping fails no longer
fails the run: it is written as a `COLLECTION_ERROR` stub and the run exits 3;
exit 1 is also returned on a systemic failure (at least 5 servers and over
20 % of those seen), ADR-0062.

**Two exceptions, both added 2026-09-10**: neither `OPENMANAGE` nor
`REDFISH_STANDALONE` counts a single BMC's plain connection failure, nor
a rejected BMC credential, toward exit 3 any more — see
`tools.run_collector._is_benign_collection_error`. Since 2026-10-01
(ADR-0037) every per-host failure on both collectors also yields a stub
document with an `unreachable_reason`; on both a TLS, time-budget or
protocol failure is still recorded and exits 3.

**No host is skipped over an earlier host's rejection (2026-09-12).** The
credential circuit breaker that disabled a credential after three
rejections and aborted a run after ten is removed, with both of its
settings — see ADR-0016's dated update for what it bought and what it
cost. Every BMC is attempted every run; each rejection logs
`redfish.bmc_login_failed` at ERROR. On `OPENMANAGE`, a rejected login
now also writes the same `reachable=False` document a dead BMC does.

Both now write the fact to Mongo, not just the exit code. `OPENMANAGE`
has the identity from OME and writes a `reachable=False` document (see
`Server.reachable` in §12). Since 2026-10-01 (ADR-0037) so does
`REDFISH_STANDALONE`: a failed host yields a stub with no serial, matched
to any existing document by BMC host, carrying an `unreachable_reason`.
The `bmc` health category turns that into a CRITICAL verdict.

Per-collector versions of this run, with what each vendor is asked and
how a failed BMC is recorded, are the `flow-*` diagrams listed under
"Diagrams" in §5; the `nodes-status` run is `flow-nodes-status`.

### 6.2 A list request

```
GET /api/v1/servers?…
  → RequestContextMiddleware binds a request id
  → validate filters; decode + verify the HMAC-signed cursor
  → Redis lookup (cache-aside; any Redis error is a miss, never an error)
      miss → in-process coalescing (ADR-0007) → MongoDB keyset query
  → project to ServerSummary (no hardware subdocument)
  → cache, return
```

### 6.3 Editing a rule or policy

The engines are declarative and the edit path is preview-first: a draft
is spliced into the live rule/policy set and re-resolved against real
candidate servers, so the operator sees *what would actually happen*
rather than whether a pattern matches in isolation. Health preview in
particular re-runs full family resolution, because a low-precedence draft
can be legitimately shadowed.

---

## 7. Deployment View

```
OpenShift namespace       (charts: deploy/helm/server-scan + the hub release of
                            deploy/helm/server-scan-collectors, ADR-0060)
├── Deployment  backend API (N replicas)  ── Service ─┐
│      envFrom: <release>-api-config (ConfigMap)   ← INVENTORY_SITES lives here
│      envFrom: recheck.credentialsSecret (optional) ← ADR-0032's live recheck,
│               the collectors release's Secret
│      envFrom: <release>-auth-credentials         ← ADR-0034, blank unless auth.enabled
│      env:     Mongo/Redis URIs from a Secret      │
│      env:     warranty URI from <release>-warranty-db (optional, ADR-0070)
├── Deployment  frontend (nginx + SPA)  ── Service ──┴── Route  ← the ONLY one
│      nginx proxies /api/ and /health/ to the API Service, so the
│      API has no Route of its own (frontend off: the API takes it)
├── CronJob  collector-ucs-central          (3-hourly, opt-in)  ┐ server-scan-
├── CronJob  collector-intersight           (3-hourly, opt-in)  │ collectors,
├── CronJob  collector-oneview              (3-hourly, opt-in)  │ hub release
├── CronJob  collector-openmanage           (3-hourly, opt-in)  │
├── CronJob  collector-redfish-standalone   (3-hourly, opt-in, ships suspended)
├── CronJob  collector-kubevirt             (the hub cluster's own VMs, ADR-0058)
│      all: envFrom the SAME api-config ConfigMap (config.existingConfigMap)
│      + the collector Secret; no auth, no Redis; image tag pinned by hand
├── CronJob  prune-servers                  (03/09/15/21h, opt-in, report-only
│      until collectors.prune.apply; deletes unlisted servers, ADR-0037)
├── CronJob  prune-events                   (weekly, report-only until
│      collectors.auditRetention.reportOnly=false; deletes audit events past
│      retentionDays, ADR-0045)
├── CronJob  warranty-sync                  (1st of the month 04:00, on when a warranty
│      URI or Secret is set; copies warranty end dates, ADR-0070)
├── Secret   <release>-warranty-db          (from warranty.mongoUri, or warranty.existingSecret)
├── CronJob  rename-fleet                   (every 5 min, on when renamer.url and credentials are set;
│      asks the renamer to rename free Dell/Cisco servers, report-only by default, ADR-0071)
├── Secret   <release>-renamer-credentials  (from renamer.username/password, or renamer.existingSecret)
├── ConfigMap <release>-renamer-ca          (from renamer.caPem, when no renamer.caConfigMap is named)
├── CronJob  aci-map                        (weekly, opt-in via aci.enabled; Dell NIC -> ACI leaf port,
│      writes Server.aci and what derives from it, ADR-0073)
├── Secret   <release>-aci-credentials      (BCS accounts and the aci iDRAC login; mounted by aci-map, and by the API with `aci.liveRecheck`)
├── ConfigMap <release>-aci-bcs-ca / -aci-idrac-ca  (from aci.bcsCaPem / aci.idracCaPem, when set)
├── Secret   <collectors-release>-collector-credentials  (rendered from values, or bring your own)
├── MongoDB  ─┐  platform-provided, not deployed by this chart
└── Redis    ─┘

EVERY OpenShift cluster, its own namespace, its own Helm release
  (deploy/helm/nodes-status — a SEPARATE chart; the "nodes-status jobs")
├── CronJob  <release>-openshift-nodes    (every cluster; --source nodes)
├── CronJob  <release>-openshift-agents   (MCE hubs only; --source agents)
│      the one workload here that mounts its ServiceAccount token: it
│      reads its own cluster's Kubernetes API
├── ServiceAccount + ClusterRole (list on nodes and/or agents, read-only)
└── needs: network to the platform's MongoDB, plus copies of the
          mongo-uri and cursor-secret Secrets

EVERY KubeVirt cluster, its own namespace, its own Helm release
  (deploy/helm/server-scan-collectors with only collectors.kubevirt, ADR-0060)
├── CronJob  <release>-collector-kubevirt  (reads this cluster's
│      kubevirt-redfish facade; manager id mgr_kubevirt_<cluster>)
├── ConfigMap <release>-config            (its own copy of sites/BMC prefixes)
└── needs: network to the platform's MongoDB, the same two Secrets
```

**A KubeVirt cluster runs its own collector** for the same reason: no single
interface lists every cluster's VMs, so each cluster's facade is read from
inside that cluster, and the result written straight to MongoDB.

**The `nodes-status` jobs do not live in the inventory namespace.** That is
the most important deployment fact about them: they run wherever the
cluster they report on runs, one Helm release per cluster, pointed at by
an ArgoCD `Application` each. They reach MongoDB directly, exactly as a
collector does, and never call this platform's API.

- **Images:** backend on `ubi9/ubi-minimal:9.8`; frontend built on
  `ubi9/nodejs-22` and served by `ubi9/nginx-124`. Both published to GHCR
  by CI, versioned from Conventional Commits (ADR-0010).
- **The ConfigMap is deliberately shared** between the API and every
  hub collector (`config.existingConfigMap`, ADR-0060). They must agree on `INVENTORY_SITES`, because a collector
  derives each server's site at ingest — a collector with a stale list
  would write servers the API cannot name. A KubeVirt cluster's release
  cannot reach that ConfigMap and carries a copy in its own values: keep it
  in step by hand.
- **Two charts, one image, two release cadences** (ADR-0060): CI pins
  server-scan on every release; every collectors release's tag moves by
  hand, always after server-scan.
- **Credentials are one endpoint and one login per manager type, from the
  environment** (ADR-0012). No `Manager` document to create. The Redfish
  collector is the documented exception: its fleet comes from a mounted
  TOML inventory (ADR-0016).
- **The frontend has full manifests** (Deployment/Service/Route) as of
  chart 0.2.0. This entry used to record their absence as a gap and was
  simply out of date.
- **Exactly one Route, since 2026-09-12, and adding an API path does not
  add another.** The Route gets traffic into the cluster; the frontend's
  nginx decides what belongs to the API and forwards it to that Service
  (`frontend-api-proxy-configmap.yaml`), replacing the five path-scoped
  Routes that used to split one host. `/api/`, `/health/`, `/metrics`,
  `/docs`, `/redoc` and `/openapi.json` are all reachable through it; a
  new one is a `location` block, not a Route. An explicit list rather
  than a catch-all, because the SPA owns `/` and its own client-side
  routes must not be proxied.
- **The chart is `deploy/helm/server-scan`** (renamed from
  `server-inventory` on 2026-09-12, along with its `part-of` label, its
  `serverScan.*` template helpers, the project name, the service name and
  the dev pod). **The Mongo database and user are now `server-scan` too**
  — done at the operator's direction, and the one part of the rename that
  does not migrate itself: an existing deployment's documents stay in
  `server_inventory` until `mongodump`/`mongorestore --nsFrom/--nsTo`
  moves them.
- **The standalone Redfish collector's two TOML files live in the chart**
  (`files/redfish/`), read with `.Files.Get`. The inventory file is the
  default source and holds no secrets. The credentials file is opt-in and
  off by default, because rendering it commits BMC passwords to git —
  `collectors.redfishStandalone.credentialsSecret` remains the production
  path and wins when both are set.
- **A release deploys itself** (ADR-0031). CI's `deploy` job syncs the
  chart's templates and files into `team-redbull/redbull-platform`'s copy,
  pins both image tags and `appVersion` to the version just published, and
  Argo CD rolls it out. The gitops `values.yaml` stays the hand-edited
  override file; a runner cannot run the server-side dry-run, so that
  remains a habit for chart changes.
- **The API pod holds vendor manager credentials for the first time since
  ADR-0012** (ADR-0032): `backend-deployment.yaml` now also mounts
  the Secret every collector CronJob already reads (since ADR-0060 another
  release's: `recheck.credentialsSecret`, default
  `server-scan-collector-credentials`, `optional: true`), so `GET /servers/available` can live-recheck a
  candidate before returning it. Not gated behind a values toggle — an
  unconfigured value degrades to trusting Mongo (`ManagerNotConfiguredError`),
  the same way a collector treats one today. The standalone Redfish
  collector's per-host TOML files are mounted here only with
  `recheck.redfishStandalone.enabled` (off by default, ADR-0064), since that
  puts every BMC password within reach of the pod the Route exposes; without
  it those candidates trust Mongo, as KubeVirt VMs always do (the hub API has
  no KubeVirt cluster name, ADR-0060).
- **AD login is off by default and adds one more Secret, unconditionally
  mounted** (ADR-0034): `<release>-auth-credentials` (the AD API client
  id, the session-signing secret, and the two API tokens), rendered by
  `backend-auth-secret.yaml` unless `auth.existingSecret` points at one
  managed outside the chart — same escape hatch as `collectors.
  existingSecret`. `auth.enabled=false` (every existing install) needs no
  AD/LDAP reachable at all; the backend auto-admits every caller.

---

## 8. Cross-cutting Concepts

| Concept | Where it lives | The one-line version |
|---|---|---|
| **Domain model** | `domain/models` | `Server` composed of `identity`, `profile_template`, `hardware`, `network`, `connectivity`, `classification`, `health`, `maintenance`, `openshift`, `aci` (Dell, ADR-0073), `zone` and `conf_type` (ADR-0074); plus `Site`, `Manager`, `ClassificationRule`, `HealthPolicy`, `AuditEvent`. `Vendor` is `dell`/`cisco`/`hp`/`standalone`/`kubevirt`; `InstallationType` is `HOSTED_CLUSTER`/`MCE`/`UPI`/`UNCLASSIFIED` |
| **Error handling** | `exception_handlers` | RFC 9457 Problem Details, extended with a stable `code`, `request_id` and structured `details` (ADR-0002) |
| **Persistence rules** | `infrastructure/mongodb` | Datetimes stored as ISO 8601 **strings**; range/cursor queries must compare against that type (ADR-0006 — this caused a real silent-wrong-results bug) |
| **Search** | `domain/services/search_tokens` | Anchored, escaped prefix match over a multikey-indexed token array; structurally incapable of ReDoS or an unanchored scan (ADR-0004). Tokens are word-boundary **suffixes**, so the anchored query still finds a fragment from the middle of a name — `cisco-m6` matches `ocp-cisco-m6-bat-yam-…` (ADR-0025) |
| **BMC reachability** | `bmc` health category | `Server.reachable=False` makes a server CRITICAL via the `bmc.unreachable` policy. Written by `OPENMANAGE`, `REDFISH_STANDALONE` and a OneView unauthenticated `GET /redfish/v1` probe (`infrastructure/bmc_probe.py`); UCS, Intersight and KubeVirt are UNKNOWN, skipped, except that a server whose record failed to map is a CRITICAL `collection_error` stub from any provider (ADR-0062; ADR-0037; a VM's "BMC" is the shared facade, ADR-0058) |
| **Staleness** | `observability/fleet_gauges` | `/metrics` carries gauges derived from MongoDB on scrape, throttled to once per 30s: servers not seen within `INVENTORY_STALE_AFTER_SECONDS` per collector, each collector's and each cluster's newest report as a Unix timestamp, the health mix, and (2026-09-16) duplicate-name group/server counts. A CronJob pod is never scraped, so this is the only signal that a collector or membership job has *stopped* (ADR-0029). Each `nodes`/`agents` membership job's most recent run (observed/matched/unmatched hostnames, duration, PARTIAL) is a further gauge set added 2026-09-24, present even when every hostname was unmatched. Shipped with a `ServiceMonitor` and a `PrometheusRule` (fleet, login/dependency, API/frontend pod and audit-retention alerts; the 2026-10-07 updates also add the audit-trail size/oldest-event and unchanged-server gauges) |
| **List cache** | `api/v1/servers` | Cache-aside pages (15s) and the whole-fleet `/servers/rows` body (15s, ADR-0033), invalidated by **nothing on the ingest path** — six CronJobs write continuously and clearing on each would keep the cache cold. The operator writes (maintenance, reservation) and the two live reads that persist one server (`/servers/available`'s recheck, `POST /servers/{id}/refresh`) are the exceptions, because the operator is looking at the list they just wrote to (ADR-0028, ADR-0064) |
| **Pagination** | `domain/services/cursor` | Keyset only, HMAC-signed cursor bound to the filter/sort combination. A **nullable** sort field needs the null-aware clause: Mongo's range operators are type-bracketed, so a naive `$gt`/`$lt` cursor drops rows with no error (ADR-0026) |
| **Caching** | `infrastructure/redis` | Cache-aside; revision-keyed detail entries; every method returns a miss on error rather than raising |
| **Classification** | `domain/services/classification` | Total order `(priority, specificity, order, id)` computed in Python; conflicts recorded, not hidden (ADR-0005 for the sibling idea) |
| **Health policy** | `domain/services/health` | `policy_key` families — one winner per family, families independent. The platform's headline design decision (ADR-0005) |
| **Safety** | throughout | No user regex to Mongo; regex under timeout; closed condition grammar; templates rendered by explicit substitution, never `str.format` |
| **Sites** | `domain/value_objects/site` | A `SiteCatalog` from `INVENTORY_SITES`; a server's site is parsed from its own name (ADR-0011, ADR-0018) |
| **Observability** | `observability/`, `infrastructure/logging` | structlog with framework logs through the same pipeline; `http_requests_total`, `http_request_duration_seconds`, `cache_operations_total`, `mongo_ping_failures_total` |
| **Audit** | `application/services/audit_service` | Every state change recorded with an actor |
| **Secrets** | — | Never logged. No debug flag anywhere prints a credential, a signature or an `Authorization` header. `tests/unit/test_no_committed_secrets.py` fails the build on a committed PEM or password |

### Authentication — the honest current state

**Real authentication landed 2026-09-22** (ADR-0034), after being
deliberately deferred through every earlier slice. AD login with
roles (`ADMIN`/`VIEWER`, plus `AUDITOR` since ADR-0043, which alone among the read roles may see the audit trail)
resolved from the configured group/user lists,
a stateless HMAC-signed session cookie, and two static API tokens for a
machine caller like the BMH generator. `app.dependencies.
get_current_actor` resolves the caller — the dev bypass, a bearer token,
or the session cookie — and every router except `health`/`auth`/`metrics`
requires one; `require_admin` additionally gates the eleven mutation
endpoints (maintenance, reservation, reclassify, health recalculate,
`POST /servers/available` of ADR-0063, the one-server refresh of ADR-0064, `DELETE /servers/{id}`,
and the zone and conf-type PUTs of ADR-0074; the switch-pair zone PUT and DELETE of ADR-0075 are admin only too).

**`auth.enabled` is still `false` by default** — no AD is reachable from
this repo's own dev/test environment, so every existing install (and this
one) keeps auto-admitting every caller as admin with no login page,
exactly as before this ADR. Turning it on is the operator's own choice,
made where a real AD/LDAP + their own "AD API" REST service are both
reachable. Verified against a real LDAP in the operator's air-gapped
environment on 2026-10-04 (ADR-0034's update). `CLAUDE.md` convention 6 has the summary; ADR-0034 has the
design.

---

## 9. Architecture Decisions

The ADRs are the record; this is the index. Read the ADR, not a summary
of it.

| ADR | Decision |
|---|---|
| 0001 | MongoDB is the source of truth |
| 0002 | RFC 9457 error envelope |
| 0003 | Async PyMongo, not Motor (which entered deprecation May 2026) |
| 0004 | Token-prefix search instead of user regex |
| 0005 | `policy_key` shadowing — the headline design decision |
| 0006 | Audit cursors compare against stored **string** dates |
| 0007 | Query plans verified against real 10k/50k data; list reads request-coalesced |
| 0008 | Playwright E2E and the maintenance UI |
| 0009 | UCS Manager collector — validated against UCSPE, which found five real defects |
| 0010 | Image publishing and Conventional-Commit versioning |
| 0011 | Closed sites/vendors; site derived from the server's name |
| 0012 | Manager connections from environment; one manifest set |
| 0013 | SHA-pinned CI actions; Dependabot deliberately removed |
| 0014 | UCS Central multi-domain collector |
| 0015 | Python 3.12 compatibility floor |
| 0016 | Standalone Redfish collector |
| 0017 | Intersight collector |
| 0018 | Sites from configuration — supersedes part of 0011 |
| 0019 | ty replaces mypy as the type checker |
| 0020 | Dell: identity from OME, hardware from each iDRAC over Redfish |
| 0021 | A built-in GPU catalog, matched by model string as well as Cisco PID |
| 0022 | HPE is collected from OneView only, at every iLO generation |
| 0023 | `ServerInventoryProvider` becomes an ABC with a `collect()` template method |
| 0024 | Cluster membership is reported by the clusters, per cluster, as a reconcile |
| 0025 | Search tokens are word-boundary suffixes, so an anchored query finds mid-name fragments |
| 0026 | Nullable sort fields need a null-aware cursor; retired indexes are dropped automatically |
| 0027 | A value a collector could not read is never a health verdict — UNKNOWN is excluded from every policy's denominator, and a category nothing was read for is UNKNOWN and judges nothing; every NIC or every disk UNKNOWN makes the server UNKNOWN (2026-10-21) |
| 0028 | An operator write clears the cached list pages and facet counts; an ingest write still does not |
| 0029 | Staleness is a set of gauges the API derives from MongoDB on scrape — the only thing that can say a CronJob stopped |
| 0030 | A health policy is scoped to a *set* of collectors (`manager_types`), `source_provider` is the manager type at evaluation, and the page groups by scope and sorts by severity |
| 0031 | A release deploys itself: CI syncs the chart copy in redbull-platform and pins the image tags, Argo CD does the rest |
| 0032 | `GET /servers/available` — Mongo-side ranking plus a per-candidate live recheck via a new `get_one()` on every provider; the API pod now holds the same manager credentials the CronJobs do |
| 0033 | The inventory page filters, sorts, searches and pages in the browser from one polled, ETagged `GET /servers/rows`; the real fleet (2.5k, 5k at most) fits in a tab, and the measurements say so |
| 0034 | AD login: admin/viewer roles from four admin/view group and user lists, a stateless HMAC-signed session cookie (not Redis), `auth.enabled=false` auto-admits every caller, and two static API tokens for machine callers like the BMH generator |
| 0035 | A short-TTL install reservation, so two MCEs cannot draw the same server from `GET /servers/available` |
| 0036 | OpenShift membership falls back to the hardware serial (SSH for a node, an Agent's own inventory) when a hostname is not a unique match — a vendor-side rename or a duplicate name |
| 0037 | BMC reachability is a `bmc` health category, probed with an unauthenticated Redfish GET (OneView); standalone Redfish failures become stub documents matched by BMC address; `listed_at` + guarded pruning (Accepted) |
| 0038 | A parts donor is a maintenance whose reason says "donor": a cyan Donor badge and inventory filter, no new field; `/servers/available` already excludes maintenance |
| 0039 | `POST /auth/login` is throttled per username in Redis (default 5 failures / 15 min, then 429 before any LDAP bind); fails open if Redis is down |
| 0040 | `/docs` and `/redoc` load Swagger UI / ReDoc from bundles vendored in the image (`/api/docs-assets`), not a CDN, so they render air-gapped |
| 0041 | A server two OpenShift jobs keep flipping between within an hour is flagged `contested_with`: log, `server_scan_openshift_contested_servers` gauge, inventory "Duplicate Server" filter; detection only |
| 0042 | The login path is bounded and observable: ldap3 connect/receive timeouts on a daemon thread, AD API connect/read timeouts with one retry, an overall deadline, a per-group Redis membership cache (never stale-on-error), and 503s that log `dependency`/`reason` |
| 0043 | A third role, `AUDITOR` (read-only plus the audit trail), from `auth.auditorGroups`/`auditorUsers` or `auth.apiTokens.auditor`; the events endpoints and the UI's Events page and History tab are admin/auditor only, enforced in the API; the three API tokens must differ |
| 0044 | Ingest writes an existing server with a revision compare-and-set (retry up to 3 times) instead of a blind replace that could overwrite a maintenance, reservation or membership write made mid-run, and skips a server whose content did not change (`touch_seen` refreshes only the last-confirmed stamps; `revision`/`updated_at` mean "content changed") |
| 0045 | Audit events older than a retention window (default 180 days, minimum 7, 0 = keep forever) are deleted by a weekly CronJob that is report-only until `reportOnly: false` (`collectors.auditRetention`, `tools/prune_events.py`), recording one `AUDIT_PURGED` event; `purge_before` joins `rename_legacy_event_types` as the repository's second non-`record()` write |
| 0046 | The inventory search keeps substring as the default and adds `"exact"` and `/regex/` forms chosen by how the text is typed (client-side only, bad regex shows an error and keeps every row); Maintenance is a pill that sets `maintenance=true`, ANDed with any pressed severity (2026-12-09; earlier a Health option or a separate control) |
| 0047 | Every authenticated login is an audit event: `LOGIN_SUCCEEDED` (with the resolved role) and `LOGIN_DENIED` (valid AD account in no admin/auditor/viewer list, or on the blocked list, ADR-0072); a wrong password is not recorded (unauthenticated, spray-able) and the best-effort write never blocks the login |
| 0048 | RAID 1 for the OS is a three-state verdict decided by the collector (present / absent / unknown; Redfish and Cisco UCS virtual drives): CRITICAL only where the vendor's tree is authoritative (Dell, HPE, UCS Manager); DGX software RAID and old BMCs are Unknown, never a fault |
| 0049 | CI runs `pytest -n 4` (a Mongo and Redis database per xdist worker, no real sleeps or poll waits in the Redfish tests) and builds both images in a main-only `prebuild` job while the tests run, so a main run dropped from 6m11s to 2m21s (measured, first run) |
| 0050 | The `OPENMANAGE` collector restarts the iDRAC (never the host) of a Dell server whose every disk or every NIC reads UNKNOWN, right after reading it: report-only by default, skipped while an iDRAC job is unfinished, 12 h cooldown per server and 10 per run (Helm `collectors.ome.idracReset`), each attempt an `IDRAC_RESET` audit event; `CLASSIFICATION_CHANGED` also carries `name_from`/`name_to` on a rename |
| 0051 | A server rename is its own `SERVER_RENAMED` audit event (`name_from`/`name_to`); sizes display as decimal TB for storage and GiB for memory/VRAM, and policy templates gain `{x:tb}`/`{x:gib}`/`{x:tib}` format specs |
| 0052 | The UI's `/skill` page and `GET /api/v1/skill` (+ `/download`) read the Claude skill from disk per request, so editing the skill updates the page with no UI change |
| 0053 | A signed-in user gets one personal, read-only API token (`/api/v1/auth/token`): hashed at rest, 90-day expiry, acts as `token:<username>` in the audit trail; admins can list and revoke |
| 0054 | A read-only MCP server (`tools/mcp_server`, `/mcp` on the frontend host, off by default) calls the REST API with each caller's own personal token; eight tools, no `servers/available` |
| 0055 | Admins run a collector or prune CronJob from the UI as a real Job (Kubernetes API via httpx, label allow-list, admin-only, 409 while active, `JOB_TRIGGERED` event); never `nodes-status` |
| 0056 | A BMC IP prefix (`INVENTORY_SITE_BMC_PREFIXES`) is the last fallback for a server's site, after name and profile DN |
| 0057 | The BMC IP names a server's site first (then name, then profile DN); a BMC/name disagreement is CRITICAL in the new `name` health category, which also takes the capacity-vs-name check |
| 0058 | A sixth collector, `KUBEVIRT`, reads OpenShift Virtualization VMs through kubevirt-redfish (HTTP Basic, one login per run, never retried); no unreachable stub, a stopped VM's links are UNKNOWN, `network.single_link_up` scoped to the physical collectors |
| 0059 | A VM stores the cluster and node it runs on (`Server.vm_host`, names only); `GET /servers/{id}/vm-host` resolves the node to its bare-metal server when read (membership first, then name), never cached; `host-model` is a CPU mode, stored as no model |
| 0060 | Collectors move to their own chart, `server-scan-collectors` (same image, tag pinned by hand after server-scan); a KubeVirt collector runs in every KubeVirt cluster with a per-cluster manager id (`mgr_kubevirt_<cluster>`, cluster name required); the hub API never rechecks a VM; run gauges gain a `manager` label and `ServerScanCollectorRunStale` |
| 0061 | Confs (server configurations) are read from a `confs` collection another system writes: `GET /api/v1/confs` and `/confs/{conf_id}` (any role, unpaginated, uncached), the stored shape reproduced field for field, `conf_id` not unique and `_id` never read, a malformed document skipped and named in `unreadable`; a "Confs" tab after Servers; the fake seeder upserts 20 confs |
| 0062 | One failed server never aborts a run: every provider guards a server's mapping (`_contain_server_failure`) and writes a `reachable=False` `COLLECTION_ERROR` stub carrying `unreachable_detail`; PARTIAL (exit 3), or exit 1 when at least 5 and over 20 % of the fleet failed |
| 0063 | `POST /servers/available` locks a candidate, live-checks it while locked and returns it, or releases it and tries the next (at most `INVENTORY_AVAILABLE_MAX_ATTEMPTS` per request); every miss is a 503 `NO_AVAILABLE_SERVER`; `max_health` (that tier and every better one) replaces `health`; `GET` no longer rechecks or locks |
| 0064 | `POST /servers/{id}/refresh` (admin) reads one server from its manager now via `get_one()` + `ingest_one` (shared with the `/servers/available` recheck as `fetch_live`), 409 when the API cannot reach that manager or it no longer lists the server, `SERVER_REFRESHED` audited; the detail page's "Fetch now"; `INVENTORY_FAKE_MANAGERS` (development only); standalone Redfish only with Helm `recheck.redfishStandalone.enabled` (off by default) |
| 0065 | `DELETE /servers/{id}` (admin) removes one server; 409 `SERVER_DELETE_BLOCKED` (reasons in `details.blockers`) while it is installed/in use by OpenShift, reserved or in maintenance, unless `?force=true`; `SERVER_DELETED` audited (with what was overridden); the detail page's "Remove" with a type-the-name dialog |
| 0066 | A failed OME profile deployment (`LastRunStatus` 2070) makes a Dell server CRITICAL: new `profile` health category and `profile.deployment_failed` policy (OPENMANAGE), `Server.profile_deployment`; only a finished run (2060/2070) is a verdict, the rest is UNKNOWN |
| 0067 | `GET /openshift/clusters` lists membership jobs by recency (silent after `INVENTORY_OPENSHIFT_SILENT_AFTER_SECONDS`, 7 days); `POST /openshift/clusters/{kind}/{name}/decommission` (admin) frees a destroyed cluster's servers and drops its run record (gauges and alerts clear); `CLUSTER_DECOMMISSIONED` audited; the Clusters page and "not reporting" banners |
| 0068 | A degraded UCS virtual drive is a finding: `raid.volume_degraded` (MAJOR), `raid.drive_missing` (CRITICAL, 2026-11-25) and `raid.volume_failed` (CRITICAL), UCS collectors only, from new facts `raid.degraded_volume_count`/`raid.missing_drive_count`/`raid.failed_volume_count`; a `presence=missing` disk beside a non-optimal virtual drive is reported as a CRITICAL drive instead of dropped |
| 0069 | The live OME lookup (`get_one`, i.e. "Fetch now" and the `/servers/available` recheck) treats every `$filter ... eq` result as a candidate list, because OME matches a name by prefix and returns rows unsorted: exact equality is mandatory, the profile joins its device by `TargetId == Device.Id`, an ambiguous match is refused |
| 0070 | A physical server's warranty end date is copied from the operator's read-only `warranty-excel-new` collection (`MongoDB-Nitur`, `INVENTORY_WARRANTY_*`, Helm `warranty.*`), matched by serial, latest date winning, an empty date "not read": looked up when a collector creates a server, on "Fetch now" and by a monthly `warranty-sync` CronJob; stored as `Server.warranty`, never a health reason; the UI derives Expired / Expiring soon (90 days) / Active / Date not read / No record and filters on it |
| 0071 | A 5-minute `rename-fleet` CronJob (`tools.rename_fleet`, Helm `renamer.*`, `INVENTORY_RENAMER_*`) sends free, reachable, unreserved, out-of-maintenance Dell (OpenManage, by iDRAC IP) and Cisco (UCS Central, by profile name) servers whose name is not `ocp-c<conf_id><marker>-mtl-<site>-<serial>` and does not contain `renamer.job.skipNameContains` (default `-mce-,-seed-`) to the renamer service's batch routes; report-only (`dry_run`) by default; one `RENAME_REQUESTED` event per answered server, which is also the 24 h cooldown |
| 0072 | `INVENTORY_BLOCKED_USERS` (Helm `auth.blockedUsers`, live-mounted) refuses listed users whatever list or group admits them: checked after the LDAP bind (403, `LOGIN_DENIED` role `BLOCKED`) and on every request (`get_current_actor`, `/auth/me`), so a blocked user's session and personal token stop at once |
| 0073 | A weekly `aci-map` CronJob (`tools.collect_aci`, `server-scan` chart `aci`, off by default, `INVENTORY_ACI_*`) maps every Dell NIC to its Cisco ACI leaf port: iDRAC `DellSwitchConnections` with its own `aci.idracUsername` login, then BCS `/leaf_port_by_mac` (rate-limited, per-account pacing and rotation, waiting when every account is limited) and `/interface_info`; fabric only from `INVENTORY_ACI_SITE_FABRIC_MAP` (no probing); writes `Server.aci`, server by server (revision CAS, skip unchanged, `ACI_CHANGED` audited), then rebuilds search tokens and health; `/mac_location` for iDRACs with no switch view; hosted-cluster access ports CRITICAL (`network.not_trunk`); `/servers` search by leaf or MAC, credentials mounted as files and re-read while running, carried forward by ingest and re-read live by "Fetch now" and `/servers/available` only with `aci.liveRecheck`; down NICs keep their data; down iDRAC port and fewer than two NICs up are CRITICAL; Dell Connectivity tab shows it by leaf |
| 0074 | `Server.zone` (`az1`/`az2`/`az3`, `ZONES`) is set only by an admin (`PUT /servers/{id}/zone`, carried forward by ingest); `Server.conf_type` (`c203`, `c2.1`, `c2.2d`) is read from the name on every ingest unless an admin overrides it (`PUT /servers/{id}/conf-type`, stored in `conf_type_override`); both audited, both `GET /servers` filters and inventory dropdowns, empty until set |
| 0075 | A pair of switches (ACI leaves or fabric interconnects) maps to a zone in the `switch_pair_zones` collection, keyed by the two lowercased, sorted names: `GET /switch-pairs/zone?switch=a&switch=b` (any caller) answers the zone, an admin `PUT`s and `DELETE`s it, each audited; nothing derives a server's zone from it ([0075](adr/0075-switch-pair-zone.md)) |

---

## 10. Quality Requirements

### Quality tree

```
Correctness ── never report a value that was not read
            ── deterministic classification and health resolution
            ── a partial collection run is distinguishable from a complete one
Scalability ── 2.5k servers today, 5k at most in 1–2 years; API verified at 10k/50k
Operability ── air-gapped install; actionable failure messages
Security    ── no user input reaches a regex/query engine unescaped; no secret ever logged
Modifiability ─ a new vendor is a new module; a site rename is a config change
```

### Scenarios

| # | Scenario | Response |
|---|---|---|
| Q1 | A collector's sub-resource query fails mid-run | That field reports `None`; the stored value is preserved; the run exits 3 (PARTIAL) naming what it could not read. **Never** zeros over good data. |
| Q2 | Redis becomes unreachable | Every read path falls back to MongoDB. Latency degrades; correctness and availability do not. `/health/ready` reports `degraded` without failing. |
| Q3 | MongoDB becomes unreachable | `/health/ready` fails (503) and the orchestrator stops routing traffic. |
| Q4 | An operator saves a pathological regex | Rejected at *write* time against a canary suite of pathological inputs. One that still times out at evaluation is skipped and counted, never stalling the run. |
| Q5 | 50,000 servers, concurrent list requests | Keyset pagination + lean projections + request coalescing. Measured p50/p95/p99 in ADR-0007. |
| Q6 | A site is renamed | One environment variable, pod restart. Reaches API, UI, filters and seeded rules. No code change, no image rebuild. |
| Q7 | Two classification rules tie and disagree | Winner is deterministic (lowest id); the disagreement is persisted in `conflicts[]` so the authoring mistake surfaces. |
| Q8 | A collector is pointed at a wrong/half-configured vendor | Fails before any connection with a message naming the exact variables to set (exit 2). |
| Q9 | A new vendor collector is added | New provider module + factory entry + CronJob + fake shape, and the closed vendor/collector lists (UI filters, MCP literals; guard tests catch a miss). No change to the API's endpoints or the engines (ADR-0058 is the latest example). |
| Q10 | `GET /servers/available` is called for a manager type this process has no credentials for | The live recheck is skipped for that candidate and it is returned trusting the last stored document — never a hard error (ADR-0032). |

---

## 11. Risks and Technical Debt

Ordered by what would hurt most. This section is the one most likely to
go stale — treat its date as load-bearing.

### High

| Risk | Detail |
|---|---|
| ~~No authentication at all~~ | **Closed 2026-09-22** (ADR-0034): AD login with admin/viewer roles, gating every router except `health`/`auth`/`metrics`. Off by default (`auth.enabled=false`, this repo's own environment has no AD to check against) — a deployment that wants it has to turn it on and configure real LDAP/AD API values; the row is closed because the capability now exists and is production-ready, not because every install has it on. |
| ~~Staleness not visible in the UI~~ | **Closed 2026-09-13** (ADR-0029's update): `?stale=true` on the inventory, a `Stale 20h` chip beside the severity badge, a facet count, `Last seen` on the detail page. The gauges and alerts had shipped the day before; this row and the one it replaced ("no staleness detection") are both kept struck rather than deleted, because each was true when written and the register's date is load-bearing. |

### Medium

| Risk | Detail |
|---|---|
| The inventory UI holds the whole fleet in the browser | Right at 2.5k–5k (187 KB gzipped, every operation under a frame — ADR-0033); wrong again somewhere past 20–30k rows, where parse time and heap grow linearly. The API keeps keyset pagination, so a larger estate means changing the page, not the platform. Measured at 10k and 50k in ADR-0033 so the ceiling is a number, not a guess. |
| `recheck.redfishStandalone.enabled` puts BMC passwords in the API pod | Off by default. When on, a compromise of the Route-exposed pod yields every standalone BMC's password (ADR-0064). Not yet tried against a real BMC. |
| The Redfish collector does not reach 10k | ~25 round trips per BMC; supported range ~400–1000 hosts per CronJob, sharded beyond that. Stated in ADR-0016 rather than hidden. |
| Intersight requires an on-prem appliance | A licensed Cisco product this platform does not control — a deployment dependency no other collector carries. |
| **Intersight's DOWN/CRITICAL vocabulary is unconfirmed** | Validated against a live on-prem PVA on 2026-09-01 and again 2026-09-07 (19 servers): auth, name resolution, `TotalMemory`-as-MiB, `cpu_model`, per-drive storage and GPU catalog matching are all confirmed, and a GPU-catalog matching bug plus an `OperState`/`Health` `"OK"`-spelling gap (silently reading PSUs and drives as UNKNOWN) were found and fixed the same day (`docs/adr/0017`'s "A second field pass (2026-09-07)"). What is left is narrower: no PSU, GPU or drive on that tenant has ever reported a failure state, so the DOWN/CRITICAL side of that same vocabulary is still contract-only. Demoted from High: every headline unknown that ADR listed (auth, the unit assumption, field mapping) is now settled. |
| Little rate limiting | `POST /auth/login` is throttled per username (ADR-0039, fails open without Redis); nothing else is, and there is no per-IP limit, so password spraying across usernames is left to AD. |
| No session revocation | ADR-0034's login cookie is a stateless HMAC signature, not a server-side session — a removed admin/viewer keeps working until the cookie's TTL (default 8h) expires. Accepted trade-off of not using Redis for sessions (Redis here is deliberately non-persistent). |
| Redis persistence | Deliberately none: cache-aside, degrades to Mongo. **MongoDB HA/backup is not a risk of this platform** — production Mongo is an operated service in the air-gapped estate, not the chart's bundled Bitnami pod (operator, 2026-09-13); the bundled one is for demos and dev. |
| No concurrency cap on `POST /servers/available`'s live rechecks | Each request live-checks up to `INVENTORY_AVAILABLE_MAX_ATTEMPTS` candidates, one at a time (ADR-0063), so parallel requests open parallel vendor-manager sessions (UCS Manager, OneView, iDRAC all have hard concurrent-session caps). A retry-looping caller would exhaust those and fail the scheduled collector's login — a vendor-side outage, not an API slowdown. `RateLimitedError` (429) exists and nothing raises it; a per-`ManagerType` semaphore is the fix, before bmhgen goes to production. |
| KubeVirt lockout through a shared egress IP | kubevirt-redfish blocks an IP for 15 minutes after 10 failed logins in 5. The collector spends one 401 per run and never retries one, but the API pod's `/servers/available` rechecks may leave through the same egress IP, so a misconfigured API pod can lock the collector out (ADR-0058). Since ADR-0060 the hub API never rechecks a VM and each collector runs inside its own cluster, so only a wrong password in that cluster's own release can trip it. |
| Site config drifting between clusters | A KubeVirt cluster's collectors release carries its own `config.sites`/`siteBmcPrefixes`; nothing checks it against the hub's ConfigMap, so a stale copy writes VMs into the wrong or no site (ADR-0060). |
| A retired KubeVirt cluster | Its `mgr_kubevirt_<cluster>` document keeps `ServerScanCollectorRunStale` firing and skips every `KUBEVIRT` prune until it is deleted (ADR-0060). |
| Rolling back past ADR-0058 | An image older than the `KUBEVIRT` collector cannot load a `vendor: kubevirt` document (`Vendor` is a validated enum). Delete them (`source_provider: KUBEVIRT`) before rolling back. |
| Manual dependency maintenance | Dependabot was deliberately removed (ADR-0013), making pin currency and CVE checks a standing quarterly chore. |
| **OneView's GPU field mapping is still unverified** | Validated against a live appliance 2026-09-07 (821 servers) — core count and profile paging both confirmed correct, and a real storage-mapping bug was found and fixed the same day — but that estate has no GPU-bearing HPE server, so the GPU product-name-matching rules (ADR-0022, "GPU matching") remain built against realistic spellings, not observed ones. Demoted from High: every other headline unknown that ADR listed is now settled. |
| **Warranty depends on a collection another team writes** | ADR-0070 reads `MongoDB-Nitur.warranty-excel-new` as-is: a change of date format shows every date as "not read" (logged as `warranty.date_unread`), and a misnamed or emptied collection makes the monthly sync refuse to write (exit 1) rather than mark every server "no record". Renewals show only after the next sync or a "Fetch now". |
| **The ACI job's BCS fixes are unverified live** | ADR-0073's BCS client started from the operator's brief; the first live run (7.4.0) showed it wrong about the `interface` argument and that the lookup limit (10/min, 50/h per user) is counted per backend pod. Not yet observed: that a new connection per lookup spreads over the pods, the retry, and the `/mac_location` fallback for iDRACs with no switch-connection view (and whether a bonded server's second NIC is ever learned). A cold run takes hours (one lookup per MAC, 36 s apart per account), and a MAC outside the fabric is looked up again every week until the server is in `INVENTORY_ACI_EXCLUDE_SERVERS`. |
| **Four live-lookup paths still take the first match** | ADR-0069 (2026-11-25) fixed OpenManage's prefix-matching `$filter eq`, and its audit left the UCS Central name fallback (case-insensitive, first-wins), Redfish `get_one` (`servers[0]` when a serial matches nothing), the UCS Manager read at a stored DN (serial never compared) and Intersight's `Serial eq` (first row, not re-checked). Only the live recheck and "Fetch now" are affected, never the bulk collectors. |
| **Intersight's `get_one()` owner-relation filters are unverified** | `ComputeBlade.Moid eq '...'`-style nested-property `$filter`s (ADR-0032) mirror the relation shape the fleet-wide join already parses from full rows, but have never been exercised as a filter expression against a live tenant. Affects only `GET /servers/available`'s live recheck for Intersight-sourced servers — the bulk collector's own join is untouched and unaffected. |
| A new SSH credential and network path for the nodes-status job | ADR-0036: a private key shared across every node in a cluster, mounted into the nodes-status CronJob pod, with host-key verification deliberately off (matching the operator's own existing tooling). Scoped to the internal node network these jobs already run on; a spoofed node can at worst report a wrong `openshift.reported_name`, not execute anything with a different credential than the shared key already grants. |

### Low / accepted

- No image-tag bump reaches the cluster without a green CI run — a hotfix deployed by hand is a gitops edit Argo will keep until the next release overwrites it.
- The Grafana dashboard over the existing metrics is the operator's own and keeps changing; the repo ships a starting point in `deploy/grafana/`.
- A *syntactically valid* typo in `INVENTORY_SITES` (`tvl` for `tlv`)
  cannot be caught at startup — only by looking at the resulting
  inventory. `--dry-run` prints the resolved site per server for this.
- Frontend copies of `ManagerType` are hand-maintained (now guarded by a
  test after they silently drifted). `SOURCE_PROVIDERS`
  (`frontend/src/api/sites.ts`) is one such list — it now covers all six
  collectors and is itself guarded by
  `tests/unit/test_frontend_manager_types.py`, but nothing stops a future
  hand-maintained list elsewhere from drifting the same way this one once
  did.
- Every backend function and `tools/` script has a docstring now
  (convention 8, `docs/notes/2026-09-refactor-plan.md` Phase 10); the
  frontend was not part of that pass and still follows its own,
  lighter-weight commenting convention.

---

## 12. Glossary

| Term | Meaning |
|---|---|
| **Collector** | A scheduled process that reads one vendor manager type and ingests what it finds. One CronJob per manager type. |
| **Provider** | The code implementing `ServerInventoryProvider` for a vendor. Lives in `infrastructure/providers/<vendor>`. |
| **`ProviderServer`** | The vendor-neutral DTO a provider emits — flatter than the domain `Server`, already normalised, not yet correlated. |
| **Manager type** | How a server is reached (`UCS_CENTRAL`, `INTERSIGHT`, `REDFISH_STANDALONE`, `KUBEVIRT`, …). Distinct from **vendor**, which is who built it. |
| **`source_provider`** | Which collector found a given server. Filterable in the UI. |
| **Zone**, **conf type** | A server's availability zone (`az1`/`az2`/`az3`, set only by an admin) and hardware configuration type (`c203`, `c2.1`; read from the name unless an admin overrides it). Both empty until set (ADR-0074). |
| **Switch pair** | Two ACI leaves or fabric interconnects, in either order, mapped to a zone by an admin (ADR-0075). |
| **Site** | A location, identified by a short code embedded in server hostnames (`ocp4-prod-**tlv**-infra-01`). Configured via `INVENTORY_SITES`. |
| **Conf** | A server configuration (spec): model, CPU, memory, drives, GPUs and adapters. Read from the `confs` collection, which another system writes (ADR-0061). |
| **Classification** | Deciding what a server *is* (`HOSTED_CLUSTER`, `MCE`, `UPI`, `UNCLASSIFIED`) from declarative rules. |
| **`policy_key` family** | A set of health policies competing for one winner, so a scoped policy can *replace* a global default rather than firing alongside it. |
| **Specificity** | Scope precision as powers of two (`site:4 + manager:2 + vendor:1`), so a more specific scope strictly outranks a less specific one. |
| **Service profile** | UCS's logical server definition. **The source of a UCS server's real name** — `computeBlade.name` is empty in practice. |
| **IMM** | Intersight Managed Mode. Servers Intersight manages directly, as opposed to `UCSM`-mode servers that UCS Central owns. |
| **VM host** | `Server.vm_host`: the cluster and node a KubeVirt VM runs on, as names. Resolved to the node's own server record only by `GET /servers/{id}/vm-host` (ADR-0059). |
| **PARTIAL run** | Exit code 3: some servers were written, but the run did not see the whole fleet or could not map a server. |
| **`Server.reachable`** | `False` when a provider could not reach a server's management endpoint this run. Hardware/network fields carry forward unaffected — see `unreachable_since` and `docs/dell-collectors.md`'s "Collection flow", 2026-09-10 update. Written by `OPENMANAGE`, `REDFISH_STANDALONE` (stub documents) and, via an unauthenticated probe, `ONEVIEW` (ADR-0037); and by any provider for a server whose record failed to map (`COLLECTION_ERROR`, ADR-0062); `KUBEVIRT` only that way, never for a facade fault (ADR-0058). |
| **`Server.unreachable_reason`** | Why `reachable` is `False`: `network_unreachable`, `auth_rejected`, `tls_error`, `timeout`, `protocol_error`, `not_an_idrac` or `collection_error`. Set and cleared together with `unreachable_since` (ADR-0037). |
| **`Server.unreachable_detail`** | The failed collection's cause in words (`mapping hardware: KeyError: 'processorCount'`); `null` when reachable (ADR-0062). |
| **`Server.listed_at`** | The last time any manager listed the server, reachable or not. Unlike `last_seen_at` it does not freeze for an unreachable server; `tools.prune_servers` deletes on it (ADR-0037). |
| **UCSPE** | Cisco's free UCS Platform Emulator — the test target that validated the UCS collector. |
| **PVA** | Intersight Private Virtual Appliance: on-prem Intersight, the only form reachable from an air-gapped site. |
| **nodes-status job** (membership job) | A scheduled process, deployed by the `deploy/helm/nodes-status` chart, that runs *inside* an OpenShift cluster and reports which servers that cluster is using. Two sources, `nodes` and `agents`. Not a collector: it reads no vendor and writes only `Server.openshift` (ADR-0024). |
| **`OpenShiftState`** | Whether a cluster holds a server: `AVAILABLE` (nothing does — the default, and the only state reached by absence), `INSTALLED` (a cluster does), `INSTALLED_TO_INVENTORY` (an MCE holds it but no cluster does — the spare pool). Distinct from **classification**, which is what the *name* claims. |
| **MCE hub** | A multicluster-engine cluster that provisions and manages other clusters. Runs both `nodes-status` jobs: `agents` for the fleet it manages, `nodes` for its own hardware. |
| **Agent** | The `agent-install.openshift.io` custom resource an MCE creates per discovered host. Bound to a cluster or unbound; the `agents` job reads these. |
| **ACI** | Cisco Application Centric Infrastructure: the data-centre fabric the Dell servers are cabled to. A **fabric** is one ACI domain; a server's fabric comes only from `INVENTORY_ACI_SITE_FABRIC_MAP` (ADR-0073). |
| **Leaf** | An ACI top-of-rack switch a server's NIC plugs into; `leaf_dn` is its `topology/pod-<N>/node-<id>` DN. |
| **AEP** | Attachable Entity Profile: the ACI object tying a leaf port to its VLAN domains. `Server.aci.nics[].mode` is derived from its name (`access` if it contains "access", else `trunk`). |
| **vPC** | Virtual port-channel: one server's NICs bundled across a pair of leaves; `vpc_policy` is the port's policy group, stored as the fabric names it. |
| **BCS** | The internal REST backend in front of the ACI controllers that the ACI job queries (`/leaf_port_by_mac` and `/mac_location`, rate-limited, and `/interface_info`). |
| **Reconcile (membership)** | Each run claims what its cluster reports *and frees what it does not*, scoped to the servers already naming that cluster. Nothing in Kubernetes reports a removal, so this is the only thing that returns a server to `AVAILABLE`. |
