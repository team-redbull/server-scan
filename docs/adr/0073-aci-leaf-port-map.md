# ADR-0073: A weekly job maps every Dell NIC to its Cisco ACI leaf port

**Status:** Accepted, implemented 2026-11-30 (off by default: `aci.enabled` in the `server-scan` chart).

## Context

The operator asked for the switch side of every Dell server's cabling: for each NIC with a link, the ACI leaf and
port it is plugged into, the port's AEP and whether it is a trunk or access port, its vPC / port-channel policy and
static EPG bindings. Weekly is enough (cabling rarely changes); the data feeds the server's Connectivity tab, where
a Cisco server already shows its fabric-interconnect uplinks.

There are two halves. Each iDRAC knows the MAC and label of the switch port each NIC sees over LLDP
(`GET /redfish/v1/Systems/System.Embedded.1/NetworkPorts/Oem/Dell/DellSwitchConnections`). Turning that MAC into
a leaf name, port and port details takes the ACI fabric, reached through BCS, an internal REST backend in front of
the ACI controllers: `POST /Login/getAuth` (a JWT), `GET /leaf_port_by_mac` (MAC to leaf and port) and
`GET /interface_info` (a port's speed, optic, AEP, policy, static bindings, LLDP and CDP neighbours).

The operator ran this mapping before with scripts against a ~750-server Dell fleet, and the brief (2026-11-30)
carries what that run learned; the list below keeps it, with its source. **None of the BCS behaviour has been
exercised against the real BCS by this repo**: the client is built from the brief and tested against fixtures.

## Decision

- **A job, not a collector:** `tools.collect_aci`, CronJob `<release>-aci-map` in the `server-scan` chart beside the
  other maintenance jobs (`aci`, off by default; see the 2026-11-30 update below), `17 1 * * 1` (Monday 01:17), `concurrencyPolicy: Forbid`,
  `backoffLimit: 0` (a rerun would spend the rate limit again; next week is the retry),
  `activeDeadlineSeconds: 43200`, triggerable from the Jobs page with a warning (ADR-0055). It implements no
  `ServerInventoryProvider` and never goes through `IngestService`.
- **It owns exactly one field, `Server.aci` (`ServerAci`), Dell only.** `None` = never scanned; `nics: []` = scanned,
  no NIC with a link. Per NIC: `nic_fqdd`, `switch_port_mac`/`switch_port_label`, `leaf`, `leaf_dn`, `port`, `speed`,
  `gbic`, `aep`, `mode`, `vpc_policy`, `static_bindings`, `lldp`, `cdp`, `stale`, `status`
  (`ok|link_down|unresolved|interface_error`) and `error`.
- **Written like the warranty sync (ADR-0070):** a revision CAS (`MongoServerRepository.set_aci`, 3 attempts, then
  counted as a conflict and retried next week), and only when the content changed: everything but `observed_at` is
  compared, so `observed_at` is when the content last changed. One `ACI_CHANGED` audit event per write
  (actor SYSTEM `aci`; data `fabric`, `first_scan`, `nics_before`/`nics_after`, `leaves_before`/`leaves_after`,
  `changed_nics` capped at 20).
- **`IngestService` carries `aci` forward** beside `openshift`, so every collector run, "Fetch now"
  (`POST /servers/{id}/refresh`) and `POST /servers/available` keep it and never re-read it.
- **Targets:** every Dell (`MongoServerRepository.aci_targets`) minus `INVENTORY_ACI_EXCLUDE_SERVERS` (exact name or
  substring, any case). A server with no BMC host, or whose site is not in `INVENTORY_ACI_SITE_FABRIC_MAP`, is logged
  in the run's error list and skipped.
- **Nothing that failed is "uncabled":** an excluded, unmapped or unreadable server keeps its stored `aci`
  untouched; a NIC whose lookup was skipped keeps its last-known entry (same switch MAC; a NIC that was `link_down`
  and is up again becomes `ok`, or `unresolved` with no leaf); a failed `interface_info` keeps the last details when
  the leaf and port are unchanged. A NIC that a *successful* iDRAC read no longer reports is dropped. An iDRAC body
  with no `Members` list is a failed read, not "no NIC"; a member with no `SwitchConnectionID` keeps its stored
  entry. NICs are stored in FQDD order and bindings sorted, so a reordered answer is not a change.
- **One server never stops the run** (as ADR-0062 for collectors): an iDRAC reader that raises, a malformed stored
  `aci`, or a failed write or audit for one server is logged and the run goes on. A CAS conflict rebuilds the
  section over the fresh stored one before retrying, so it never overwrites a newer write with a stale merge.
- **Two Mongo caches, successes only.** `aci_mac_cache` (`<fabric>|<mac>` to leaf and port, with `resolved_at`) is
  written the moment a lookup resolves, so a killed run resumes from it. `aci_interface_cache`
  (`<fabric>|<leaf_dn>|<interface>`) is reused for `INVENTORY_ACI_INTERFACE_CACHE_DAYS` (1). Keys are `_id`, no
  index. A miss is never cached; `--dry-run` writes nothing, caches included.
- **How the caches are invalidated.** A cable moved to another port needs nothing: the iDRAC then reports that
  port's own MAC, a different key. A change on the fabric side (a leaf renamed, renumbered or moved) keeps the MAC,
  so three things cover it:
  - a MAC older than `INVENTORY_ACI_MAC_CACHE_DAYS` (90) is looked up again (never a link-down NIC's), after the never-seen MACs and within
    the same budget. Each key expires at its own point in the last quarter of that age, so entries resolved
    together do not all hit the rate limit in one run. A skipped lookup keeps the cached answer; a miss deletes it;
  - a cached MAC whose port answers `/interface_info` with an error is looked up again in the same run;
  - The Jobs page offers "Run without cache" for this job: both purge flags (ADR-0055). They run only after BCS
    accepted a login, so a wrong password never empties a cache.
  - `--purge-mac-cache` (after a known fabric change) and `--purge-interface-cache` drop either cache. Both are
    skipped under `--dry-run`. By hand: `oc debug cronjob/<release>-aci-map -- python3 -m tools.collect_aci
    --purge-mac-cache`, which then runs a full pass. That bare pod is invisible to `concurrencyPolicy` and the Jobs
    page, so first check no `aci-map` Job is active.
  Residual risk: a renumbered leaf whose old node number now belongs to another switch answers without an error and
  is believed until the MAC is verified, up to 90 days.
- **Why the interface lifetime is 1 day, not 7:** the job is weekly, so a 7-day entry from last week's run is still
  a few minutes short of expiry and would be reused, leaving a port's AEP and mode up to two weeks old.
  `/interface_info` is not rate-limited, and a day still covers a rerun after a killed job.
- **A lookup budget:** `INVENTORY_ACI_LOOKUP_BUDGET_SECONDS` (36000), counted from the start of the run, stops
  starting new MAC lookups and rate-limit waits (`interface_info`, which is not limited, gets 30 minutes more), so a
  slow run still writes what it resolved before `activeDeadlineSeconds`; the rest keep their last-known data and are
  tried again by the next run. The chart refuses a budget less than an hour below the deadline.
- **Exit codes:** 0 done (per-server problems are `aci.server_error` log lines); 1 no BCS account could log in, or
  no non-excluded Dell server was read (no BMC host, unmapped site or failed iDRAC read, in any mix); 2 the
  configuration is incomplete or malformed, including a non-`https` BCS URL or an unreadable CA file (the message
  names the variable).
- **Logging, so a run can be followed from `oc logs`** (structlog, every event prefixed `aci.`): `config_loaded`
  (no secrets), `run_started`, one line per phase with counts and seconds (names in the 2026-12-01 update), `mac_lookup_progress` every 25
  never-seen lookups (done, total, ETA, budget left), `mac_reverify_planned`/`_progress`/`_stopped`,
  `mac_cache_changed` (old and new leaf and port), `mac_cache_purged`, `bcs_rate_limited`, `server_written` with the change summary, and
  `run_completed` with every count and `errors_by_kind`. An unmapped site, a failed iDRAC read and a failed write
  are ERROR; other per-server problems WARNING. `aci.logLevel: DEBUG` adds one line per iDRAC read, MAC
  lookup and BCS request (status, bytes, ms), for this job only.
- **Security:** the BCS accounts live in their own Secret, `<release>-aci-credentials`, mounted only by this
  CronJob (never in the shared credentials Secret, which the API pod mounts). The BCS URL must be `https`. TLS
  verification is a switch on each side (`bcsVerifyTls`, `idracVerifyTls`), each with an inline CA PEM in values
  (`bcsCaPem`, `idracCaPem`) that the chart renders into a ConfigMap. A BCS body is read up to 1 MiB and never
  stored: an unusable answer is a fixed sentence (`unrecognized BCS answer (HTTP 502)`). Stored and cached fabric
  strings are capped at 500 characters and 200 bindings, the interface cache keeps only the fields it uses, and a
  port that is not `1/36`-shaped is not trusted.
- **UI:** a Dell server's Connectivity tab shows the leaf-port view grouped by leaf; Cisco and HPE are unchanged.
  The History tab and Events page describe `ACI_CHANGED`. No new endpoint: `GET /servers/{id}` carries
  `ServerDetail.aci`; `/servers/rows` has no column for it.

### The operator's decisions (2026-11-30)

1. **The site-to-fabric map is the only source of a server's fabric.** The earlier scripts probed every fabric
   when a server's site was unknown and grouped servers by a `BCS_GROUP`; both are dropped. An unmapped site is a
   configuration gap to fix, logged as an error, never guessed at the cost of rate-limited lookups.
2. **The iDRAC login is the job's own** (`INVENTORY_ACI_IDRAC_*`, Helm `aci.idracUsername`/`idracPassword`),
   required, never the OpenManage collector's. It first shipped reusing that login; replaced the same day (see the
   update below).
3. **Every role sees the whole section**, viewer and personal tokens included (static bindings and LLDP/CDP too):
   it is network facts, not a credential, and the people who read it are not only admins.
4. **bmhgen does not consume `aci`**: `AvailableServerItem` is unchanged.
5. **No live or cache-only ACI refresh per server**: the Jobs page's "Run job" on `aci-map` is enough.

### Edge cases, with their source

From the operator's brief (the ~750-server run) unless marked otherwise; `app.domain.services.aci` and
`app.infrastructure.aci.bcs_client` implement them.

- **Some iDRACs drop a trailing zero from the last MAC group** (`...:38:80` reported as `...:38:8`): try it with `0`
  appended first (a one-digit group is never a valid MAC, so the reading itself is almost always a wasted
  rate-limited call), then as reported. Never left-pad (`08`): that is a different MAC.
- **Some iDRACs lose the last byte entirely** (`38:aa:09:dc:1b:`): nothing can be derived;
  `INVENTORY_ACI_MAC_FIXUPS` (JSON, corrupted to true MAC, hand-verified) is the only repair. Without one the NIC is
  `unresolved` with an error naming the variable.
- **`SwitchConnectionID: "No Link"`** is a NIC with no cable or no LLDP: not stored. **`StaleData: "Stale"`** is a
  link that is down, the rest last-known: such a NIC is not looked up unless the MAC is cached, and is
  `link_down`.
- **`/leaf_port_by_mac` is rate-limited per username, 10 a minute and 50 an hour, per BCS pod.** Each account keeps
  its own JWT and pacing: 20 s between calls to start, shrinking ×0.95 on success to a 15 s floor, growing ×1.6 on a
  429 to a 90 s ceiling, plus a 70 s cooldown after a 429, which also rotates to the next ready account. When every
  account answers 429 the job waits and tries the same MAC again (2026-12-01 update on waiting). More accounts
  (`INVENTORY_ACI_BCS_ACCOUNTS`) are the only way to go faster. `/interface_info` is not limited (4 at once).
- **Login answers `{"answer": "<jwt>"}`; a rejected one answers `{"answer": "false"}`**, or a 401/403, which disables that account
  until its password is changed. A 5xx, a 429, a timeout or an unexpected body does not at once: the account waits 70 s
  before the next login, and three unexpected answers in a row disable it too (2026-12-01 update).
- **An expired token is a 401 whose body says `Error decoding token`**: the client recognises the body whatever the
  status (except a 429, which is always a rate limit), also treats any 401 as expiry, and logs in again once. A token
  still refused after that is a skipped lookup or a failed `interface_info`, never a miss or a port error, so it
  never erases stored data.
- **An auth failure once came back from `/interface_info` as an empty body with no error and poisoned the scripts'
  cache**: only a body with at least one enrichment key and no `error`/`message` is cached (`is_interface_data`).
- **`interface_info` needs the leaf's DN, which BCS does not return:** pod from a `-P<N>-` segment of the leaf name,
  else 1 (a wrong pod returns junk, not an error); node = the first number in the name.
- **The `interface` argument is the port number alone** (`1/36` is sent as `36`), **but a breakout port is sent
  whole** (`1/5/4`).
- **The fabric answers in sentences** (`no aep on this interface`, `no static ports for this interface`,
  `there's no sfp on this interface`, `no lldp is detected on the other side`): stored verbatim, never parsed.
- **Mode is derived from the AEP name:** matching `/access/i` is `access`, any other AEP `trunk`, none (or the
  `no aep` sentence) `null`.
- **A MAC the fabric does not know** (the server is cabled to switches outside the fabric) is a miss: never cached,
  so it is looked up again every week. Put such servers in `INVENTORY_ACI_EXCLUDE_SERVERS`.

## Alternatives rejected

- **A REST `PATCH` endpoint the job calls.** Every other job writes MongoDB directly (ADR-0024, ADR-0070); an
  endpoint would add an auth path and a public write surface for one batch writer.
- **Python's `urllib` (the scripts' choice).** `httpx` is already the project's HTTP client, with async, timeouts and
  a test transport.
- **JSON state files on disk** (the scripts' MAC cache and resume point). A CronJob pod has no persistent disk; the
  caches are Mongo collections.
- **`flock` against overlapping runs.** `concurrencyPolicy: Forbid` does it at the scheduler.
- **A live ACI read in `POST /servers/available` or "Fetch now".** Operator discussion 2026-11-30: a burst of those
  would spend the BCS rate limit the weekly job needs, and an API request cannot wait minutes for a paced lookup. A
  refresh that rebuilds `aci` from the caches only is a possible later step.

## Consequences

- **The first run is cold and slow:** every MAC goes to BCS at ~20 s or more per lookup per account, so a
  1,000-NIC fleet needs several hours with one account (hence the 12 h deadline and the budget). Later runs hit
  the MAC cache and look up new MACs, MACs due for verification and cached MACs whose port errors. A run after
  `--purge-mac-cache` is as slow as the first.
- A port that errors every time (a `no node id in leaf name` leaf included) costs one lookup a week, like a miss.
- **Every miss costs a lookup every week** until the server is excluded.
- `INVENTORY_ACI_SITE_FABRIC_MAP` (`aci.siteFabricMap`) must be filled before enabling: an empty map is
  a configuration error (exit 2), a partial one skips every Dell on an unlisted site.
- **BCS is unverified live from this repo** (endpoints, bodies, the 401 marker and the rate limit are the operator's
  brief): the first real run is its field pass, as each collector's was.
- `aci` changes `revision`/`updated_at` when it is written, as `openshift` does, so a written server is re-sent by
  the list ETag; an unchanged one is not touched.
- Rolling the API back past this release keeps working on the stored field (an older `Server` ignores the unknown
  `aci` key) but an older events page cannot decode `ACI_CHANGED`, as with ADR-0071. A `status` a later release adds
  reads as `unresolved` here.
- **A writer on an older image drops `aci`**: an older collector (a rollback, or a release not yet bumped) rebuilds
  the document without the field. The next weekly run writes it back from the MAC cache, at the cost of one
  `ACI_CHANGED` event per server.
- **The default pacing is above the documented hourly cap** (20 s/15 s floor is 180-240 calls an hour against 50):
  kept because the operator's run tolerated it; a 429 cools the account for 70 s and rotates. If the first real run
  logs many `aci.bcs_rate_limited` lines, raise the floor toward 72 s.

## Update 2026-11-30: the job moved to the server-scan chart

It first shipped (7.3.0) as `collectors.aci` in `server-scan-collectors`. The operator rejected that: a collector is
what collects servers, and this job only annotates servers already collected. It is now `aci` in `server-scan`, so it
runs the API's own image tag (no hand bump), uses the platform's ConfigMap and db Secrets, and CI syncs its templates
to the platform repo. The iDRAC login is now the job's own and required, `aci.idracUsername`/`idracPassword`
(`INVENTORY_ACI_IDRAC_*`, with `_PORT` and `_VERIFY_TLS`): no fallback to the OpenManage login (operator, which
replaces the earlier "reuse the OpenManage collector's credentials"). It sits with the BCS accounts in
`<release>-aci-credentials`, mounted by this CronJob only. The Python module keeps its name.

## Update 2026-12-01: written server by server, and credentials re-read while running

**Writes.** The job first ran in fleet-wide phases and wrote only after the last lookup, so a cold run showed nothing
for hours and a killed pod saved no server (operator). Now, after every iDRAC is read:

1. servers whose MACs are all cached are read and written, 4 at once. This phase never calls the rate-limited lookup;
2. servers with a never-seen MAC are taken one at a time: look up, read their ports, write. New MACs come first;
3. a server with a cached MAC whose port answers with an error (left unwritten by 1 and 2) is taken one at a time:
   look the MAC up again, then write;
4. cache entries due for re-checking are looked up one by one, and a server whose answer changed is written again at
   once (counted once; each write is its own `ACI_CHANGED`).

Every rate-limited lookup therefore happens in a one-at-a-time phase, so account pacing needs no lock and no healthy
server waits behind a slow lookup. Each port is read once per run. The lookup budget, the caches, CAS and per-server
containment are unchanged, and so is the number of BCS lookups. Phase events are `phase_selected`, `phase_idrac_done`,
`phase_planned`, `phase_cached_servers_done`, `phase_lookup_servers_done`, `phase_port_errors_done` and
`phase_rechecks_done` (replacing `phase_macs_done`, `phase_interfaces_done`, `phase_writes_done`), and
`mac_lookup_progress` also says `servers_written`.

**Credentials.** Environment variables are fixed when a pod starts, but the files of a mounted Secret are updated
inside a running pod (Kubernetes documentation, "Secrets": mounted Secrets are updated automatically, `subPath`
mounts are not), typically within a minute or two. The CronJob mounts `<release>-aci-credentials` (and, with
`aci.existingSecret`, that Secret's BCS key) as a projected volume at `INVENTORY_ACI_CREDENTIALS_DIR`, without
`subPath` and no longer as `envFrom`. The BCS accounts are re-read before each server and each lookup, the iDRAC
login before each iDRAC read. An added user or changed password is logged in at once (a changed password clears a
rejection); a removed user is dropped; unchanged users keep their pacing; a malformed or empty value keeps the
current one. A BCS login runs once at a time per account, so a wrong password is not sent several times at once; a
401/403 or `"false"` disables the account until its password changes, any other failure waits 70 s, and three
unexpected non-429, below-500 answers in a row disable it. A mounted value is used byte for byte, as the environment
variable was. A password change keeps the account's pacing. Every
failed BCS login is ERROR (`bcs_login_rejected`, `bcs_login_failed`), `bcs_accounts` lists the
failing users, and `bcs_logins_failed` repeats them at the end of the run.

With `aci.existingSecret` only its `INVENTORY_ACI_BCS_ACCOUNTS` key is read (other keys, once environment variables,
are now ignored); the volume source is `optional`, so a missing Secret or key still ends in the job's exit 2.

Limits: a password containing `,` or `:` needs the JSON list, or part of it is read, and logged, as another user name;
more users help only if BCS limits per user (never verified live); a MAC skipped before the change waits for
the next run, as does an iDRAC already read with a wrong password; if no user can log in at start the job still exits
1; if every user is rejected mid-run the remaining lookups are skipped at once, usually before anyone can fix it.

**Details that survived a reuse or a second write.** A server written twice in one run merges against what it held when
the run started, so a failed port read on the second write keeps the original details. `written` counts a server once
even if a later rewrite of it conflicts.

**Found in review, outside this job:** `httpcore`'s DEBUG trace prints response headers, so any Redfish run at
`logLevel: DEBUG` logged session `X-Auth-Token`s. `configure_logging` now pins that logger to INFO.

## Update 2026-12-01: a rate limit on every account is waited out

The first live run logged `lookup skipped ... every BCS account was rate-limited` (operator): once every account had
answered 429, that MAC was given up for the week, and the next one usually hit the same wall, with hours of budget
left. Now `AciMappingService` waits 70 s, then 300 s, then 600 s for each further try, and sends the same MAC again;
the next MAC starts at 70 s. The pause is slept in 60 s steps, re-reading the credentials after each, and ends at once
when they change, so adding a user unblocks a waiting run. A pause that would pass the lookup budget is not taken: the
MAC is skipped as before and the server is still written. No lookup is sent at or after the budget, whether a
pause, the account's own pacing or a slow credential reload would carry it past. An account whose expired token cannot
be renewed is passed over for the next, so it never hides that the others are rate-limited. Only a real 429 is waited for (`LeafPort.rate_limited`);
accounts that are rejected or cannot log in are skipped, and no longer reported as "rate-limited". Each pause logs
`aci.waiting_for_rate_limit` (MAC, seconds, budget left); `run_completed` adds `rate_limit_waits` and
`rate_limit_wait_seconds`.

The pauses grow because it is unknown whether BCS counts a rejected request against its hourly window. Waiting does not
raise the limit: at 50 an hour, one account resolves about 500 MACs in a 10 h budget. Successful lookups are cached, so
the next run (or "Run job") continues with the rest.
