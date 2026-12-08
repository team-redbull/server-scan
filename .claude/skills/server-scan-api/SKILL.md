---
name: server-scan-api
description: Queries the Server Scan REST API to answer questions about the bare-metal server fleet - list or count servers by vendor, site, zone, conf type, the zone of a pair of switches (leaves or FIs), health, role, OpenShift cluster or availability, look up one server, read audit events, site overviews, health policies, server configurations (confs, the hardware specs) and warranty end dates. Use whenever the user asks for servers ("all Dell servers in bat yam", "which servers are available", "what changed on server-12", "how many critical servers per site", "servers in az1", "all c206 servers") or mentions Server Scan, the inventory API, or the fleet.
when_to_use: Also for questions about a server's BMC address, MACs, maintenance state, cluster membership or why its health changed.
allowed-tools: Bash(curl *) Bash(jq *)
---

# Server Scan API

Server Scan is an air-gapped inventory of ~2,500 physical servers (Dell, Cisco, HPE,
standalone Redfish) plus OpenShift Virtualization VMs (`kubevirt`). Collectors write to MongoDB; this REST API reads it. You answer
fleet questions by building `curl` requests, never by guessing.

## Connection - edit these two lines for your environment

```
BASE_URL=https://server-scan.example.internal
AUDITOR_TOKEN=REPLACE_WITH_AUDITOR_TOKEN
```

Create your own token on the server's **Claude Skill** page in the UI (it is tied to you and read-only).
The values above are placeholders. In the air-gapped environment, replace both lines
here (do not commit the real token). Treat `AUDITOR_TOKEN` as a secret: pass it only in the
`Authorization` header and never echo it back to the user or print it in command output.
If the token is still the placeholder, ask the user for it before calling anything. If the
deployment has auth turned off, the header is simply ignored.

```bash
api() { curl -sS -H "Authorization: Bearer $AUDITOR_TOKEN" -H "Accept: application/json" "$BASE_URL$1"; }
api "/api/v1/servers?vendor=dell&site_id=tlv&page_size=200" | jq '.items[] | {name, model, health: .health.overall}'
```

Each Bash call starts a fresh shell, so begin every command with the two variable lines
and the `api()` line; the recipes below assume them.

The auditor token is read-only and, unlike the viewer token, may read the audit trail (the
events endpoints). Stay on GET: the write endpoints (maintenance, reservation, reclassify, health recalculate, refresh, delete, zone, conf type, switch-pair zone, cluster decommission) need
the admin token (so does `/api/v1/jobs`, which starts and reads collector Jobs), and you only use them when the user explicitly asks. If this holds a viewer
token, everything works except events, which answer `403`.

## Choose the endpoint

| The user wants | Call |
|---|---|
| Servers matching vendor / site / zone / conf type / health / role / cluster | `GET /api/v1/servers` with filters (below); zone is `az1`-`az3`, conf type like `c206` or `c2.1`, both accept `unassigned` |
| The zone of a pair of switches (two leaves or FIs, any order) | `GET /api/v1/switch-pairs/zone?switch=leaf-1140&switch=leaf-1141`: `{switches, zone}`, or `404` when nobody mapped that pair |
| Free-text find by part of a name, serial or model | `GET /api/v1/servers?search=<text>` |
| Servers connected to a fabric interconnect (Cisco UCS; the name is the UCS domain's, shared by FI-A and FI-B) | `GET /api/v1/servers?search=fi-tlv-12` (a prefix match, so `fi-tlv-1` also matches
`fi-tlv-12`; list items carry no fabric names, so confirm with `fabrics` from `/servers/rows`) |
| Servers on a leaf switch or switch-port MAC (Dell) | `GET /api/v1/servers?search=leaf-625` (or the MAC) |
| Counts or group-bys across the whole fleet (per site, per health) | `GET /api/v1/sites` first; for anything else `GET /api/v1/servers/rows`, then `jq` |
| One server in full detail (hardware, NICs, BMC, health reasons) | `GET /api/v1/servers/{id}` (id comes from a list result) |
| The physical server (and CPU) a KubeVirt VM runs on | `GET /api/v1/servers/{id}/vm-host` |
| What happened to a server or the fleet | `GET /api/v1/events`, `GET /api/v1/servers/{id}/events` |
| What the rename sweep did (renamed, dry run, no conf matched) | `GET /api/v1/events?event_type=RENAME_REQUESTED` (`data.outcome`, `data.name_to`, `data.nearest_confs`) |
| Which ACI leaf / port / AEP a Dell server's NICs are cabled to | `GET /api/v1/servers/{id}` (`aci.nics[]`); what changed: `GET /api/v1/events?event_type=ACI_CHANGED` |
| Servers to provision a BareMetalHost on | `GET /api/v1/servers/available` to look, `POST` to take one - see the warning below |
| Server configurations (specs) | `GET /api/v1/confs`, `GET /api/v1/confs/{conf_id}` |
| Why a health verdict exists | `GET /api/v1/health-policies`, `GET /api/v1/classification-rules` |

`/api/v1/servers` filters are plain query parameters, combined with AND. The accepted
keys are exactly: `site_id`, `zone` (`az1`/`az2`/`az3`), `conf_type` (e.g. `c203`, `c2.1`), `vendor`,
`manager_id`, `installation_type`, `health_overall`, `maintenance` (true/false), `source_provider`,
`openshift_state`, `cluster_name`, and `stale` (true/false). `zone` and `conf_type` also take
`unassigned` for servers with none set. Any other key returns `400 UNKNOWN_FILTER` listing the allowed ones, so
a wrong guess is cheap - but do not invent filters; use `/servers/rows` + `jq` for anything
else (model, MCE, MAC, BMC host, reachability).

Filter values are case-sensitive (`search`, `name`, `pattern` and an events `server_name` are not):

- `vendor`: `dell` `cisco` `hp` `standalone` `kubevirt` (HPE is `hp`; `kubevirt` is an OpenShift Virtualization VM)
- `site_id`: the lowercase site code, e.g. `tlv`; `unassigned` for servers whose name has no site. List the real codes with `GET /api/v1/sites`.
- `health_overall`: `HEALTHY` `WARNING` `MAJOR` `CRITICAL` `UNKNOWN`
- `installation_type`: `UPI` `HOSTED_CLUSTER` `MCE` `UNCLASSIFIED` (`MCE` = the name contains `-mce-` or `-seed-`)
- `openshift_state`: `AVAILABLE` (no cluster is using it) or `INSTALLED`
- `source_provider`: `UCS_CENTRAL` `INTERSIGHT` `OPENMANAGE` `ONEVIEW` `REDFISH_STANDALONE` `KUBEVIRT`

Paging: `page_size` defaults to 50, max 200. The response has `page.next_cursor` and
`page.has_more`; pass `cursor=<next_cursor>` with the same filters until `has_more` is
false. Add `with_count=true` for a total. Sort with `sort` (`name` default, `serial`, `model`,
`updated_at` (last content change), `last_seen_at` (last confirmed by a collector), `openshift_state`, `cluster_name`, `mce_name`) and `sort_desc=true`.
When the user wants "all" servers, loop on the cursor rather than silently returning page one.

## Recipes

```bash
# All Dell servers in Tel Aviv, every page
c=""; while :; do r=$(api "/api/v1/servers?vendor=dell&site_id=tlv&page_size=200${c:+&cursor=$c}");
  echo "$r" | jq -c '.items[] | {id, name, model, health: .health.overall}';
  [ "$(echo "$r" | jq .page.has_more)" = true ] || break; c=$(echo "$r" | jq -r .page.next_cursor); done

# Free servers in tlv that are healthy
api "/api/v1/servers?site_id=tlv&openshift_state=AVAILABLE&health_overall=HEALTHY&page_size=200"

# Fleet-wide breakdown the list endpoint cannot filter: Cisco servers by model
api /api/v1/servers/rows | jq -r '.items[] | select(.vendor=="cisco") | .model' | sort | uniq -c

# Physical servers whose warranty has expired (warranty_found null = never looked up, e.g. a VM)
api /api/v1/servers/rows | jq -r --arg today "$(date +%F)" \
  '.items[] | select(.warranty_found and .warranty_expires_on != null and .warranty_expires_on < $today) | "\(.name) \(.warranty_expires_on)"'

# Per-site totals and health in one call
api /api/v1/sites | jq '.items[] | {site_id, total, by_health}'
```

`/servers/rows` returns the whole fleet (~190 KB gzipped) in one response with flat fields
(`name, vendor, server_type (physical|vm), model, site_id, health, health_reasons[] ({severity, message, policy_key,
policy_name}: the fired policies), installation_type, openshift_state, cluster_name,
mce_name, bmc_host, serial, macs, leaves, aci_macs, maintenance, reservation, stale, reachable, warranty_found, warranty_expires_on`,
plus `warranty_expiring_days` on the response). Prefer it for
grouping, counting or filtering on a field the list endpoint lacks.

## Gotchas

- **`GET /servers/available` reads the stored data only** (no vendor call, no lock), so it is safe to answer "which servers could I use" with it: give exactly one of `name` (exact) or `pattern` (regex), keep `count` small (max 20), and use `max_health` (the worst acceptable tier, never `health`). **`POST /servers/available` locks a server and needs an admin token: never call it to answer a question**, only when the user is actually provisioning. Otherwise answer "which are free" with the `openshift_state=AVAILABLE` filter above.
- **Health is a verdict, not a reading.** `UNKNOWN` means nothing could be read, not "fine". A server with `reachable=false` (BMC down, or its record could not be processed: read `unreachable_reason` and `unreachable_detail` on the detail endpoint) is `CRITICAL`. `stale=true` means the collectors have not seen it for 12 h - say so rather than presenting old data as current.
- **Availability is about clusters, not names.** A server named `ocp4-prod-...` can be `AVAILABLE`; trust `openshift_state`.
- **Errors are RFC 9457 JSON** (`application/problem+json`) with a stable `code`. Read `code` and `detail` (cut to 1,000 characters, ending `… [N more characters cut …]`; the full text is in the server log under `request_id`), fix the request, and retry once: `UNKNOWN_FILTER`, `PAGE_SIZE_TOO_LARGE`, `CURSOR_FILTER_MISMATCH` (cursor reused with different filters), `NOT_FOUND`. `401` means the token is wrong or expired, or (a personal `ssk_` token) its user is on the blocked list; `403` means a write was attempted with a read-only token, or events were read with a viewer token. Do not retry either - tell the user.
- Keep output small: pipe through `jq` to the fields the user asked about instead of dumping full documents.

## More detail

- Response fields, `available` and events parameters, every endpoint: [references/endpoints.md](references/endpoints.md)
- Interactive docs on a running instance: `$BASE_URL/docs`
- Design background (not shipped with this skill): the operator's Server Scan repository, ADR-0032 (available lookup), ADR-0063 (reserve and verify), ADR-0034 (login, roles, tokens)
