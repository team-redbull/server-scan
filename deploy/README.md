# Deployment

Three Helm charts. `helm/server-scan` is the platform — API, frontend,
an optional MCP server, an optional "Run job" RBAC, the two prune CronJobs, an optional monthly
warranty-sync CronJob (ADR-0070), an optional 5-minute rename-fleet CronJob (ADR-0071) and an optional weekly
ACI leaf-port CronJob (ADR-0073). `helm/server-scan-collectors`
holds every collector CronJob (ADR-0060): one release beside the platform for the vendor collectors, and one in
every KubeVirt cluster for its VMs. This document covers both. `helm/nodes-status` is the pair of jobs that
run *inside* every OpenShift cluster to report what it is using, one
release per cluster; it has its own README, and the section below says
why it is separate.

There used to be a parallel set of plain OpenShift YAML under
`openshift/`. It was removed rather than maintained: it held the same
five resources as the chart's templates, with nothing checking the two
agreed, and they had already drifted — a change to the collector's
credential handling had to be made twice and only landed fully in one.
`helm template` covers the "I want plain YAML" case on demand:

```bash
helm template server-scan deploy/helm/server-scan \
  -f my-values.yaml > manifests.yaml
```

and both ArgoCD and Flux render Helm natively, so a GitOps setup needs no
pre-rendered copy either. The production deployment is exactly that:
`team-redbull/redbull-platform` holds a copy of this chart under
`gitops/charts/server-scan`, and CI's `deploy` job keeps it current —
templates and files synced verbatim, image tags and `appVersion` pinned to
each release — so a green push to `main` reaches the cluster on its own
(ADR-0031). Only that repo's `values.yaml` is hand-maintained. The collectors
chart is **not** synced by CI: its copy under `gitops/charts/server-scan-collectors`
is upgraded by hand, after server-scan (["Upgrading the collectors"](#upgrading-the-collectors-adr-0060)).

## Scope

The chart deploys the API and — since 0.2.0 — optionally
the frontend, MongoDB and Redis; the collectors are `helm/server-scan-collectors` (ADR-0060). Which of those it stands up is four
independent switches, so a deployment picks its own shape:

| Value | Default | What it adds |
|---|---|---|
| *(always)* | — | API Deployment/Service/Route/ConfigMap |
| `frontend.enabled` | `false` | The React SPA (Deployment/Service/Route) |
| `mongodb.enabled` | `false` | A bundled MongoDB (Bitnami subchart) |
| `redis.enabled` | `false` | A bundled Redis (Bitnami subchart) |

**Both databases stay off by default**, because the original reasoning
still holds for a real production estate:

- MongoDB is the system of record and, in a real air-gapped production
  estate, is expected to already exist as an operated service (with its
  own backup, replication, and upgrade story) that this platform is
  pointed at — not a database this application owns the lifecycle of.
- Redis is an ephemeral cache; a small in-cluster instance is reasonable,
  but is equally fine to omit — every read path degrades to MongoDB on a
  cache miss or a Redis outage (`app.infrastructure.redis`), so Redis is
  never a hard dependency for this platform to run.

What bundling exists for is the case that reasoning does not cover: a lab,
a demo or a small site with no operated MongoDB/Redis to point at. Turning
`mongodb.enabled` on means this chart owns the lifecycle of the platform's
only durable state, backups included — a deliberate trade, not a default.

Each database is resolved on its own, so all four combinations render:

```bash
# Neither — the default. Both URIs come from db.secretName.
helm template server-scan deploy/helm/server-scan

# Both, plus the UI and the fake-data collector: a self-contained demo.
helm install si deploy/helm/server-scan \
  --set mongodb.enabled=true --set mongodb.auth.rootPassword=... \
  --set 'mongodb.auth.passwords[0]=...' \
  --set redis.enabled=true --set redis.auth.password=... \
  --set frontend.enabled=true --set route.host=scan.apps.example.com \
  --set backend.cursorSecret=... \
  --set recheck.credentialsSecret=si-collectors-collector-credentials
helm install si-collectors deploy/helm/server-scan-collectors \
  --set collectors.fake.enabled=true --set config.existingConfigMap=si-api-config \
  --set db.secretName=si-bundled-db --set db.cursorSecretName=si-cursor-secret

# Redis only, against an operated MongoDB.
helm install si deploy/helm/server-scan \
  --set redis.enabled=true --set redis.auth.password=...
```

For whichever database is **not** bundled, the connection string arrives
via a `Secret` (`db.secretName`, default `server-scan-db`, keys
`mongo-uri` / `redis-uri`). Two ways to get it there, picked per release:

- **Set `db.mongoUri` / `db.redisUri` in values** and this chart renders
  that Secret itself (`templates/db-secret.yaml`) — nothing to provision
  outside `helm install`/`helm upgrade` or an ArgoCD sync. That's
  plaintext in values, so it's the right call only where the values
  file's own storage is already trusted for secrets (a private, air-gapped
  Git repo, say) — not a public or shared one.
- **Leave them blank** and provision the Secret yourself (a secrets
  operator, or `oc create secret`) — this chart only consumes it, same as
  before.

A bundled database is rendered into the chart's own `<release>-bundled-db`
Secret instead (and `mongoUri`/`redisUri` are ignored for that half —
`mongodb.enabled`/`redis.enabled` always win); the two Secret names are
deliberately different so bundling one database never collides with a
`server-scan-db` an operator owns.

**`db.dbName` (default `server-scan`) is which database `INVENTORY_MONGO_URI`'s
connection is actually used against.** The API selects it explicitly by
name (`app.infrastructure.mongodb.client`) rather than reading it out of
the URI's own path segment, so a URI whose path says something else is
silently ignored — `db.dbName` is what matters. Set it to whatever
database name your MongoDB instance actually uses for this app. The
`nodes-status` chart has the same value, under the same name, and it must
agree — both write into the same database.

**Set the bundled passwords explicitly.** Left blank, the Bitnami subchart
generates one — and `helm template`, which is how Argo CD renders this
chart, has no `lookup`, so a generated password is re-minted on every sync
while the database keeps the first one.

**Do not commit them.** For anything beyond a throwaway install, set
`mongodb.auth.existingSecret` / `redis.auth.existingSecret` and let a
secrets operator own the Secret. That changes where the *connection string*
comes from too: the chart never sees the password, so it cannot compose a
URI around it, and it falls back to `db.secretName` for that database. One
Secret then carries both — the subchart's own key
(`mongodb-root-password` + `mongodb-passwords`, or whatever
`redis.auth.existingSecretPasswordKey` names) and the `mongo-uri` /
`redis-uri` the API reads:

```bash
oc create secret generic server-scan-db \
  --from-literal=mongodb-root-password='...' \
  --from-literal=mongodb-passwords='...' \
  --from-literal=redis-password='...' \
  --from-literal=mongo-uri='mongodb://server-scan:...@server-scan-mongodb:27017/server-scan?authSource=server-scan' \
  --from-literal=redis-uri='redis://:...@server-scan-redis-master:6379/0'
```

Air-gapped installs need the subcharts vendored: `helm dependency update
deploy/helm/server-scan` on a connected machine, then commit the
resulting `charts/*.tgz`. Note that Bitnami's charts default their image
to `:latest`; `values.yaml` says how to pin one.

## Image tags

Both images default to the chart's `appVersion` — a real release like
`11.0.2`, published by CI as `X.Y.Z` with no leading `v`
(docker/metadata-action's `{{version}}` strips it, so the git tag `v11.0.0`
becomes the image tag `11.0.0`). Upgrading is a bump of `appVersion`, or of
`backend.image.tag` / `frontend.image.tag` to override one image.

**Do not point these at `latest`.** It reads as "always current" and is the
opposite: `pullPolicy: IfNotPresent` means a node that already holds a
`latest` layer never pulls it again, so the cluster keeps running the first
build it ever saw — through a pod delete, a rollout and every later release.
That is not hypothetical here; it is how this chart's first deployment
failed. A pinned tag also gives GitOps something to diff and roll back,
which a floating one cannot.

## The frontend

`frontend.enabled` deploys the SPA image CI already publishes. The SPA
calls the API same-origin — `frontend/src/api/client.ts` sets no base URL
— so both halves must answer on one hostname.

**Exactly one Route exists either way**: the frontend's when
`frontend.enabled`, the API's otherwise. With the frontend on, the SPA's
own nginx forwards `/api/` and `/health/` to the API Service in-cluster
(`frontend-api-proxy-configmap.yaml`, mounted into
`/etc/nginx/api-proxy.d`, which the image's `nginx.conf` includes), so the
API needs no Route of its own. This replaced a set of five path-scoped API
Routes on 2026-09-12, at the operator's request.

**One Route does not mean one path.** The Route's only job is getting
traffic into the cluster; nginx decides what belongs to the API. These
are forwarded today, all on the single hostname:

| Path | Serves |
|---|---|
| `/api/` | the REST API the SPA calls |
| `/health/` | liveness and readiness, which the SPA's status page reads |
| `/metrics` | Prometheus exposition, readable in a browser |
| `/docs`, `/redoc` | the OpenAPI pages |
| `/openapi.json` | the document those pages fetch |

**To expose another one, add a `location` block to
`frontend-api-proxy-configmap.yaml`** — there is no Route to create and
no hostname to pick. It is an explicit list rather than a catch-all only
because the SPA owns `/` and has client-side routes of its own
(`/servers`, `/rules`, `/health-policies`) that must not be proxied.

`/docs` and `/redoc` load their JavaScript from the image (`/api/docs-assets`, ADR-0040), so they
render on an air-gapped cluster (the proxy's `/api/` and `/health/` locations are `^~` so the SPA's static-file regex cannot capture `/api/docs-assets/*.js`); `/openapi.json` is regenerated from the routes on every release.

**`route.host` is no longer mandatory with the frontend on.** One Route
means an OpenShift-generated hostname works; set `route.host` when you
want a specific one.

## The MCP server (ADR-0054)

`mcp.enabled: true` (default false; needs `frontend.enabled`) adds a `<release>-mcp` Deployment and Service
running `python -m tools.mcp_server --http` from the API image, and a `/mcp` location in the frontend's nginx
proxy, so Claude Code connects at `https://<route host>/mcp` with no second Route. It holds no database access or
credentials: it calls `<release>-api` with each caller's own `Authorization` header. Values: `mcp.replicaCount`
(2), `mcp.port` (8090), `mcp.resources`. The key is read with `default`, so the Deploy job's `values.yaml` need
not carry it.

## Warranty (ADR-0070)

Each chart is configured on its own; an absent block means warranty off. In `server-scan` (the API's
"Fetch now" and the monthly sync):

```yaml
warranty:
  mongoUri: "mongodb://user:pass@host:27017"   # rendered into the Secret <release>-warranty-db
  existingSecret: ""                            # or a Secret you manage (preferred in production)
  existingSecretKey: mongo-uri
  database: MongoDB-Nitur
  collection: warranty-excel-new
  expiringDays: 90                              # "Expiring soon" window in the UI
  sync:
    enabled: true
    schedule: "0 4 1 * *"                       # monthly CronJob <release>-warranty-sync
    backoffLimit: 2
    activeDeadlineSeconds: 1800
```

`INVENTORY_WARRANTY_*` reaches every pod that gets the database settings (the API for "Fetch now", the
prunes, the sync).

`server-scan-collectors` reads nothing from the server-scan release, so it works in another cluster too. Its
collectors look up the warranty of a server they create; give them the URI one of two ways:

```yaml
warranty:
  mongoUri: "mongodb://user:pass@host:27017"   # rendered into <fullname>-collector-warranty-db
  existingSecret: ""                            # or a Secret in this namespace (the hub may name
  existingSecretKey: mongo-uri                  #   server-scan's own server-scan-warranty-db)
  database: MongoDB-Nitur
  collection: warranty-excel-new
```

Neither set: the collectors skip the lookup and a new server gets its warranty at the next sync or "Fetch
now". The two Secrets have different names, so both releases can render one in the same namespace. A
KubeVirt release needs nothing: VMs have no warranty. Use a read-only MongoDB user on that collection.
**Enable it after the collectors release runs the same image** (an older collector drops the field when it
rewrites a server), then **run `warranty-sync` once from the Jobs page**: until the first sync, existing
servers show no warranty. The sync covers physical servers only, writes a
server only when its warranty changed, and is on the Jobs page ("Run job" recovers a failed month).

## Fleet rename sweep (ADR-0071)

Every 5 minutes `<release>-rename-fleet` sends free (`AVAILABLE`, not in maintenance, not reserved, reachable)
Dell servers from OpenManage (by iDRAC IP) and Cisco servers from UCS Central (by service-profile name) whose
name is not `ocp-c<conf_id><marker>-mtl-<site>-<serial>` and contains none of `renamer.job.skipNameContains`
(default `-mce-,-seed-`, re-checked just before each chunk is sent) to the renamer service, which matches the hardware to
a conf and picks the name. Renders only when `url` and credentials (username and password, or
`existingSecret`) are set. The job runs with `INVENTORY_AUTH_ENABLED=false`, so no AD settings reach it:

```yaml
renamer:
  url: "https://renamer.example"
  username: "svc-renamer"            # rendered into the Secret <release>-renamer-credentials
  password: "..."
  existingSecret: ""                 # or a Secret you manage, keys below
  existingSecretUsernameKey: username
  existingSecretPasswordKey: password
  verifyTls: true                    # false = no certificate check
  caPem: ""                          # or keep true and paste the CA's PEM (caPem: |, BEGIN to END);
                                     #   rendered into the ConfigMap <release>-renamer-ca
  caConfigMap: ""                    # or name an existing ConfigMap (wins over caPem), e.g. one with
  caConfigMapKey: ca-bundle.crt      #   config.openshift.io/inject-trusted-cabundle
  job:
    enabled: true
    suspend: false
    schedule: "*/5 * * * *"
    reportOnly: true                 # the renamer's dry_run; set false for real renames
    cooldownHours: 24                # an answered server is not sent again for this long
    maxPerRun: 50                    # servers sent per run; the rest wait for the next run
    skipNameContains: "-mce-,-seed-" # a name containing any of these (any case) is never sent
    chunkSize: 5                     # servers per HTTP request (the renamer's route limit is 300 s)
    runBudgetSeconds: 540            # no new chunk after this; one chunk can take up to 310 s
    backoffLimit: 0
    activeDeadlineSeconds: 900
```

Each answered server gets a `RENAME_REQUESTED` event (Events page) with the outcome: `would_rename` (dry run),
`renamed`, `unchanged` (already that name), `conf_mismatch` (no conf matches; the nearest confs are in the event, a human decides) or
`failed`. Start report-only, read those events, then set `reportOnly: false`. The new name shows after the next
collector run (`SERVER_RENAMED`). A timed-out request is `failed`, never re-sent (the renamer may have acted); a
renamer that is down or a server its answer left out writes no event and is retried 5 minutes later. **Do not roll
the API back past this release once the job has run**: an older API cannot decode `RENAME_REQUESTED`. **Debugging** (Jobs page → `rename-fleet` → a run's log, or `oc logs job/<job>`), one line each, in order:
`rename_fleet.started` (dry run, URL, TLS, chunk size, cap, cooldown, budget, skip list) → `rename_fleet.selected` (every
count, why each skipped server was skipped, and `to_send`: name and the iDRAC IP or profile sent) →
`renamer.request` / `renamer.batch` (one HTTP call: identities, status code, seconds) → `rename_fleet.server`
(one per server: `outcome`, `name_to`, `conf_id`, `error`, `nearest_confs`; a warning when not renamed) →
`rename_fleet.completed` (counts, `duration_seconds`, `skipped_examples`: up to 10 names per skip reason). A whole
request that failed is `renamer.batch_failed` (connect error, 401, 5xx, bad body) or `renamer.batch_unanswered` (timed
out after sending); `rename_fleet.dropped_on_recheck` is a server reserved or paused between selection and sending.
Exit code 3 (some server failed or unsent) marks the Job failed in the Jobs page; the next run is 5 minutes later.

## Running a CronJob from the UI (ADR-0055)

`jobTrigger.enabled` (default **true**; an absent key counts as true, so the Deploy job's `values.yaml` gets it without carrying it; set `false` to remove the ServiceAccount, Role and catalog) lets an admin start a collector or prune CronJob from the UI's **Jobs** page, like
`oc create job --from=cronjob/<name>`, and read its pods' logs there (in a card over the page). Each job shows its `enabled` flag from `values.yaml`, read from a `<release>-jobs-catalog` ConfigMap the chart renders and mounts (a switched-off job renders no CronJob, so the cluster alone cannot list it). It adds a `<release>-api`
ServiceAccount, mounts its token into the API pod (`automountServiceAccountToken` is otherwise `false`) and
binds a Role **in the release namespace only**: `cronjobs` get/list, `jobs` get/list/create, `pods`
get/list, `pods/log` get. It sets `INVENTORY_JOBS_BACKEND=kubernetes` and `INVENTORY_JOBS_NAMESPACE` (downward
API). Only CronJobs labelled `server-scan.io/triggerable: "true"` can be run: the two prune jobs, the warranty sync and the rename sweep of this chart and
the collectors of a `server-scan-collectors` release **in the same namespace** (`triggerable: true`, its default),
never the `nodes-status` jobs or a KubeVirt cluster's collectors (ADR-0060). The catalog names only this chart's own jobs: this
chart cannot read the collectors release's values, so a collector switched off there is simply absent from the page. `server-scan.io/trigger-warning` on a CronJob is the
text of the UI's confirm dialog (set on `openmanage`, `aci` and both prunes). The API pod can then create Jobs in its
namespace; read the trade-off in ADR-0055 before enabling it.

## Container security

The image (`Containerfile`, repo root) runs as a fixed non-root UID as a
sane local default, but nothing here pins `runAsUser` — OpenShift's
`restricted-v2` SCC assigns a UID from the namespace's allocated range at
admission time, and the image writes nothing to disk at runtime (all
logging is to stdout), so it runs correctly under whatever UID the SCC
assigns without an `anyuid` grant.

### The arbitrary UID trap, which cost a release to find

**An image that runs perfectly under `podman run` can still fail under
OpenShift**, and the error will not mention permissions. Both images hit a
version of this on their first ever deployment; both fixes are one line in
their Containerfile, and neither is obvious from a local run.

**The API image: `useradd -d /app` makes `/app` mode `0700`.** `WORKDIR`
then reuses that directory and `COPY` puts root-owned files inside an
unreadable parent. As UID 1001 — which every local `podman run` uses,
because the image says `USER 1001` — that is invisible. OpenShift assigns
an arbitrary UID with **GID 0**, `0700` denies it the working directory,
Python's cwd entry resolves to a directory it cannot read, and
`uvicorn app.main:app` dies with:

```
ModuleNotFoundError: No module named 'app'
```

An import error that says nothing about permissions and sends you looking
at `PYTHONPATH`. The fix is Red Hat's own convention, applied after every
`COPY`:

```dockerfile
RUN chgrp -R 0 /app && chmod -R g=u /app
```

Group 0 with group permissions mirroring owner is what makes an image work
under *any* assigned UID. To reproduce locally, run as a UID that is not
the owner and put it in group 0 — `podman run --user 12345:0 <image>` — not
the plain `podman run` that passes.

**The frontend image: `ubi9/nginx-124` is an S2I *builder* image.** Its own
CMD runs `$STI_SCRIPTS_PATH/usage`, which prints "This is a S2I rhel base
image", exits 0, and never starts nginx. A Containerfile that sets no CMD
inherits that, so the container CrashLoopBackOffs with a help message and
no error at all. It needs an explicit `CMD ["nginx", "-g", "daemon off;"]`.

### Image tags, and why not `latest`

Both images default to the chart's `appVersion` — a real release. `latest`
reads as "always current" and with `pullPolicy: IfNotPresent` is the
opposite: a node that already holds a `latest` layer never pulls it again,
not on a pod delete, not on a rollout, not after a new release. A cluster
here kept a v10-era API for hours after 11.0.0 published a working one, and
deleting the pods would not have changed it. See "Image tags" above.

## Metrics, and getting them into OpenShift's Observe page

The API's `/metrics` carries the HTTP metrics plus the fleet gauges of
ADR-0029 — `server_scan_servers_stale`, `server_scan_collector_last_seen_
timestamp_seconds`, `server_scan_cluster_last_reported_timestamp_seconds`,
`server_scan_servers_by_health` and friends. Those are the only things
in this platform that can say a collector or a cluster's membership job
has *stopped*, because a CronJob pod is never scraped. Beside them:
`server_scan_policy_active{policy_key}` says *what* is wrong across the
fleet, `server_scan_servers_partial` says which collector is reaching
servers but not fully reading them, and
`server_scan_collector_last_run_*` carry each collector's most recent
run — duration, servers fetched, errors, and whether it exited PARTIAL —
so a degraded run shows up in minutes rather than after the stale window.
`server_scan_duplicate_name_groups`/`_servers` count servers sharing a
name — a real platform bug or an estate-side naming collision either way
(docs/adr/0016's duplicate-server investigation); no alert ships on
these yet, since a collision isn't inherently urgent.

`server_scan_membership_last_run_*` (ADR-0029's 2026-09-24 update) carry
each `nodes-status` job (`nodes`/`agents`)'s most recent run — observed,
matched, unmatched hostnames, duration, and whether it exited PARTIAL —
the same shape as the collector run gauges above, and written even when
every hostname was unmatched, which `server_scan_cluster_last_reported_
timestamp_seconds` cannot see (that gauge only moves when a membership
changes, so on a stable cluster it ages for days and is not a liveness
signal).

The chart ships the two Prometheus Operator objects for them:

```yaml
metrics:
  serviceMonitor:
    enabled: true          # scrapes <release>-api's Service, path /metrics
  prometheusRule:
    enabled: true          # ServerScanCollectorSilent, ServerScanCollectorRunStale, ServerScanServersStale,
                           # ServerScanClusterSilent, ServerScanCollectorRunPartial,
                           # ServerScanFleetSnapshotFailing, ServerScanMembershipRunSilent,
                           # ServerScanMembershipUnmatched, ServerScanLoginDependencyFailing,
                           # ServerScanLoginSlow, ServerScanAvailableRecheckFailing,
                           # ServerScanServersWithoutRaid (OpenManage, standalone Redfish and Cisco UCS servers with no RAID 1 for the OS; Unknown ones are not counted),
                           # ServerScanApiReplicasUnavailable, ServerScanApiDown,
                           # ServerScanApiScrapeDown, ServerScanApiRestarting (default leaf mode, on
                           # `up` / process_start_time_seconds); evaluationScope: thanos-ruler uses
                           # kube-state-metrics for those and adds ServerScanPodWaiting,
                           # ServerScanPodOOMKilled, ServerScanApiMemoryNearLimit and every
                           # ServerScanFrontend* alert (the frontend ones while frontend.enabled),
                           # see "API and frontend pod rules",
                           # ServerScanAuditRetentionBehind (only while the retention job is
                           # enabled, not report-only and retentionDays > 0)
    evaluationScope: leaf-prometheus   # or thanos-ruler, see "API and frontend pod rules"
    staleServersThreshold: 10
    silentForSeconds: 21600            # vendor collectors only — 2x their 3h schedule
    membershipSilentForSeconds: 1800   # nodes-status jobs only — 2x their 15min schedule
    membershipUnmatchedThreshold: 0
    auditRetentionSlackDays: 14        # ServerScanAuditRetentionBehind: retentionDays + this
    loginDependencyFailureRatio: 0.2   # LDAP / AD API / vendor-recheck failure fraction over 10m
    loginSlowSeconds: 3                # POST /auth/login p95
    podRestartsThreshold: 3            # restarts in 30m before ServerScanApiRestarting (and the frontend one, thanos-ruler mode) fires
    podMemoryLimitRatio: 0.9           # memory limit fraction for ServerScan*MemoryNearLimit (thanos-ruler mode only)
```

**`silentForSeconds` and `membershipSilentForSeconds` are two separate
values on purpose.** The vendor collectors (`collectors.*.schedule`,
default every 3h) and the `nodes-status` membership jobs
(`nodes.schedule`/`agents.schedule`, default every 5min) run on very
different cadences, and a single shared threshold cannot fit both: sized
for the collectors (12h) it tolerates 48 missed membership-job runs
before `ServerScanClusterSilent`/`ServerScanMembershipRunSilent` fire —
this bit a real deploy (a `helm template` failure was the easy half of
it; the threshold mismatch was the part worth catching before it shipped
quietly wrong). Change the collector one if you change
`collectors.*.schedule`; change the membership one if you change
`nodes.schedule`/`agents.schedule` in the separate `nodes-status` chart.

Both are **off by default** because they need the `monitoring.coreos.com`
CRDs, which vanilla Kubernetes lacks. On OpenShift the CRDs always exist —
but **user-workload monitoring is off by default**, and a ServiceMonitor
nothing scrapes is the same as none. Three things have to be true on the
cluster, none of which this chart can do for you because they live in the
`openshift-monitoring` namespaces:

1. **Enable user-workload monitoring**, once per cluster. This chart does
   not do it: `cluster-monitoring-config` is a cluster-wide setting in
   `openshift-monitoring` (it also holds remote-write and retention), so it
   belongs to whatever configures the cluster, not to an application chart.
   The minimal form is:

   ```yaml
   apiVersion: v1
   kind: ConfigMap
   metadata:
     name: cluster-monitoring-config
     namespace: openshift-monitoring
   data:
     config.yaml: |
       enableUserWorkload: true
   ```

   Either way, the `openshift-user-workload-monitoring` namespace then
   gains a Prometheus that scrapes every `ServiceMonitor` in every user
   namespace, and the metrics appear under **Observe → Metrics** in the
   console with the `server-scan` project selected.

2. **Remote-write to your own Prometheus/Thanos**, if you want them
   there too — same mechanism, the *user-workload* ConfigMap:

   ```yaml
   apiVersion: v1
   kind: ConfigMap
   metadata:
     name: user-workload-monitoring-config
     namespace: openshift-user-workload-monitoring
   data:
     config.yaml: |
       prometheus:
         remoteWrite:
           - url: "https://thanos-receive.example.com/api/v1/receive"
             # writeRelabelConfigs keeps the payload to this app; drop it
             # to forward every user-workload metric on the cluster.
             writeRelabelConfigs:
               - sourceLabels: [__name__]
                 regex: "server_scan_.*|http_request.*|cache_operations_total|mongo_ping_failures_total"
                 action: keep
   ```

   Auth (`basicAuth`, `authorization`, `tlsConfig`) goes under the same
   entry, per the OpenShift docs for `remoteWrite`; the Secret it references
   must be in `openshift-user-workload-monitoring`.

3. **Nothing on the ServiceMonitor side.** OpenShift's user-workload
   Prometheus needs no selector label, which is why
   `metrics.serviceMonitor.labels` is empty by default.

Step 1 is outside this chart (it rendered `cluster-monitoring-config` until it was removed); step 2 is not
configured on the sandbox.

**Before pushing a change to this chart, dry-run it against the cluster:**

```bash
helm template server-scan deploy/helm/server-scan -n server-scan \
  --set metrics.prometheusRule.enabled=true | oc apply --dry-run=server -f -
```

`helm lint` and `helm template` check syntax; the server-side dry-run
runs every admission webhook, including OpenShift's PromQL parser for
`PrometheusRule`s. A missing value renders as nothing and passes the
first two — it has — and only the webhook catches it.

**Query the `server_scan:` recording rules, not the raw gauges.** Every
API replica exports the same fleet-wide gauges, so the raw series come
back once per pod. The `PrometheusRule` records one de-duplicated series
per gauge — `server_scan:servers_stale:max`, `server_scan:servers:max`,
`server_scan:servers_by_health:max`, and so on — plus ages that need
no arithmetic, `server_scan:collector_silent_seconds`,
`server_scan:cluster_silent_seconds`,
`server_scan:membership_run_silent_seconds` and
`server_scan:audit_oldest_event_age_seconds`. Type `server_scan:` in Observe →
Metrics and autocomplete lists them. The alerts read these too; an alert
on a raw series would fire once per replica.

**Login and external-call rules (ADR-0042).** Unlike the fleet gauges these come from per-request
counters and histograms, so the `server-scan.auth.rules` group *sums* across replicas:
`server_scan:auth_logins:rate5m{outcome}`, `server_scan:login_duration_seconds:p95`/`:p99` (the
login route alone, since a fleet-wide latency panel hides a few slow logins),
`server_scan:dependency_calls:rate5m{dependency,outcome}`,
`server_scan:dependency_call_duration_seconds:p95`/`:p99` and
`server_scan:dependency_failure_ratio:rate10m` for `dependency` = `ldap`, `ad_api` and
`vendor_<manager>` (`POST /servers/available`'s live recheck). `ServerScanLoginDependencyFailing`
and `ServerScanAvailableRecheckFailing` fire on that ratio, `ServerScanLoginSlow` on the login p95;
all three read their thresholds with `default`, so a values file that predates them still renders.
The matching log lines (`ldap.bind_failed`, `ad_api.attempt_failed`, `available.recheck_failed`)
carry the `reason`.

**Audit retention and ingest-skip rules (ADR-0044, ADR-0045).** Fleet-style, `max`ed across replicas:
`server_scan:audit_events:max`, `server_scan:audit_events_by_actor:max` and
`server_scan:audit_events_by_actor_24h:max` (`{actor_type, actor}`: USER, TOKEN or SYSTEM, and the AD login name,
token id or job name), `server_scan:audit_oldest_event_age_seconds` (about 0 while there are
no events), `server_scan:collector_last_run_servers_unchanged:max{source_provider}` and
`server_scan:collector_last_run_unchanged_ratio` (unchanged / fetched, only where fetched > 0).
`ServerScanAuditRetentionBehind` (group `server-scan.audit`, warning, for 6h) fires when the oldest
audit event is older than `collectors.auditRetention.retentionDays` plus
`metrics.prometheusRule.auditRetentionSlackDays` (default 14): the `prune-events` CronJob is not
running, failing or suspended; read the newest Job's logs for `audit_retention.failed`. It is rendered
only when that CronJob is enabled, **not** report-only and `retentionDays` > 0, because a report-only
job deletes nothing; a values file without `collectors.auditRetention` therefore renders no alert.
**Expect it to fire once** after you set `reportOnly: false` if the trail already holds events older than the
window plus slack: it clears when the first weekly runs (up to 1M events each) have drained the backlog.

**Events per user (by name).** `server_scan_audit_events_by_actor` and `..._24h` (recording rules
`server_scan:audit_events_by_actor:max` and `server_scan:audit_events_by_actor_24h:max`) feed the "Events per user"
panels. They carry usernames as metric labels (AD logins, `api-token-admin|viewer|auditor`, system jobs such as
`ingestion`, `prune` and `openshift:<cluster>`), so anyone who can open the Grafana datasource can see which users
did how many audited actions, although the audit trail itself is admin/auditor only. The all-time count is
recomputed at most every 5 minutes.

**API and frontend pod rules.** Groups `server-scan.pods.rules` (recording) and `server-scan.pods` (alerts, all
warning) depend on `metrics.prometheusRule.evaluationScope`, default `leaf-prometheus`; a values file without
the key renders leaf. Deliberately **not** alerted in either mode: a single restart, one pod's `up` flapping,
and CPU (neither Deployment has a CPU limit).

| Rule | `leaf-prometheus` (default) | `thanos-ruler` |
| --- | --- | --- |
| PrometheusRule label | `openshift.io/prometheus-rule-evaluation-scope: leaf-prometheus` (not duplicated if already in `metrics.prometheusRule.labels`) | none |
| `server_scan:api_replicas_available:ratio` | `count by (namespace) (up{job="<rel>-api"} == 1) / backend.replicaCount` (Helm injects the count) | `kube_deployment_status_replicas_ready / kube_deployment_spec_replicas` |
| `server_scan:api_container_restarts:increase30m` | `changes(process_start_time_seconds{job="<rel>-api"}[30m])` | kube-state-metrics container restarts |
| `ServerScanApiReplicasUnavailable` (15m) | ratio < 1 | ready < desired |
| `ServerScanApiDown` (5m) | `absent_over_time(up{...}[10m])`: no API target at all | ready == 0 while desired > 0 |
| `ServerScanApiScrapeDown` (10m) | yes (`up`) | yes (`up`) |
| `ServerScanApiRestarting` (5m) | above `podRestartsThreshold` | above `podRestartsThreshold` |
| `ServerScanPodWaiting`, `ServerScanPodOOMKilled`, `ServerScanApiMemoryNearLimit` and the memory recording rule | not rendered | yes (kube-state-metrics, cAdvisor) |
| `ServerScanFrontend*` and `server_scan:frontend_*` | not rendered | yes, while `frontend.enabled` |

**Why leaf is the default.** An unlabeled user-workload PrometheusRule is evaluated by Thanos Ruler, which
may have no Alertmanager and no remote-write configured; its results then go nowhere, and nothing in
`oc get prometheusrule` shows it (on the operator's cluster the dashboard stayed empty for 20 days). The
labeled rule is evaluated by the user-workload ("leaf") Prometheus, whose alerts reach the cluster
Alertmanager. The trade-off: that Prometheus scrapes only user namespaces, so it has the app's own series
(`up`, `process_start_time_seconds`, `server_scan_*`, `http_request*`, `auth_logins_*`, `dependency_call_*`)
but no `kube_*` or `container_*` series, which is why leaf mode drops the pod-state and memory rules. The
frontend is nginx and exports no metrics, so it has no leaf-visible data and no frontend rules are rendered
in leaf mode. Use `thanos-ruler` only when Thanos Ruler is wired to an Alertmanager and a store, and
kube-state-metrics exports `kube_deployment_status_replicas_ready` and `kube_deployment_spec_replicas`.
Under leaf mode `ServerScanApiReplicasUnavailable` follows `backend.replicaCount`, so a manual `oc scale`
reads as unavailable replicas, and `ServerScanApiDown` also fires when the API is scaled to zero on purpose.
All leaf rules select `job="<release>-api"` (the Service name, since the ServiceMonitor sets no `jobLabel`):
if a ServiceMonitor yields another job label they go inert, so check `up` in Observe -> Metrics. A
`metrics.prometheusRule.labels` entry for the scope label must agree with `evaluationScope` or the render fails.

**Checking a cluster.** See which Prometheus picks up the label with
`oc get prometheus -n openshift-user-workload-monitoring -o jsonpath='{.items[0].spec.ruleSelector}'`. For
Thanos Ruler, inspect the ThanosRuler spec (`oc get thanosruler -n openshift-user-workload-monitoring -o yaml`)
for an Alertmanager configuration and remote write; with neither, unlabeled rules evaluate to nowhere. After
a deploy, query each `server_scan:api_*` recording rule in Observe -> Metrics: an empty result means the
matching alert is inert (the rules avoid `absent()` and `or vector(0)`, so a missing series never fires one
spuriously).

**Reading the alerts.** `ServerScanCollectorSilent` means a CronJob is not
producing fresh servers at all — check `oc get jobs` and the newest pod's
logs. `ServerScanCollectorRunStale` is the same question per `manager` (the run record each collector writes,
ADR-0060): with a KubeVirt collector in every cluster, one dead cluster hides behind a live one in
`ServerScanCollectorSilent`, which is per `source_provider`. Its `manager` label names the cluster
(`mgr_kubevirt_<slug>`); a retired cluster keeps it firing until its manager document is deleted. `ServerScanServersStale` means it *is* running but some servers are
not being read; `server_scan_servers_unreachable` on the same label says
how many of those are a BMC that did not answer (the rest are rejected
logins or hosts the manager dropped). `ServerScanClusterSilent` is the one
that matters most for the membership jobs: without it a cluster that
stopped reporting leaves its servers `INSTALLED` forever. It reads the
membership job's own **run record** (`server_scan_membership_last_run_timestamp_seconds`),
which every real run writes whether or not anything matched or changed, so it fires only
when none of a cluster's jobs has completed a run — never merely because nothing changed (an
earlier version read `openshift.last_reported_at`, which only moves on a change, and fired on
healthy stable clusters). `ServerScanMembershipRunSilent` is the same signal per job
(`nodes` and `agents` separately).
`ServerScanMembershipUnmatched` is the complementary alert for a job that
*is* running fine but keeps reporting hosts the vendor collectors have
never ingested — the newest pod's log lists which ones.
`ServerScanServersWithoutRaid` fires (warning, for 1h) while any OpenManage, standalone Redfish or Cisco UCS
server whose BMC can report RAID has no RAID 1 volume for the OS (health policy `raid.os_mirror_missing`,
CRITICAL). A server whose BMC cannot tell (NVIDIA DGX software RAID, old Supermicro) is Unknown and not counted.
It reads `server_scan:policy_active:max`, so it needs no extra value. A degraded or offline Cisco virtual drive is
its own policy (`raid.volume_degraded` MAJOR, `raid.drive_missing` and `raid.volume_failed` CRITICAL, ADR-0068) and is not counted there.

**A ready-made Grafana dashboard** for all of the above lives at
`deploy/grafana/server-scan-dashboard.json` — import it directly (Grafana
→ Dashboards → New → Import → Upload JSON), point its `Prometheus`
datasource variable at your instance, and it covers fleet totals, per-
collector staleness/run health, the membership-job run gauges above, a "Servers without RAID" stat beside the contested-servers one, top
firing health policies, the login and external-call panels (outcomes per second and over 24 hours, successful logins per day and per hour as bars for the busy days and hours, login latency, per-dependency
latency and failures), an audit-trail row (events stored, oldest event age, events per user over 24 hours and over all stored events as two bar gauges, 403 responses by path, which
shows a client still sending a viewer token to `/api/v1/events`), an ingest-skip row (the unchanged
share of each collector's last run, fetched vs unchanged), an API & frontend pods row (API replicas and restarts always; memory and CPU as usage per pod against the request and limit lines, frontend and waiting or OOM-killed pods only when the central store has the platform `kube_*`/`container_*` series and the rules run with `evaluationScope: thanos-ruler`), and the API's own HTTP/Mongo/Redis metrics. It is
not wired into the chart — nothing here deploys Grafana dashboards as
Kubernetes objects yet (no `GrafanaDashboard` CR, for instance); it is a
plain export to import by hand or via your own GitOps path for
Grafana-managed dashboards.

## The ACI leaf-port job (ADR-0073)

`aci` in the **`server-scan`** chart (**off by default**) is a weekly CronJob `<release>-aci-map` (`python -m
tools.collect_aci`, Mondays 01:17). It is not a collector: it annotates the Dell servers already collected. It maps
every Dell server's NICs to Cisco ACI leaf ports: it reads each iDRAC's DellSwitchConnections over Redfish, resolves each switch-port MAC through the internal BCS REST
API and writes an `aci` section onto the server. Every write of a server's `aci` is one `ACI_CHANGED` event (ADR-0073).

- **Secrets, all creatable from values.** `bcsAccounts` (`user1:pass1,user2:pass2` or a JSON list
  `[{"u":"user1","p":"pass1"}]`) renders into its **own** Secret `<release>-aci-credentials` as
  `INVENTORY_ACI_BCS_ACCOUNTS`, mounted by this CronJob, and by the API pod only with `liveRecheck.enabled`: the shared collector-credentials
  Secret is also mounted by the Route-exposed API pod (ADR-0060), so BCS passwords never go there. `aci.existingSecret` names a Secret
  of yours with that key instead; only that key is read from it. A password containing `,` or `:` needs the JSON list.
- **iDRAC login.** `aci.idracUsername` and `aci.idracPassword` are required and are the only login the job uses
  (`INVENTORY_ACI_IDRAC_*`, in `<release>-aci-credentials`); the collectors release's OpenManage one is never read.
  `aci.idracPort` is 443.
- **Required values.** With `enabled: true` the render fails unless `bcsUrl`, `idracUsername`, `idracPassword` and
  `bcsAccounts` (unless `aci.existingSecret`) are set. `bcsUrl` must be `https://`: the job refuses http (exit 2).
- **TLS, both sides.** `bcsVerifyTls` defaults to false (the BCS certificate is self-signed); paste the BCS CA into
  `bcsCaPem` and set `bcsVerifyTls: true` (ConfigMap `<release>-aci-bcs-ca`, mounted at `/etc/aci-bcs-ca/ca.pem`,
  `INVENTORY_ACI_BCS_CA_BUNDLE`). The iDRAC side: `idracVerifyTls` (default false) and `idracCaPem` (ConfigMap `<release>-aci-idrac-ca`, mounted at `/etc/aci-idrac-ca/ca.pem`,
  `INVENTORY_REDFISH_CA_BUNDLE`), both for this CronJob only.
- **Time.** BCS is rate-limited, so `backoffLimit` is 0 (next week retries) and `activeDeadlineSeconds` is 43200 (a
  cold first run with one BCS account can take most of a night). `lookupBudgetSeconds` (36000) counts from the start of
  the run and must stay at least an hour below `activeDeadlineSeconds` so the remaining servers are still written; the
  render fails otherwise. `jobTtlSeconds` (604800, 7 days) keeps a finished Job and its log until the next run.
- **Rate limit.** When every BCS account answers 429 the job waits (by default 70 s, 5 min, then 10 min: `rateLimitWaitsSeconds`) and retries the same
  MAC instead of skipping it, logging `aci.waiting_for_rate_limit`; a user added to the Secret ends the wait. A first
  scan can therefore stay active until the lookup budget is spent ("Run job" answers 409 meanwhile). What is left then
  is looked up by the next run. Each lookup opens a new connection (the BCS limit is counted per pod); a 500 or a
  timeout is retried once after 10 s.
- **Newer iDRACs.** Where `DellSwitchConnections` answers 404 and the newer path names no NIC's switch port, the job
  asks BCS `/mac_location` for each NIC's own MAC (same rate limit, not cached). Only an installed server is learned;
  others read "MAC not learned".
- **Critical when not trunk.** A Dell hosted-cluster server with a NIC port in access mode turns CRITICAL.
  **Upgrade the collectors release first, then `server-scan`:** an older collector fails to ingest every Dell server
  once the new policy exists. To roll back, disable it: `db.health_policies.updateOne({policy_key:
  "network.not_trunk"}, {$set: {enabled: false}})`.
- **Live recheck (`aci.liveRecheck.enabled`, default false).** "Fetch now" and the live recheck of
  `POST /servers/available` then re-read a Dell server's ACI data (iDRAC, cached MAC answers, `interface_info`; never a
  rate-limited lookup), at most `aci.liveRecheck.timeoutSeconds` (20) and never failing the request. It mounts
  `<release>-aci-credentials` (BCS accounts, iDRAC login) into the API pod, which is Route-exposed: turn it on only
  after weighing that. It also needs `aci.enabled` and `aci.bcsUrl`.
- **Down NICs and two new critical rules.** A link-down NIC keeps its switch details; a Dell server whose iDRAC port is down, or
  with fewer than two NICs up in the fabric view, is CRITICAL (`network.idrac_link_down`,
  `network.aci_fewer_than_two_nics_up`). No upgrade order is needed from 7.5.0.
- **Upgrading from 7.4.0.** Port details are no longer cached. Once the new version runs and no old `aci-map` Job is
  active, drop the old collection: `db.getSiblingDB("server-scan").aci_interface_cache.drop()` (your database name).
  Keep `aci_mac_cache`.
- **Mapping.** `siteFabricMap` maps a site code to its ACI fabric (`bat-yam: Fabric-A`); a Dell server whose site is
  not in it is logged as an error and skipped. `excludeServers` (exact names or substrings) and `macFixups` (corrupted
  MAC -> true MAC, hand-verified) are optional; `idracConcurrency` (16), `lookupIntervalSeconds` (36, the
  least gap between one account's lookups) and `macCacheDays` (90) are the other knobs.
  `resources` is merged over the defaults, so overriding one key keeps the memory limit.
- **Live-editable knobs.** Eight values are rendered into ConfigMap `<release>-aci-tuning`, mounted at `/etc/aci-tuning`
  (a directory, never a subPath), and the job re-reads them while it runs. Change one with
  `oc edit configmap <release>-aci-tuning` (or `oc patch`); the kubelet syncs it within about a minute and the job logs
  `aci.tuning_changed`. A bad value keeps the last good one (`aci.tuning_invalid`). A `helm upgrade` or an Argo sync resets
  the ConfigMap to the values file, so with Argo self-heal on, change the values file too.

  | Value (`aci.`) | Default | Range | What it sets |
  |---|---|---|---|
  | `cachedServerConcurrency` | 4 | 1-32 | servers finished at once from the cache |
  | `interfaceConcurrency` | 4 | 1-16 | `interface_info` port reads at once |
  | `rateLimitWaitsSeconds` | `[70, 300, 600]` | each 1-3600 | waits after a rate limit on every account (the last repeats) |
  | `portErrorGraceSeconds` | 1800 | 0-86400 | port reads may run this long past the lookup budget |
  | `writeAttempts` | 3 | 1-10 | write tries on a revision conflict |
  | `credentialReloadSeconds` | 60 | 1-3600 | longest between credential re-reads while waiting |
  | `maxBadLogins` | 3 | 1-10 | failed BCS logins before an account is dropped for the run |
  | `bcsTimeoutSeconds` | 30 | 1-600 | per BCS request |

  Not editable live: `idracConcurrency`, `lookupIntervalSeconds`, `lookupBudgetSeconds`, `macCacheDays` (set once at start).
- **Cache.** A moved cable is picked up by itself (a new switch-port MAC). After leaves are renamed, renumbered or
  moved, use the Jobs page: "Run job" on `aci-map`, then "Run without cache" (the MAC cache is cleared). From a
  shell instead: `oc debug cronjob/<release>-aci-map -- python3 -m tools.collect_aci --purge-mac-cache`.
  Without that, an entry is verified again after `macCacheDays`, or
  at once when its port answers with an error; a link-down NIC's MAC is verified like any other (ADR-0073). `oc debug` runs outside
  `concurrencyPolicy`: check that no `aci-map` Job is active first.
- **Changing credentials while it runs.** `aci.bcsAccounts`, `aci.idracUsername` and `aci.idracPassword` are mounted
  as files and re-read: edit the values, let Argo sync, and a running job picks them up within a minute or two. With
  `aci.existingSecret`, edit that Secret. A new or changed BCS user is logged in at once; a failure is an ERROR
  naming the user (`aci.bcs_login_rejected` / `aci.bcs_login_failed`). A rejected user is not retried until its password
  changes; another failure is retried no sooner than the first rate-limit wait (70 s by default) later. A changed iDRAC login matters only while the job
  is still reading iDRACs (its first phase). Editing the chart-rendered Secret by hand may be reverted by Argo.
- **Writes.** Each server is written as soon as it is resolved (fully cached ones first, 4 at once; then those with new
  MACs, those with a port error and the due re-checks, one at a time), so the UI fills during a long run and a killed
  Job keeps what it finished.
- **Logs.** Every line is an `aci.*` event: `aci.config_loaded` (no secrets), one `aci.phase_*` line per phase with
  counts and seconds, `aci.mac_cache_changed` and `aci.mac_reverify_*` for cache checks, `aci.mac_lookup_progress` every
  25 never-seen lookups (done, total, ETA, budget left), and
  `aci.run_completed` with every count and `errors_by_kind`. An unmapped site, a failed iDRAC read and a failed write
  are ERROR `aci.server_error` lines. `logLevel: DEBUG` (this job only, over `config.logLevel`) adds one line per
  iDRAC read, MAC lookup and BCS request. Read it with `oc logs job/<job> | grep aci.`.

## The collectors chart (ADR-0060)

`helm/server-scan-collectors` holds every collector CronJob, the collector credentials Secret and the Redfish inventory. It runs the same `server-scan-api` image as the API, with another entrypoint. Every collector is off by
default; an empty values file renders nothing. The chart is deployed in two shapes:

- **Beside the platform (the hub release)**, in the server-scan release's namespace, named `server-scan-collectors`
  so that server-scan's default `recheck.credentialsSecret` finds its Secret. It runs the vendor collectors (and
  `fake` on a dev platform) plus the hub cluster's own `kubevirt`. It consumes the platform's objects rather than
  rendering copies: `config.existingConfigMap: server-scan-api-config` (sites can never drift from the API's),
  and `db.mongoUri`/`db.cursorSecret` left blank, so `db.secretName`/`db.cursorSecretName` name server-scan's own
  Secrets (mirror `backend.existingCursorSecret` if the platform sets one).
- **In every KubeVirt cluster**: only `collectors.kubevirt`, with `clusterName` (required), the facade's `url` and
  login, `db.mongoUri`/`db.cursorSecret` (rendered into Secrets, as `nodes-status` does), its own `config.sites`/
  `siteBmcPrefixes` matching the hub's, and `triggerable: false`. Each cluster needs network to the hub's MongoDB
  and a `readWrite` user (every collector start runs `ensure_indexes`).

By default every collector sets `INVENTORY_AUTH_ENABLED=false` (and `INVENTORY_MONGO_DB`) itself and mounts no auth
Secret or Redis: neither is used by a collector, and the hub's shared ConfigMap may turn auth on for the API. A hub
release that must match CronJobs the platform chart already deployed can opt in, all with `default`, so a values file
without these keys renders as before (ADR-0060, 2026-11-16 update):

- `fullnameOverride: server-scan` names objects `server-scan-collector-<vendor>`, `server-scan-redfish-inventory`
  and so on instead of `<release>-collector-<vendor>`, so a release called `server-scan-collectors` adopts those
  CronJobs in place instead of creating a second, doubled-name fleet. The collector-credentials Secret then
  becomes `server-scan-collector-credentials`: name it in server-scan's `recheck.credentialsSecret`, or set
  `collectors.existingSecret`.
- `auth.existingSecret` adds the API release's auth Secret to every CronJob's `envFrom`. **With it and
  `config.existingConfigMap` both set**, `INVENTORY_AUTH_ENABLED` and `INVENTORY_MONGO_DB` are no longer pinned and come
  from that ConfigMap. If the ConfigMap says `auth.enabled=true` the Secret is what keeps the CronJob from
  crash-looping, which is why the pinning only lifts when both are set.
- `db.redisUriSecretName` (+ `redisUriKey`) or a literal `db.redisUri` renders `INVENTORY_REDIS_URI`, which a collector
  never uses; set it only to keep the env identical to a deployed spec. Blank (the default) renders none.

Cutover after adopting: server-scan must stop rendering `<release>-redfish-inventory` and `-redfish-credentials`
(blank those values in its chart), since this chart now owns them. The collector-credentials Secret stays owned by
the API chart, which mounts it for the live recheck.

### Upgrading the collectors (ADR-0060)

CI's `deploy` job pins only `gitops/charts/server-scan`. A collectors release moves when you move it:

1. Let server-scan reach the new version first. Both write the same documents, and an older API cannot load a value
   a newer collector writes.
2. Copy `deploy/helm/server-scan-collectors/{templates,files}` from that release's tag into redbull-platform's
   `gitops/charts/server-scan-collectors`, and set its `Chart.yaml` `appVersion` to the version (or set
   `image.tag` per cluster to roll clusters one at a time).

**Cutover from the single chart.** Upgrading server-scan to 0.5.0 deletes its collector CronJobs, so create the hub
`server-scan-collectors` Argo Application first: move every `collectors.<provider>` block (and `existingSecret`,
`namePattern`) from server-scan's values into it, keeping `timeZone`, `jobTtlSeconds`, `prune` and
`auditRetention` in server-scan. The old `mgr_kubevirt` manager document is deleted by the first new KubeVirt (or `fake`) run.
To retire a KubeVirt cluster, remove its release and then `db.managers.deleteOne({_id: "mgr_kubevirt_<slug>"})`:
until then `ServerScanCollectorRunStale` fires for it and `KUBEVIRT` pruning is skipped.

## Collectors (CronJobs)

Every `collectors.*` key below is a `server-scan-collectors` value unless it says otherwise; `timeZone` and
`jobTtlSeconds` exist in both charts (server-scan's apply to its prunes), and `prune`/`auditRetention` are
server-scan's.

**Pausing one collector:** `collectors.<name>.suspend: true` (every collector, default `false`) keeps its CronJob
but schedules no new run; a Job already running finishes, and history and "Run job" stay. `enabled: false` instead
deletes the CronJob. `redfishStandalone` ships suspended.

Real vendor collectors run as Kubernetes `CronJob`s, one per manager
*type*, invoking `tools/run_collector.py --manager-type <TYPE>` in the
same image as the API (`Containerfile` copies `tools/` alongside `app/`
specifically so no second image is needed). See the repo root
`docs/architecture.md` and `docs/arc42.md` for the full design,
`docs/adr/0009-ucs-manager-collector.md` for how the UCS Manager data
path was built and validated, and `docs/adr/0014-ucs-central-multi-
domain-collector.md` for how the Cisco collector drives it per domain.

A collector's entire connection config is one endpoint and one login per
manager type, set in `collectors.<vendor>` in `values.yaml`. There are no
`Manager` documents to create first and no credentials volume to mount.

### The `nodes-status` jobs are a different chart

`deploy/helm/nodes-status` is a **separate chart**, not part of
this one, because its jobs run inside every OpenShift cluster rather than
beside the API. One release per cluster, deployed by ArgoCD: a UPI
cluster sets `nodes.enabled` + `nodes.clusterName`, an MCE hub also sets
`agents.enabled` + `agents.mceName`. Both names are Helm `required`, so a
misconfigured release fails at template time instead of running a job
that exits 2 every 5 minutes.

Each cluster needs network to this platform's MongoDB and the `mongo-uri`
and `cursor-secret` Secrets — the jobs write directly, like every
collector here, and never call the API. That chart can render both
Secrets itself from `db.mongoUri`/`db.cursorSecret` in values (plaintext,
so only where the values file's own storage is already trusted for
secrets — e.g. a private, air-gapped Git repo), or consume ones
provisioned elsewhere; that chart's own README has both paths and
`docs/adr/0024-openshift-cluster-membership.md` has the design.

**`nodes.ssh`** (off by default) is the hardware-serial fallback for a
node whose hostname no longer uniquely matches a server — a vendor-side
rename, or two servers sharing a name (ADR-0036). Nodes only: an Agent
already carries its own hardware serial in its inventory, so the agents
job never needs this. Enabling it mounts an SSH private key (chart-rendered
from `nodes.ssh.privateKey`, or an `existingSecret` you provision — never
commit a real key to `values.yaml`) and needs the pod to reach every
node's `InternalIP` on port 22; there is no `NetworkPolicy` in either
chart today restricting that. Host keys are **not** verified — matching
the operator's own existing SSH tooling for these nodes, an accepted risk
on the internal node network, not a default this platform recommends
for anything reachable from outside it.

`collectors.timeZone` (default `Asia/Jerusalem`) sets every CronJob's
`spec.timeZone` (Kubernetes 1.27+), so a schedule like `"0 2 * * *"` fires
at 2am local time, DST included, rather than 2am on whatever timezone the
cluster's `kube-controller-manager` happens to run — almost always UTC,
regardless of where the cluster physically sits. Set it to `""` to fall
back to the cluster default instead.

`collectors.jobTtlSeconds` (default `28800`, 8 hours) sets every
CronJob's `jobTemplate.spec.ttlSecondsAfterFinished`: a finished Job (and
its Pod) is deleted that many seconds after it completes, success or
failure. This is independent of, and in addition to, the count-based
`successfulJobsHistoryLimit: 3`/`failedJobsHistoryLimit: 5` every
CronJob template also sets — whichever cleanup condition is met first
wins. Every collector here defaults to the same `"0 */3 * * *"` schedule
(2026-10-04, at the operator's request — a uniform cadence across the
whole fleet; it was 6-hourly from 2026-09-10), so 8 hours keeps at most
three finished Jobs visible at once per collector, not yet TTL'd. Set it to `0` to
disable and rely on the count limits alone.

`collectors.ucsManager` is the one carve-out and has no `ip` at all: the
UCS Central collector reads every domain's address from Central at
runtime (`ComputeSystem.address`) and logs into each one with
`collectors.ucsManager.username`/`.password`, so that account has to
authenticate against every registered domain. There is no UCS Manager
CronJob to enable.

Those values render into a single `Secret`
(`templates/collector-credentials-secret.yaml`) and reach the pod as
`INVENTORY_*` environment variables via `envFrom`.

**Since `docs/adr/0032-available-server-lookup-api.md`, the API
Deployment mounts this same Secret too** — `GET /api/v1/servers/available`'s live
recheck needs the same manager credentials a collector does, and so does `POST /api/v1/servers/{id}/refresh`
(ADR-0064). Since ADR-0060 it is another release's Secret:
server-scan's `recheck.credentialsSecret` (default `server-scan-collector-credentials`, the hub release's name with
`fullnameOverride: server-scan`), mounted with
`optional: true`. This is not
a separate toggle: an unconfigured value (or no Secret at all) degrades to the API trusting
Mongo for that candidate (the refresh answers 409 `SERVER_REFRESH_UNSUPPORTED` instead), the same way a collector already treats it, so
mounting it is safe even where a deployment has not configured every
vendor. A KubeVirt VM is never rechecked by the hub API (no cluster name there, ADR-0060). The standalone Redfish collector's per-host TOML files
(`inventoryFile`/`credentialsFile`, below) are the one exception: not mounted
onto the API pod unless `recheck.redfishStandalone.enabled` is set (below),
since that puts every BMC password within reach of the pod the Route exposes.

**`POST /api/v1/servers/available`'s live recheck waits as long as each collector's own CronJob does**
(ADR-0032, 2026-10-11 update). server-scan's `recheck.timeouts` (a `ManagerType: seconds` map, default
`UCS_CENTRAL: 240`, `INTERSIGHT: 10`) renders `INVENTORY_AVAILABLE_RECHECK_TIMEOUTS`, and
`recheck.intersightReadTimeoutSeconds` (60) Intersight's read timeout; keep them equal to the collectors chart's
`collectors.ucsCentral.timeoutSeconds`, `collectors.intersight.connectTimeoutSeconds`/`readTimeoutSeconds` (and
`oneview`/`ome` `timeoutSeconds` if you set those). A type left out keeps the 15 s default; a values file with no
`recheck` block gets the defaults.
`activeDeadlineSeconds` is a whole-job limit and is not used. A vendor failure is a 503 naming the manager.
A caller going through the Route would otherwise give up first (Route 30 s, frontend nginx 60 s), so
`route.timeoutSeconds` (default 300, keep it above the slowest collector timeout) sets the Route's
`haproxy.router.openshift.io/timeout` (all paths on the host) and nginx's `proxy_read_timeout`/`proxy_send_timeout`
on every `/api/` path in `frontend-api-proxy-configmap.yaml` (a slow "Fetch now" needs it too, ADR-0064).

**Do not commit real passwords to `values.yaml`.** Pass them at install
time (`--set collectors.ucsManager.password=...`), from a values file kept
out of git (`-f secrets.yaml`), or — for production — set
`collectors.existingSecret` to a Secret managed by Vault, External
Secrets or sealed-secrets, which makes the chart skip rendering its own.

An externally managed Secret is consumed with `envFrom`, so its keys are
environment variable names and the chart cannot validate them — a typo
surfaces as "not configured" at collector runtime, not at install. For
the Cisco collector the required set is:

```
INVENTORY_UCS_CENTRAL_IP
INVENTORY_UCS_CENTRAL_USERNAME
INVENTORY_UCS_CENTRAL_PASSWORD
INVENTORY_UCS_MANAGER_USERNAME     # no _IP — see the carve-out above
INVENTORY_UCS_MANAGER_PASSWORD
```

Other vendors follow the `INVENTORY_<TYPE>_IP`/`_USERNAME`/`_PASSWORD`
shape (KubeVirt takes a URL, `INVENTORY_KUBEVIRT_URL`); `templates/collector-credentials-secret.yaml` is the full list.

`envFrom` a Secret rather than inline `env` values is deliberate:
`kubectl get cronjob -o yaml` and `kubectl describe pod` both print plain
`env` values to anyone who can read workloads in the namespace, while a
`secretRef` shows only the reference.

`UCS_CENTRAL` covers the whole Cisco fleet — every domain registered with
Central, read through that domain's own UCS Manager. `OPENMANAGE`,
`INTERSIGHT`, `ONEVIEW`, `REDFISH_STANDALONE` and `KUBEVIRT` each have a CronJob of
their own, all shipped disabled.

A collector pod's exit code is the only signal a CronJob carries: `0`
complete, `1` the manager failed outright (`FAILED (see logs)`) or at least 5 servers failed to map and over 20 % of the fleet did (`is_systemic_failure`, ADR-0062; those servers are already written as stubs), `2` not
configured — the message names the `INVENTORY_*` variables to set, and
is checked before any connection is opened, so a half-configured Secret
never reads as a fleet of bad passwords — and `3` PARTIAL, some servers
written but not the whole fleet (also any single server whose mapping failed: a `collection_error` stub with `unreachable_detail`). On `OPENMANAGE` and `REDFISH_STANDALONE`
every failed host is logged at ERROR and written as a stub server with an
`unreachable_reason`; only a plain unreachable host or a rejected login
exits `0` (ADR-0016's 2026-09-10 updates), a TLS, budget or protocol failure
still exits `3`. `KUBEVIRT` writes a stub only for a VM that was read and failed to map (`collection_error`, ADR-0062): a failed or rejected listing exits `1`, one VM that fails
exits `3`, a VM deleted since the listing (404) is skipped.
Each run also
writes its outcome onto the `Manager` document, which is what the
`server_scan_collector_last_run_*` gauges above read.

Every key but the required ones is read with a default, so the platform repo's `values.yaml` may omit them. Fill
`siteFabricMap` before enabling: the job exits 2 (naming the variables) when it, `bcsUrl`, `bcsAccounts` or the iDRAC
login is empty or `bcsUrl` is not https, 1 when no BCS account logs in or no Dell server could be scanned, and 0
otherwise, per-server problems going to the log. A complete block, everything from values:

```yaml
aci:                                          # top level of the server-scan chart, not under collectors
  enabled: true
  bcsUrl: "https://bcs.example.internal"
  bcsAccounts: "user1:pass1,user2:pass2"      # or '[{"u":"user1","p":"pass1"},{"u":"user2","p":"pass2"}]'
  bcsVerifyTls: true
  bcsCaPem: |
    -----BEGIN CERTIFICATE-----
    ...the BCS CA...
    -----END CERTIFICATE-----
  idracUsername: "idrac-reader"
  idracPassword: "..."
  idracVerifyTls: true
  idracCaPem: |
    -----BEGIN CERTIFICATE-----
    ...the iDRAC CA...
    -----END CERTIFICATE-----
  siteFabricMap:
    bat-yam: Fabric-A
    tlv: Fabric-B
  excludeServers: ["gpu-01", "-lab-"]
  macFixups:
    "38:aa:09:dc:1b:": "38:aa:09:dc:1b:aa"
  logLevel: ""                                # DEBUG while investigating a run
```

The `OPENMANAGE` run can also restart an iDRAC (never the host) whose server's every disk or every NIC reads
UNKNOWN (ADR-0050); a host that is powered off is powered on first (not in maintenance). It is **report-only** until `collectors.ome.idracReset.reportOnly: false`: the collector
log then carries `idrac_reset.not_sent` lines with `outcome=would_reset` (or `skipped_active_jobs` and the
blocking job ids) and nothing is sent. `cooldownHours` (12) is the least time between restarts of one server and
`maxPerRun` (10, `0` = off) the most a run does; each real attempt is an `IDRAC_RESET` event. It uses
`bmcUsername`/`bmcPassword`, which then needs the Configure Manager privilege on every iDRAC.

Pruning servers a manager stopped listing (`python -m tools.prune_servers`,
ADR-0037) is the `collectors.prune` CronJob, **off by default**
(`collectors.prune.enabled`). Even when enabled it only reports until
`collectors.prune.apply` is true, so the first rollout shows in the job logs
what it would delete. It runs at 03/09/15/21h, three hours after every other
3-hourly collector sweep; `afterSeconds` (24 h), `maxFraction` (0.2) and
`maxRunAgeSeconds` (6 h) are its guards. By hand: dry-run by default,
`--apply` to delete.

Audit events older than a retention window are deleted by the weekly
`collectors.auditRetention` CronJob (`python -m tools.prune_events`, ADR-0045),
**enabled but report-only**: it runs Sundays 03:30 and logs one
`audit_retention.report_only` line with `would_delete`, `oldest`, `newest`,
`cutoff` and `retention_days`, deleting nothing. Read it (`kubectl logs` of
the latest `<release>-prune-events` job), then set
`collectors.auditRetention.reportOnly: false` to delete; each real run logs
`audit_retention.purged` and writes one `AUDIT_PURGED` event. `retentionDays`
is 180 (at least 7); `0` keeps every event forever. The window covers every
event type, `SERVER_PRUNED` included, and one run deletes at most
`batchSize * maxBatches` (5000 * 200) events, the rest on the next run.
Before the first real run check for legacy rows whose date is not a `Z`
string: `db.audit_events.countDocuments({created_at: {$not: /Z$/}})` should be
0. Every key is optional in the platform repo's `values.yaml`: absent means
enabled, report-only, 180 days.

`collectors.kubevirt` (ADR-0058, `docs/kubevirt-collectors.md`) inventories OpenShift Virtualization VMs
through one kubevirt-redfish facade, **off by default**. `url` (the facade's Route), `username` and `password`
go into the collector-credentials Secret as `INVENTORY_KUBEVIRT_URL`/`_USERNAME`/`_PASSWORD`. The facade
blocks an IP for 15 minutes after 10 failed logins in 5, so a rejected login is never retried and fails the
run. `verifyTls` defaults to true; the Route's certificate is signed by the cluster's ingress CA, so put that
CA in a ConfigMap under the key `ca-bundle.crt` and name it in `caBundleConfigMap`: it is mounted at
`/etc/kubevirt-ca` in the CronJob. `schedule`
(`"0 */3 * * *"`), `activeDeadlineSeconds` (2400), `concurrency` (4, raise it only with the facade's own
`kubevirt.qps`/`burst`), `readTimeoutSeconds` (35, above the Route's 30 s), `vmBudgetSeconds` (60) and `runBudgetSeconds` (1800);
optional `connectTimeoutSeconds` and `namePattern`
(otherwise `collectors.namePattern` applies to VM names). `clusterName` (`INVENTORY_KUBEVIRT_CLUSTER_NAME`) is
**required** (ADR-0060): the cluster the facade serves, spelled as that cluster's `nodes-status` release names it, so
a VM's node resolves to its bare-metal server through the membership (ADR-0059), and the cluster's own manager id
(`mgr_kubevirt_<slug>`). One release per KubeVirt cluster, each with its own facade. Every key is read with a default, so the platform
repo's `values.yaml` may omit the block.

`collectors.fake` is the seventh CronJob and the one that reaches no vendor
at all: it runs `tools/seed_inventory.py`, for a cluster with no UCS,
OneView, OME, Intersight or BMC to talk to — a demo, a UI environment, or
a soak test of the ingest path itself. It is not a shortcut around the
pipeline; the seeder drives the same `ProviderServer` -> classify ->
health-evaluate -> audit -> upsert path a real collector does.

`count` and `seed` together decide the generated fleet field for field, so
repeated runs at the same pair upsert the same servers, which is what
makes it safe to schedule. **Changing either against a populated database
reports errors rather than replacing the fleet** — servers correlate on
`(vendor, serial)`, so a new seed is a second fleet. Wipe the database
first. `collectors.fake.epoch` (default `"0"`, data unchanged between runs)
makes the demo move: an integer renders that health epoch, and `"auto"`
cycles eight epochs at six-hour boundaries, so every other scheduled run flips a
few percent of servers' health and `HEALTH_CHANGED` events accrue.
And never enable it alongside a real collector: one estate, two
sources of truth.

`ONEVIEW` is one appliance like the rest. Power supplies, CPU thread
counts and NIC link state are its three potentially-per-server costs —
each tried the cheap way first (most servers' bulk sweep already carries
PSUs and processors), falling back to one request per server for whatever
it doesn't. Every other collector reads them out of a response it already
fetches for other reasons; OneView is the only one where any can cost
something extra. `collectors.oneview.collectPsus: false` and
`collectors.oneview.collectCpuThreads: false` turn those two off
independently — the rest of the sweep is three bulk calls either way. NIC
link state has no switch: it is always read,
`collectors.oneview.nicLinksConcurrency` servers at a time (default 8, about
25 rounds for ~200 HP servers; absent = 8). A failed read keeps each server's stored
link states.

Note that Intersight's three fields mean something different: it signs
requests with an API key rather than logging in, so `username` is the API
Key ID and `password` the secret key.

### `REDFISH_STANDALONE`'s inventory

Unlike every other collector, this one's fleet list is a file
(`docs/examples/redfish-inventory.example.toml` shows the shape), not
values you `--set`, because at a few hundred hosts it doesn't fit
`values.yaml` or `--set` sanely. `collectors.redfishStandalone` offers the
same choice `collectors.<vendor>.password` above already does for
credentials:

- Leave `inventoryToml` blank (the default) and provision the
  `<release>-redfish-inventory` ConfigMap yourself — `kubectl create
  configmap <release>-redfish-inventory
  --from-file=inventory.toml=./redfish-inventory.toml`, or your own
  GitOps tooling. This chart never creates or touches that ConfigMap.
- Set `inventoryToml` (a multi-line string) and this chart renders and
  owns the ConfigMap instead — no separate `kubectl` step. For Argo CD
  this is the natural fit: `spec.source.helm.values` on the Application
  is inline YAML anyway, so the fleet list lives in whatever repo that
  Application manifest does. Give it the same access control as any
  other GitOps-committed config: it names every BMC and decides which
  credential each one receives, which is why the example file calls it
  "equivalent to write access to the credential Secret" even though it
  holds no password itself.

### "Fetch now" for standalone Redfish servers (`recheck.redfishStandalone`)

Off by default, so a refresh of a `REDFISH_STANDALONE` server answers 409 `SERVER_REFRESH_UNSUPPORTED`. To enable it
on the **server-scan** release (it puts every BMC password in the Route-exposed API pod, ADR-0064):

```yaml
recheck:
  redfishStandalone:
    enabled: true
    # Both default to what the collectors hub release (fullnameOverride: server-scan) creates:
    inventoryConfigMap: server-scan-redfish-inventory
    credentialsSecret: server-scan-redfish-credentials   # "" for one shared login
```

With `collectors.redfishStandalone.credentialsFile`, the collectors release renders that Secret itself; nothing to create.
Both must be in server-scan's namespace; the Secret's key is `credentials.toml`, the ConfigMap's `inventory.toml`.
`inventoryToml` gives this chart its own copy of the fleet file instead. If the collectors release is not named that
way, put its real names here. A missing file leaves the 409 and does not stop the pod. Keep the TLS, timeout and GPU
settings equal to `collectors.redfishStandalone`; `hostBudgetSeconds` is 240 so a refresh ends before the Route's
300 s, so a BMC that needs the slow GPU path can still only be read by the CronJob. The same switch makes
`/servers/available` live-recheck standalone servers.

The `INVENTORY_REDFISH_*` variables it sets are also read by the API's Dell (`OPENMANAGE`) live reads: their host budget
becomes 240 s (from 180), PCIe GPU detection turns on as in the OpenManage CronJob (which already takes those keys from
`collectors.redfishStandalone`), and `caBundleConfigMap`, when set, verifies iDRACs too.

## Auth (AD login, ADR-0034)

Off by default (`auth.enabled: false`) — every request auto-admits as
admin, exactly as before this feature existed. Turning it on requires a
real LDAP server and the operator's own REST "AD API" reachable from the
API pod; set `auth.ldap.*` and `auth.adApi.*`, plus at least one of
`auth.adminGroups`/`auth.adminUsers` (checked first, then
`auth.auditorGroups`/`auth.auditorUsers`, then `auth.viewGroups`/`auth.viewerUsers`)
or every login resolves to "no permission". **Three roles (ADR-0043):** admin does
everything; auditor is read-only *plus* the audit trail (the Events page, a server's
History tab and the `/events` endpoints); viewer is read-only without the audit trail
(a viewer gets 403 there). A user in several lists gets the most privileged role.
**`auth.blockedUsers: "user1,user2"`** (ADR-0072) refuses those users whatever list or group admits
them: login answers 403 "blocked" (after the password check, so a wrong password stays a wrong password,
recorded as `LOGIN_DENIED` with role `BLOCKED`), and an open session or personal API token of theirs gets
401. Live-mounted like the lists above: an edit applies with no pod restart, once kubelet syncs the volume
(typically within a minute). Write bare usernames; a `DOMAIN\user` or `user@domain` entry is reduced to `user`.
The static `auth.apiTokens.*` are not usernames and are not blocked: rotate them if a blocked person knows one.
`auth.apiTokens.admin`/`.auditor`/`.viewer` are static bearer tokens for
a machine caller (the BMH generator; the `server-scan-api` skill uses the auditor one)
that can't do an interactive login — leave blank to disable each independently of AD
entirely; the three must differ or the API refuses to start. The auditor keys render with
`default ""`, so a downstream `values.yaml` that predates them still renders. **Upgrading
takes the audit trail away from every existing viewer** — add them to `auth.auditorGroups`
if they should keep it.

`auth.loginMaxFailures` (default 5) and `auth.loginLockoutSeconds` (default 900) throttle
`POST /auth/login` per username, in Redis, before any LDAP bind (ADR-0039); 0 disables the
limit. Keep the limit below AD's own lockout threshold. If Redis is down the throttle is
skipped, not failed. The template renders these only when the keys exist, so a downstream
`values.yaml` that predates them still renders.

The login path is bounded (ADR-0042): `auth.connectTimeoutSeconds` (3; LDAP and the AD API),
`auth.requestTimeoutSeconds` (4; the AD API's per-attempt read timeout, down from 15),
`auth.ldapReceiveTimeoutSeconds` (5, whole seconds), `auth.adApiRetries` (1; timeouts,
connection errors and 502/503/504 only) and `auth.loginDeadlineSeconds` (10, the whole attempt).
`auth.groupCacheTtlSeconds` (120; 0 disables) caches each group's recursive members in Redis, so a
role change takes up to that long to apply on a pod that already cached it. A 503 on `/auth/login`
is logged with `dependency` and `reason` (`request.app_error`), and `auth.login` logs the outcome of
every attempt. Keys render only when present, like the throttle's.

These render into `<release>-auth-credentials`
(`templates/backend-auth-secret.yaml`), the same `existingSecret` escape
hatch as `collectors.existingSecret` above, mounted onto the API
Deployment unconditionally — safe because a blank value is read by the
backend as "not configured," never as an error. `auth.sessionSecret`
blank keeps the backend's own committed dev-insecure default, which it
refuses to start on once `INVENTORY_ENVIRONMENT=production` **and**
`auth.enabled` are both true — same fail-fast pattern as
`backend.cursorSecret`.

## Current state

The backend API and the frontend both have full manifests
(Deployment/Service/Route, plus the API's ConfigMap). The frontend gap
this section used to record is closed as of chart 0.2.0.

CI builds and publishes both images to GHCR on every push to main
(`docs/adr/0010-image-publishing-and-versioning.md`) and pins the
redbull-platform copy of `server-scan` to each release, which Argo then
syncs (ADR-0031). (This section said until 2026-11-10 that nothing deployed
them; that stopped being true with ADR-0031.)

`deploy/helm/server-scan-collectors` and `deploy/helm/nodes-status` are
not pinned by CI: each is pointed at by an ArgoCD `Application` per
cluster, so its per-cluster values (and, for the collectors, a hand-bumped
image tag, ADR-0060) are the only thing that differs between releases.

## Configuration notes

Two traps in `backend/app/config/settings.py` that the variable list in
`.env.example` cannot express, recorded here (2026-09-13, moved out of
the settings module's comments) because each cost a session:

- **A field's name is its environment variable.** pydantic-settings
  derives `INVENTORY_<FIELD>` from the field name with no alias, and
  `extra="ignore"` means a variable nothing reads never raises. The GPU
  catalog field originally shipped as `gpu_model_catalog`, so the
  documented `INVENTORY_GPU_MODELS` was silently a no-op until the field
  was renamed — confirmed live, not by reading: `Settings()` returned the
  `INVENTORY_GPU_MODEL_CATALOG` value and ignored `INVENTORY_GPU_MODELS`.
  A new field's name must match its documented variable letter for
  letter, and `.env.example`, the Helm values and the field are the three
  places to check.
- **`INVENTORY_ENVIRONMENT=production` refuses the committed cursor
  secret** (and, the same way, the committed session secret once
  `auth.enabled` is also true — ADR-0034). `cursor_secret` used to be
  "only a code comment, not enforced at startup": an install that forgot
  `backend.cursorSecret` came up healthy and stayed on the dev default
  forever. A blank value fails the same way as the default: a
  `secretKeyRef` to an empty key still counts as "set" to
  pydantic-settings, unlike leaving the variable out, so it is a separate
  mistake with the same fix.
- **A `backend-configmap.yaml` key missing from a downstream
  `values.yaml` renders as a bare `KEY:` (YAML null); a ConfigMap cannot
  hold a null value, so Kubernetes silently drops the key from the
  applied object.** Argo CD then diffs forever between "desired: key
  present" and "live: key absent" — `server-scan` in `redbull-platform`
  showed `server-scan-api-config` permanently `OutOfSync` (10 auto-syncs
  in under two hours, each `Succeeded` and immediately drifting again)
  after `maxAvailableCount`/`capacityAliases` were added to this chart's
  `values.yaml` and to the ConfigMap template, 2026-09-13, but not to
  the gitops mirror's hand-maintained copy (only `templates/`/`files/`
  sync there, by design — see the top of this file). CI's own "Render
  the chart the way Argo will" step exists to catch exactly this, but a
  plain `| quote` never fails on a missing value; it just renders empty.

  Fixed 2026-09-14 for the six values this app parses as an int, a bool
  or an enum (`logLevel`, `metricsEnabled`, `staleAfterSeconds`,
  `defaultPageSize`, `maxPageSize`, `maxAvailableCount`; `availableMaxAttempts`, ADR-0063, is read with `default 5`
  so an older values file still renders): each is now
  `required`, so a missing one fails `helm template` loudly instead of
  shipping a silently-dropped key. **The other five stay unguarded on
  purpose** (`sites`, `gpuModels`, `nicOsNames`, `corsAllowedOrigins`,
  `capacityAliases`): `""` is a real, supported "not configured" value
  for each, and `required` rejects an empty string exactly like nil — it
  cannot tell "deliberately blank" from "forgotten", and forcing it
  would break this chart's own out-of-the-box install. A future key with
  a legitimate blank default carries this same residual risk and needs
  its downstream `values.yaml` checked by hand when first introduced.

- **A `required` value one level deeper than a whole new top-level
  block is worse than dropped — it's a Go-template panic, not a clean
  error.** ADR-0034 (2026-09-22) added the `auth:` block with five
  `required` fields (`enabled`, `ldap.port`, `ldap.useSsl`,
  `adApi.verifyTls`, `sessionTtlSeconds`) nested inside it. Because
  `auth:` was entirely absent from `redbull-platform`'s hand-maintained
  copy (same "only `templates/`/`files/` sync there" gap as above, just
  one level higher), `.Values.auth.existingSecret` and every other
  `.Values.auth.*` dot-chain wasn't a *missing key* on a real map — it
  was a field access on a Go nil interface, which panics before
  `required` ever runs: `nil pointer evaluating interface
  {}.existingSecret`. That crashed `helm lint`/`helm template` in
  "Deploy (bump redbull-platform)" for **every push to `main` from
  2026-09-22 22:02 to 2026-09-23** (confirmed via `gh run list` —
  `Deploy (bump redbull-platform)` red on all ten pushes in that window),
  so that cluster's image was stuck on the pre-AD-login version the
  whole time; the job's own commit step never ran because the render
  step precedes it. Fixed two ways, both needed: **every template
  reading `.Values.auth` (or its `ldap`/`adApi`/`apiTokens` children)
  now guards the parent with `| default dict` first** (`backend-
  configmap.yaml`, `backend-deployment.yaml`, `backend-auth-secret.yaml`,
  all six collector CronJob templates), so a wholly-absent block now
  fails with the same clean `required "auth.enabled must be set"`
  message as any other missing required value instead of panicking —
  this survives any *future* new top-level block the same way; **and**
  the `auth:` block itself (`enabled: false`, matching every other
  install's default) was added to `redbull-platform`'s `values.yaml` by
  hand, 2026-09-23, because a nil-safe template still can't satisfy its
  own `required` check — the guard changes the failure mode, not whether
  the value has to actually be set. **`| default` is not always safe to
  add for this** — confirmed live: Sprig's `default` treats an explicit
  `false`/`0` as "empty" exactly like nil, so `.Values.auth.adApi.
  verifyTls | default true` would silently force `true` even when a
  consumer explicitly set `verifyTls: false`, which is precisely the
  case the 2026-09-23 AD-API-TLS-bypass feature needs to work. `required`
  has no such gotcha (it only checks for nil), which is the other reason
  the five booleans/ints above stay `required` rather than defaulted.

- **`envFrom`/`env` never update in a running container; a volume-mounted
  ConfigMap does.** Reported live 2026-09-23: editing `auth.adminGroups`/
  `viewGroups`/`adminUsers`/`viewerUsers` and running `helm upgrade` had no
  effect until the API pods were restarted — expected, since Kubernetes
  only live-syncs a mounted ConfigMap *volume* (kubelet's periodic
  symlink swap), never the env vars a Deployment already read at
  container start. `backend-deployment.yaml` now also mounts the same
  `<release>-api-config` ConfigMap as a volume at `/etc/server-scan/
  config` and points seven `INVENTORY_*_FILE` env vars at it (the six role
  lists and the blocked list, ADR-0072; this said four before 2026-11-26);
  `auth_service.read_list` (docs/adr/0034) reads the file fresh on every login
  (the blocked list on every request) instead of the static env-sourced field,
  so a `helm upgrade` alone (no restart) is enough once kubelet has synced the
  volume, typically within a minute. Scoped to just these values — connection settings (`ldap.*`/
  `adApi.*`) and the secrets stay restart-required by design (ADR-0034's
  2026-09-23 update has the reasoning).
