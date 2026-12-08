---
paths:
  - "backend/app/infrastructure/providers/**"
  - "backend/app/infrastructure/credentials/**"
  - "backend/app/domain/ports/provider.py"
  - "tools/run_collector.py"
  - "backend/app/infrastructure/providers/factory.py"
  - "tools/verify_*.py"
  - "docs/*-collectors.md"
  - "deploy/helm/server-scan-collectors/templates/*"
  - "tools/collect_aci.py"
  - "backend/app/infrastructure/aci/**"
  - "backend/app/application/services/aci_mapping.py"
  - "backend/app/domain/services/aci.py"
---

# Collectors — read before touching a provider

Loaded only when a collector file is open. Full detail is in the ADR each
item names; the dated validation history is in
`docs/notes/2026-09-13-claude-md-archive.md`.

## The architecture

There is no single sync process. Each vendor gets a
`ServerInventoryProvider` (`app.infrastructure.providers.<vendor>`, the seam
`app.domain.ports.provider` defines and `providers.fake` exercises), and each
manager *type* gets a Kubernetes `CronJob` running
`tools/run_collector.py --manager-type <TYPE>`. A run resolves that type's
endpoint + login from settings (`EnvConnectionResolver`: one endpoint, one
login per type — that is the whole connection config; a half-configured
vendor raises `ManagerNotConfiguredError` naming the variables), talks to
the vendor API, normalizes into `ProviderServer`, and feeds `IngestService`
— classify, health-evaluate, audit, upsert, one write per server. A
`Manager` document is written per run as a *projection* of that config
(`manager_for`), never its source: `mgr_<type>`, except `mgr_kubevirt_<cluster slug>` (ADR-0060,
one KubeVirt collector per cluster). A collector never talks to the API. The CronJobs are the
`deploy/helm/server-scan-collectors` chart, not `server-scan`.

**`UCS_MANAGER` is the one carve-out: a login with no endpoint** and no
CronJob — `UCS_CENTRAL` discovers every domain's address at runtime and logs
into each with `INVENTORY_UCS_MANAGER_USERNAME`/`_PASSWORD`. Its absence
from `PROVIDER_FACTORIES` is deliberate.

Six collectors: `UCS_CENTRAL`, `INTERSIGHT`, `OPENMANAGE`, `ONEVIEW`,
`REDFISH_STANDALONE`, `KUBEVIRT` (VMs, ADR-0058). All six have had a live
field pass (KubeVirt's 2026-11-08); each of the five physical ones
found at least one defect the contract alone could not (ADR-0009/0014,
0017, 0020, 0022, 0016 — their dated updates).

## The provider contract

- **`None` means "could not read this run"; `()`/`0` means "read, none".**
  `IngestService` carries the stored value forward for `None` and records
  the path in `Server.unread_fields` (rebuilt every ingest, never merged).
  Collapsing the two once wrote zeros over good data and reported a failed
  drive as recovered (ADR-0016).
- **`reachable=False`** = BMC not reached, with an `unreachable_reason`
  (closed vocabulary, ADR-0037); every optional field is `None`, nothing
  is blanked. `OPENMANAGE` and `REDFISH_STANDALONE` write it for every
  per-host failure (dead, rejected login, TLS, budget, protocol); a
  standalone stub has `serial=None` and is matched at ingest by
  `(source_provider, BMC host)`. `ONEVIEW` gets it from an unauthenticated
  `GET /redfish/v1` probe (`bmc_probe.py`). `KUBEVIRT` writes it only for a VM that failed to map (the
  "BMC" is the shared facade, see ADR-0062). It drives the `bmc` health category. A server a manager still lists keeps `listed_at` fresh even
  while unreachable; pruning reads `listed_at`, never `last_seen_at`.
- **One bad server never aborts anything but itself** (ADR-0062). A provider's per-server mapping runs in
  `try/except Exception` and calls `ServerInventoryProvider._contain_server_failure(...)` (log
  `<vendor>.server_failed` with name/id/serial/stage/endpoint + traceback, `_record_error`, count), then
  yields the `reachable=False` stub it returns (`unreachable_reason=COLLECTION_ERROR`, `unreachable_detail` = the
  cause). Read the identity from the **raw** record before mapping, never from the mapper. **A stub needs a real
  serial** (a serial-less record is a new document at ingest; only `REDFISH_STANDALONE` matches by BMC host): with
  none the helper returns `None` and the failure is only logged and recorded. The recorded message must contain neither
  benign marker, or the run exits 0. **Exit 3 normally; exit 1 when at least 5 and over 20 % of the servers failed**
  (`is_systemic_failure`). A wrapper provider must delegate `servers_seen`/`server_failures`; a provider that wraps
  engines (UCS Central over UCS Manager, OpenManage over Redfish) merges their errors and failure counts. A bulk
  step or a generator-level failure still aborts (it has no per-server unit); `parse_bmc_address` never raises.
- **No `site_id`** — parsed from the name at ingest. **`nic_macs` is the
  minimum; `nics` the richer view.** `interface_kind` is `PHYSICAL` or
  `VNIC`; only PHYSICAL counts as a fabric path.
- **`collect()` is the template method** (ADR-0023): resets
  `collection_errors`, wraps `_list_servers()` in `aclosing`. Call
  `super().__init__()`. `_list_servers` is a plain `def` returning
  `AsyncGenerator` — ADR-0023 says why an `async def` stub breaks ty.
- **`get_one(ServerIdentity) -> ProviderServer | None`** (ADR-0032) is the
  sixth abstract method, for `GET /servers/available`'s live recheck.
  Fetch that one server directly — a scoped `$filter` (Intersight), a
  direct-by-URI/DN read (OneView; UCS Manager's `query_dn(hierarchy=True)`),
  a single-host recollect (Redfish; OpenManage via a one-off target), one
  System read by its `external_id` path (KubeVirt), or
  a small directory query plus per-domain delegation (UCS Central).
  **Never `_list_servers()` re-run and filtered.** `FakeProvider` has a
  test-only `get_one_overrides`. Intersight's owner-relation `$filter`s
  are unverified live.
- **Provider construction lives in `app.infrastructure.providers.factory`**
  (`PROVIDER_FACTORIES`, `build_provider`, `build_provider_for_manager_type`,
  `manager_for`, `resolve_name_pattern`), not in `tools/run_collector.py`,
  which imports it. `app` must never import `tools`: it is not an
  installed package, and `uvicorn --app-dir backend` (the README's quick
  start) cannot see it — that import shipped once (2026-09-13) and
  worked only through uvicorn's default `--app-dir .`.
- **Every collector reports PSUs.** An `Absent` supply is dropped, never
  failed; a PSU `health` is `UP`/`DOWN`/`DISABLED`/`UNKNOWN`, **never a
  `HealthSeverity`** — this exact confusion has shipped three times, last
  in OneView (fixed 2026-09-07). Redfish `Warning` -> `UNKNOWN` on purpose.
  `KUBEVIRT` sends `()` (a VM has none, "read, none").
- **GPU VRAM**: only Redfish (and so Dell) reads it; OneView/Intersight/UCS
  hardcode `None` and `GpuCatalog` fills it in at ingest (ADR-0021). A
  value a provider read is never overridden.
- **A UCS server's name comes from its service profile**, never
  `computeBlade.name`. **Cisco vNICs populate `nics`** (2026-09-10) with
  `link_state=UNKNOWN` on ~99.75% of real ones — that is the field's
  meaning, not a bug; `cisco_eno_names` names them `eno5, eno6, …`.
- Vendor SDKs are synchronous — go through `run_abandonable`
  (`app.infrastructure.blocking`), never call them from the loop.
  **`ucsmsdk` 0.9.18's ~32 `SyntaxWarning`s are filtered** (pytest
  `filterwarnings`, `PYTHONWARNINGS` in the Containerfile), scoped to the
  one message; `W605` in the ruff gate keeps our own escapes honest.

## Name filtering

A collector only ingests names matching `INVENTORY_COLLECTOR_NAME_PATTERN`
(`^ocp`; empty = everything), applied as `_NameFilteredProvider` in
`run_collector.py`, not in `IngestService` (so `--dry-run` cannot lie).
`REDFISH_STANDALONE` is exempt from the global (`UNFILTERED_TYPES`) — a
BMC does not know the name; its inventory file is the filter. Per-type
overrides (`INVENTORY_<TYPE>_NAME_PATTERN`) are `str | None`: unset
inherits, **explicitly empty opts out**, and an override beats the Redfish
exemption. **All of it is reconciled in `resolve_name_pattern` and every
reader goes through it** — three collectors prune on the pattern before the
wrapper sees anything (OME skips BMCs, Central skips domains, OneView skips
per-server calls), so a factory reading `Settings` itself would prune on
the global and filter on the override, silently.

## Per-vendor decisions a session is most likely to get wrong

- **`INTERSIGHT`** (ADR-0017): not a login — every request is signed
  (`INVENTORY_INTERSIGHT_API_KEY_ID`/`_API_KEY_PEM`, hand-rolled on
  `httpx`+`cryptography`, no key file); cost flat in fleet size (~120
  requests for 10k servers, join tables in memory, `$select` everywhere);
  deliberately skips `ManagementMode == UCSM` because `UCS_CENTRAL` owns
  those and both writing one document would flip it per run
  (`INVENTORY_INTERSIGHT_MANAGEMENT_MODES` overrides). Reachable from the
  air-gapped site only via the on-prem appliance. `TotalMemory` is MiB.
  Open: the DOWN/CRITICAL side of its `"OK"` vocabulary; `FlexUtil`/
  `FlexFlash` boot storage (real, not implemented).
- **`OPENMANAGE`** (ADR-0020, `docs/dell-collectors.md`): identity from two
  OME bulk calls, hardware from each iDRAC over Redfish — two logins
  (`INVENTORY_OME_*` + `INVENTORY_OME_BMC_*`), refuses to start without
  both. Service Tag is `Oem.Dell.DellSystem.NodeID`, **not**
  `ComputerSystem.SerialNumber` (confirmed on iDRAC9 only); BMC address is
  `DeviceManagement[0].NetworkAddress`, **not** `TargetName`/`DeviceName`
  (OME's "Server Device Naming" setting can make those an OS hostname); the display name is only a fallback
  and only when it is an IP, otherwise the server is a CRITICAL `not_an_idrac` stub (2026-11-05, ADR-0037). **The profile's
  `LastRunStatus` is the last deployment run** (ADR-0066): 2070 Failed is CRITICAL, 2060 Completed HEALTHY,
  every other id UNKNOWN; only this collector writes `Server.profile_deployment`.
- **`REDFISH_STANDALONE`** and **`OPENMANAGE`** (ADR-0016, ADR-0037): every per-host failure
  (unreachable, rejected login, TLS, blown budget, protocol) is
  ERROR-logged and yields a stub with a reason; only a plain unreachable host
  or a rejected login is benign (exit 0) — a TLS failure, blown budget or
  protocol error is still recorded and makes the run PARTIAL (3).
  **Nothing skips a BMC (2026-09-12)** — the `_AuthGuard` breaker is
  deleted at the operator's explicit direction; the lockout risk (Lenovo
  XCC, hour-long iDRAC IP block) is theirs. Do not re-add without asking.
  **A GPU-baseboard tray is "has a GPU, no CPU," not "every processor is
  a GPU"** (2026-09-15) — a real tray's FPGA/NVSwitch companions in
  `Processors` must not disqualify it; `has_only_gpu_processors` still
  treats a missing `ProcessorType` as a CPU, matching `cpu_summary`'s own
  default. **A GPU reported only as a `PCIeDevice`** (never `Processors`)
  needs `INVENTORY_REDFISH_PCIE_GPU_DETECTION=true`, off by default — see
  ADR-0016's 2026-09-15 update for the vendor-ID+description heuristic
  and its confidence level (NVIDIA confirmed live; AMD/Intel are not).
  **Two distinct real shapes exist and both are checked**:
  `Chassis.PCIeDevices` (a real collection, `$expand`-eligible) and
  `ComputerSystem.PCIeDevices` (a direct link array — confirmed live on
  a DGX H100, where named-property `$expand` on it silently returned
  zero of 133 real entries). Never trust an empty `$expand` result
  without checking `Members@odata.count` first. **A PCIeDevice's
  `Manufacturer` can pack a raw PCI vendor+device ID** (`"10DE20B2"`,
  not a real name) — `_BUILTIN_PCI_DEVICE_MODELS` (operator-extensible via
  `INVENTORY_REDFISH_PCIE_GPU_MODELS`) resolves the ones cross-checked
  against the PCI ID Repository (pci-ids.ucw.cz — not a Cisco list;
  PCI-SIG assigns vendor IDs, this repo aggregates every vendor's own
  device IDs) to a `GpuCatalog`-matchable string so VRAM enriches
  automatically. **PSU `power_watts` reads a separate linked
  `PowerSupplyMetrics.InputPowerWatts`**, never a property on
  `PowerSupply` itself — the same "telemetry lives one link away"
  pattern GPUs already use. **A blank/whitespace `Model` or
  `SerialNumber` falls back to `Chassis.ProductName`/`SerialNumber`**
  (`mapping._model`/`_chassis_serial`, confirmed live on the operator's
  own DGX/HGX fleet — an unprogrammed SMBIOS serial minted a fresh
  document every collector run until this shipped). A real value always
  wins, the chassis is fetched only when actually needed, and the
  chassis serial is refused when `Chassis.Links.ComputerSystems` names
  more than one system (a shared enclosure's serial cannot be attributed
  to just one of them). A record still serial-less after all sources
  logs `redfish.no_serial`. **A mid-run 401 (session expiry, not a
  rejected login) is re-established once in-client** — confirmed live on
  a BMC with a 30s `SessionTimeout` shorter than one slow `$expand`
  response — capped by `_MAX_REAUTHS` per `RedfishClient` instance, never
  raising `RedfishAuthError` for it; `_login`'s own 401 stays untouched
  and never retried (ADR-0016, 2026-09-17 update).
- **The PCIe GPU scan never reads a device twice and reads 3 at once** (ADR-0016, 2026-12-08):
  `pcieGpuConcurrency` (1 = serial) also sets the client's `max_connections`; a parallel failure is retried alone.
- **An `$expand`ed body is trusted only when it holds what the mapper reads** (ADR-0016, 2026-12-08): PCIe needs
  `Manufacturer` and `Description`, else that device is re-read alone; every DIMM needs capacity, serial and status (or is
  an empty slot), else all of `Memory` is read member by member.
- **`REDFISH_STANDALONE`'s `smbios_serial = true`** (ADR-0016, 2026-12-06): on an ATEN-based iLO4-class BMC Redfish's
  `SerialNumber` is the SMBIOS *Version* string, the real serial is only at `POST /cgi/ipmi.cgi` (`aten.py`, login
  fields `name`/`pwd`). Opt-in per host/group/default, never probed otherwise (a wrong-firmware login can count
  toward a lockout, and the breaker is deleted). It wins over the whole chain in `mapping._resolve_serial` and names
  the failure stub too; any CGI failure only warns and the Redfish serial applies. One login, lone-System BMCs only,
  logout needs `Content-Length: 0`, a dead session is a 200 HTML page, and turning it on mints new documents (the old ones stay).
- **`ONEVIEW`** (ADR-0022, `docs/hpe-collectors.md`): **one collection
  standard for all HP hardware, whatever its iLO generation** — no Redfish
  pass, no BMC credentials, `mpModel` reported but never branched on. An
  explicit operator decision for a mixed iLO 4/5/6 estate; not up for
  re-litigation in code. Three bulk calls (`expand=all`) plus bounded
  per-server `/powerSupplies`, `/processors` and `/networkAdapters` fallbacks
  (one `_Fanout` each), each switchable off; `/processors` is the only source
  of `cpu_threads`, `/networkAdapters` of link state (joined onto `portMap` by
  MAC, never rebuilding the NIC list; a port not joined to an UP/DOWN reading
  is `ProviderNic.link_state_read=False` and ingest keeps its stored state —
  per port, never per server, or one stub adapter flaps a bond; ADR-0022
  2026-11-26). Traps: the name
  comes from the **profile** (`server-hardware.name` is a bay location);
  `cpu_cores = processorCount * processorCoreCount`; `count=-1` means 64
  with a 256 ceiling; `InsufficientFirmware`/`CollectedStale` are `None`,
  not zero.
- **`KUBEVIRT`** (ADR-0058, `docs/kubevirt-collectors.md`): HTTP Basic, no sessions, so not
  `RedfishClient`. The facade blocks an IP after 10 failed logins in 5 minutes: a 401 is never
  retried, and `health_check` reads only the open service root. **A `reachable=False` stub only for a VM
  whose System was read and then failed to map** (ADR-0062: `COLLECTION_ERROR`, keyed by `serial_of`; a vanished
  VM, a timeout and a rejected login never make one; the BMC is the shared facade). A stopped VM's links are `UNKNOWN`, never `DOWN`. Serial is
  the VM's firmware serial, else the System `Id`; KubeVirt writes a random `firmware.serial`
  into every VM, so recreating one from a manifest without its firmware block mints a new document.
  **`INVENTORY_KUBEVIRT_CLUSTER_NAME` is required** (it is the manager id, ADR-0060); `get_one` on
  another facade's VM raises `NotThisManagersServerError` (`skipped_foreign`), never a 404.
- **The ACI job's eight tuning knobs are read through `app.infrastructure.aci.tuning.AciTuning`**, never a module constant or `settings` inside the job: a new one needs its getter there, `serverScan.aciTuning` in `_helpers.tpl`, `values.yaml`, `.env.example` and the ADR-0073 table. The ConfigMap is mounted as a directory (a subPath is never updated).
- **The ACI job (`tools.collect_aci`) is not a provider** (ADR-0073): never route it through `IngestService`; it writes
  `Server.aci` (`set_aci`, revision CAS, skip unchanged), which ingest carries forward, then only what derives from it (search tokens, health). A MAC whose last group is
  one digit is tried with `0` appended first, then as reported (never left-padded to `08`); one that lost its last byte needs `INVENTORY_ACI_MAC_FIXUPS`. BCS token
  expiry is a body containing `Error decoding token` (or a 401), not a fixed status; `/leaf_port_by_mac` is limited
  per account (10/min, 50/h), so never call it outside the paced client, and never cache a miss or a skip.
  Each server is written as resolved: the 4-at-once cached phase must never call `leaf_port` (no lock guards
  it; a port error defers the server to a one-at-a-time phase). Credentials are re-read from mounted files mid-run; a
  BCS login goes through the account's lock and cooldown (a rejection disables), never a bare retry. A 429 from every
  account is waited out and the same MAC retried (`LeafPort.rate_limited`), never skipped while budget remains. One server never aborts the run (reader, build, write are each contained), a CAS conflict rebuilds over the fresh
  `aci`, an iDRAC body with no `Members` is a failed read, and a BCS body is never stored (fixed sentences only).
  A link-down NIC is looked up like any other (its data stays, `link_down`); "Fetch now" and `/servers/available` re-read `aci` through `AciLiveRefresh` only when `INVENTORY_ACI_LIVE_RECHECK_ENABLED`, and never call a limited lookup (`AciMappingService.refresh_server`). A linked NIC's cached MAC is verified after `macCacheDays` (spread by `mac_is_due`) or when its port errors; a skipped
  verification keeps the cached answer, a miss deletes it. Port details are never cached. Send `interface_info` the port whole (`1/5`); each lookup uses a new connection with
  no cookies and a 36 s per-account gap (the limit is per BCS pod); a 5xx or timeout is retried once. A 404 on `DellSwitchConnections` means the newer path,
  usually empty: then the NICs' own MACs and `/mac_location` (uncached; `mac_not_learned` is normal, never an error).

## The research bar for any vendor work

Research that vendor's *current* API docs and the installed SDK's source
directly; never trust this file's or an older note's specifics without
reconfirming. UCS Manager's build cross-checked every attribute against
the installed `ucsmsdk`; OneView's read HPE's API Reference and the
`hpeOneView` SDK source. Testability without hardware decided the build
order — two of four vendors had no test target at all. Any new vendor gets
`get_one` alongside `_list_servers`, a factory entry, a CronJob, and a
`fake` shape (convention 10).
- **A UCS MO's `_class_id` is the Python class name (`MgmtIf`), never the XML tag (`mgmtIf`)** (2026-10-12):
  bucketing `query_dn(hierarchy=True)` by it left every Cisco `get_one` without hardware or NICs, and ingest
  then overwrote the stored document with that empty result. Use `_wire_class_id`. A `get_one` must equal a
  scan's result for the same server: `TestGetOne` asserts it. Management IPs hang off the *profile* DN, so they
  are not in the blade's subtree.
- **A mapper sends `None` only for "could not read", and an empty value for "read, none"** (2026-10-12): `()` for a
  list, `0` for a total, `""` for a template name/id (ingest stores it as `None` and does not flag it unread). `None`
  next to an emptied list left a stale total or template forever, and an empty value on a failed read wipes stored
  data: both bit (SPT removal on Cisco; Redfish drive GET failures; Intersight board join). New mapper field: decide
  both cases and add them to `test_ingest_partial_reads.py`'s parametrized removed/unread pair.
- **`OPENMANAGE` is the one collector that writes to a BMC** (ADR-0050, 2026-10-28): `IngestService.ingest()` hands each
  persisted server to `BmcResetService`, which may `POST Manager.Reset` to a Dell iDRAC whose server's disks or NICs are all
  UNKNOWN. Report-only by default, job-queue check first, cooldown read from the audit trail. A new write to a BMC from a
  collector needs the same four things: report-only, a cap, a cooldown and an audit event.
- **A UCS disk that is `missing` is CRITICAL, a present degraded one MAJOR** (ADR-0068, 2026-11-25): `raid.drive_missing` fires on
  `raid.missing_drive_count` (UCS collectors only, `raid` category so the 10 TB storage tiers never count a lost leg), beside
  `raid.volume_degraded`; the reasons list is worst first, so it leads. A present disk that is itself failed is still MAJOR
  (`storage.os_disk_bad_major`), an open question.
- **A vendor `$filter ... eq` on a name is a candidate list, never an answer** (ADR-0069, 2026-11-25): OME matches it by prefix and
  returns rows unsorted (`TargetName eq '10.0.0.1'` also returns `.10`-`.18`), so every lookup must re-check equality on the field it
  searched and refuse an ambiguous match; never `rows[0]`. A new `get_one` lookup needs a test fake that prefix-matches with the wrong
  row first (`tests/unit/infrastructure/providers/test_openmanage_exact_match.py`).
