# Fake data

Moved out of `README.md` (2026-10-03). `tools/seed_inventory.py` is the only way to get a fleet without vendor hardware; the figures below are for `--count 1000 --seed 42` and must be re-measured if the generator changes.

`tools/seed_inventory.py` is the only way to get a fleet without vendor
hardware. It runs the *real* ingestion pipeline — the same
`ProviderServer` -> classify -> health-evaluate -> audit -> upsert path a
collector drives — so seeded data exercises what production does rather
than a shortcut that writes documents directly.

```bash
uv run python -m tools.seed_inventory --count 1000 --seed 42
```

`--count` defaults to 1000 and `--seed` to 42; the same pair always
produces the same fleet, field for field.

`--epoch N` (default 0) re-seeds the same fleet with a few percent of
servers' health changed (failed drive, PSU down, links down, degraded DIMM,
failed GPU, or recovered), so a second run produces `HEALTH_CHANGED`
events in the audit trail. `--epoch auto` picks `floor(unix_time / 21600) % 8`.

```bash
uv run python -m tools.seed_inventory --count 1000 --seed 42 --epoch 1
```

What you get mirrors the collectors that exist. Cisco blades arrive
as `source_provider=UCS_CENTRAL` with Central-rooted DNs, service-profile
org paths and fabric attachments; Cisco rack units arrive as
`INTERSIGHT` with `intersight/<moid>` ids and no org path; HPE ProLiants
arrive as `ONEVIEW` with `/rest/server-hardware/<uuid>` ids; Dell servers
arrive as `OPENMANAGE`, about 1 in 40 with a Failed profile deployment (`LastRunStatus` 2070,
so CRITICAL; ADR-0066); genuinely standalone whiteboxes arrive as
`REDFISH_STANDALONE` with `redfish://` addresses; and the last 4% of the fleet
(40 of 1000) are OpenShift Virtualization VMs arriving as `KUBEVIRT` with
`kubevirt://` ids (ADR-0058). Each VM is drawn from its own RNG, so a physical
server is identical whatever `--count` is; VMs carry no PSU, GPU, template or
RAID verdict, and about 10% are stopped (every link `UNKNOWN`). A running VM
names a physical server of its own site as its node, in cluster `upi-<site>`,
so its Overview's Host row resolves (through the membership when that server
is installed there, else by name); about 5% name a node that does not exist
(ADR-0059). At `--count 1000 --seed 42`: 33 VMs on a host, 2 on a missing
node, 5 stopped. All six
collectors are seeded and filterable from the UI's Source filter. Each collector's
*absences* are reproduced too, because a fixture richer than the real
thing hides the gaps worth seeing. Names span the estate's real shapes,
including a deliberate minority carrying no site token, so "Unassigned"
is reachable.

**What to look at once it's seeded** (`--count 1000 --seed 42`):

* **The sites overview's six fleet cards** read 1000 across all sites,
  555 UPI, 332 hosted-cluster and 113 MCE on the first row (measured
  2026-11-08; re-measure rather than trust these if the generator changes),
  then roughly 170 available and 830 installed on the second. Those two, and
  the contested count below, differ on every seeding: the fake OpenShift
  membership is drawn from each server's id, which ingest mints at random. Nothing
  lands in `UNCLASSIFIED`, which is not a seeding gap: UPI's default rule
  became an unconditional `.*` on 2026-09-10, so the system rules cannot
  produce that state at all. Every card is meant to be non-empty and
  visibly different — an available server is a real state, not a seeding
  accident.
* **Contested servers (ADR-0041)**: about 1% of installed servers carry `contested_with`,
  so the inventory's Duplicate Server filter and the gauge have data.
* **The four site cards plus Unassigned**: 226 nyc, 225 tlv, 230 bat-yam,
  228 five, and 91 with no site token in the name. That last one is why
  the Unassigned card is worth having — and why it is hidden when it
  would read zero, since on a real estate it usually does.
* **Both network link policies fire, and only Intersight is exempt.**
  19 servers report every readable link down and 32 report only one up,
  both CRITICAL — `docs/adr/0027-unknown-is-not-a-reading.md`; the one-up
  policy never applies to a VM (ADR-0058). Before that
  ADR every UCS/Intersight server was all-`UNKNOWN` and read CRITICAL
  regardless, which is what made the real cases invisible; since
  2026-09-14 a UCS Central vNIC's state comes from `operability`, a real
  signal, so 3 of the 19 all-down and 6 of the 32 one-up are genuinely
  UCS Central servers now (docs/cisco-collectors.md). Only the 152
  Intersight servers still report `UNKNOWN` for every vNIC — no equivalent
  field is known for it yet — which makes 8 of them `UNKNOWN` overall where
  nothing worse fired (2026-10-21 rule). About 1 in 25 OneView servers (4 at
  seed 42) also seed with every link `UNKNOWN`, as if their `/networkAdapters`
  read failed; their network row is `UNKNOWN` but OneView is exempt from the
  overall rule (ADR-0027, 2026-11-26).
* **32 servers have an unreachable BMC, and all of them read `CRITICAL`.**
  About 4% of the OpenManage (10), standalone Redfish (12) and OneView (10)
  servers carry an `unreachable_reason`, which the `bmc` category's
  `bmc.unreachable` policy turns into CRITICAL (ADR-0037). The fake gives its
  unreachable stubs (not the OneView ones) an `unreachable_detail` text but never
  seeds `COLLECTION_ERROR` (ADR-0062). The 13 servers
  `UNKNOWN` overall are those 8 Intersight servers and the 5 stopped VMs;
  before 2026-10-01 the ten unreachable OpenManage ones were too, since no
  hardware field was read and a category
  nothing was read for judges nothing
  (`docs/adr/0027-unknown-is-not-a-reading.md`); before 2026-09-21 they
  read HEALTHY.
* **Availability is not derived from the name.** A seeded server named
  `ocp4-prod-tlv-compute-01` can come back `AVAILABLE`, because a freed
  server keeps the name it was installed under. That disagreement between
  what a name claims and what a cluster reports is the whole point of
  keeping the two apart (ADR-0024) — if only `random-server-*` entries
  were ever free, the Available card would be lying about the shape of a
  real fleet.
* **"Fetch now" reads this same fleet** when the API runs with
  `INVENTORY_FAKE_MANAGERS=seed:count[:epoch]` (development only, ADR-0064); the three
  values must match `tools.seed_inventory`'s, or every refresh answers `SERVER_NOT_AT_MANAGER`.
* **GPU VRAM comes from the catalog, not from the fixture.** Only
  Redfish-sourced collectors can read a GPU's memory; Cisco and HPE have
  no field for it (see
  `docs/adr/0021-built-in-gpu-catalog-with-model-matching.md`), and the
  fake provider models the catalog path: every generated GPU carries
  `memory_bytes=None` and whatever the UI shows was filled in at ingest
  by `GpuCatalog`. Cisco-collected servers report a PID
  (`UCSC-GPU-L40S`), Dell/HPE ones the vendor's model string
  (`NVIDIA A100-PCIE-40GB`, `AMD Instinct MI300X`), and both match. A
  minority deliberately carry a card the built-in table does not
  answer for — a PID it has never been taught (`UCSC-GPU-A100-40`), a
  genuinely ambiguous `NVIDIA A100` (the A100 shipped in 40GB *and*
  80GB), an absent `NVIDIA RTX A6000` — and those show the raw
  identifier with no VRAM. That is the state `INVENTORY_GPU_MODELS`
  exists to close, and it has to be visible here rather than discovered
  in production.
* **HPE spans three ProLiant generations.** Gen11 and Gen10 inventory
  fully; Gen9 carries an iLO 4, against which every OneView subresource
  call fails, so those servers come back as identity-only records — the
  provider reports `None` for drives, GPUs and NICs, never zero or an
  empty list. (The stored document still shows `0`/`[]` on a *first*
  ingest: `Hardware` has no "unknown" state, and the `None` contract's
  job is to stop a later run overwriting good data — see
  `docs/adr/0016-redfish-standalone-collector.md`.)

* **Twenty confs on the Confs tab (ADR-0061).** `providers/fake/confs.py`
  is a fixed list built from the fleet's own models and CPUs: catalog ids
  (`CONF200`), revisions (`CONF200.2`) and two unmapped scan ids
  (`CONF-21`, `CONF-34`, no part number), GPU confs with one
  `{count, model}` entry and `gpu_vram_gb` (H200 SXM 141, H100 80, L40S 48, L4 24; GPU-less
  confs store `gpu_count` and `gpu_vram_gb` as 0, like the writer), an
  unread RAM type (`CONF-21`), a failed memory scan (`CONF-34`, RAM all
  zeros), `"unknown"`-type drives, and adapters as `{count, ports, speed}`
  (speed in Gb/s, as the writer's sample is read). The list is
  the same for every `--seed` and `--count`, and carries no server count.
  Most store `rack_units` by model (R650 1, R750 2, C240 2, DL380 2, ...); a blade and `CONF-34` store none, so the UI's gap shows.
  The seeder replaces each by `conf_id`, so a re-seed never duplicates one.
  A conf is not linked to any seeded server.

**Re-seeding needs an empty database.** Servers correlate on
`(vendor, serial)`, so seeding a different `--count`/`--seed` (or a fleet
generated before a change to the generator) over an existing one reports
errors rather than replacing it. Wipe first:

```bash
scripts/dev-up.sh down && scripts/dev-up.sh up
uv run python -m tools.seed_inventory --count 1000 --seed 42
```

## Warranty (ADR-0070)

With `INVENTORY_WARRANTY_MONGO_URI` set to the same value as `INVENTORY_MONGO_URI` (e.g. `mongodb://localhost:27017`;
`.env.example` leaves it empty, so warranty is off), `tools.seed_inventory`
writes a warranty document per physical server into `MongoDB-Nitur.warranty-excel-new`, dated relative to
the seed day, then runs the sync: about 15% expired, 12% expiring within 90 days, 4% with an empty date,
4% with no document and 3% with an older duplicate (the later date wins). Seeded documents carry
`_server_scan_seed: true`; a re-seed deletes only those. Unset, no warranty is seeded and the filter is empty.

## ACI leaf ports (ADR-0073)

The ACI job never runs in dev (no iDRAC, no BCS), so `tools.seed_inventory` stands in for it in the same
post-ingest pass as the OpenShift membership (`app.infrastructure.providers.fake.aci.aci_for`, deterministic per
server id). Only Dell servers with a site get an `aci` (a Dell with no site stays null, as the job skips it): of those, about 5%
never scanned (null) and 2% scanned with no NIC up
(`nics: []`); the rest list every `NIC.*` interface whose link is not DOWN, spread over a vPC leaf pair
(`Leaf-<node>-F1-P<pod>-R<rack>-U<unit>`, pod 2 for ~20%) on fabric `Fabric-<SITE>`. Per NIC:
~92% `ok`, 4% `link_down`, 2% `unresolved`, 2% `interface_error`; ~10% breakout ports (`1/5/4`), ~5% an
`..._Access` AEP (mode `access`), and the fabric's verbatim sentences (`no static ports for this interface`,
`no lldp is detected on the other side`). `observed_at` is the server's `updated_at`. No `ACI_CHANGED` event is seeded. Each scanned server also lists an iDRAC port (`iDRAC.Embedded.1` or `.1-1`, 4% down), so some seeded Dell servers read CRITICAL (`network.idrac_link_down`, `network.aci_fewer_than_two_nics_up`). About 6% of scanned servers are
read by their NICs' own MACs, where an `ok` NIC may instead be `vpc_dual_homed` or `mac_not_learned`. The seed
pass then re-judges health and search tokens, so a hosted-cluster server with an access port is CRITICAL.

## RAID (ADR-0048)

Each collector draws its servers' RAID verdict from its own RNG (`raid/<seed>/<index>`), so the rest of the
seeded fleet is unchanged. OpenManage: ~80% PRESENT (BOSS or PERC mirror), the rest ABSENT (an unconfigured
BOSS/BOSS-S2, NVMe-only, HBA-only, PERC with only RAID 5). Standalone Redfish: 50% PRESENT (HPE Smart Array),
10% ABSENT, 40% UNKNOWN (AMI/DGX-style software RAID, a BMC with no storage schema). UCS Central: ~85% PRESENT
(80 points a healthy `mirror` virtual drive, 5 points a degraded one with a `missing` drive, so CRITICAL via `raid.drive_missing`, ADR-0068), 8% ABSENT (a RAID controller with none), 7% UNKNOWN (no RAID controller). Other
collectors carry no verdict. The Grafana "Servers without RAID" stat reads the ABSENT ones.

## Zones and conf types (ADR-0074)

`tools.seed_inventory` gives about two thirds of the fleet a zone (`az1`/`az2`/`az3`, `fake.placement.zone_for`, deterministic by server
id) in its second pass, as an admin would; the other third stays empty so the Unassigned bucket has data. Every third `upi`-shaped
server name carries a conf token (`c2`, `c206`, `c2.1`, `c203`, picked by index, no random draw, so no other seeded figure moves) that
`parse_conf_type` reads at ingest, and about 3 % get an override `c300` (`conf_type_override_for`) that differs from the name.

`tools.seed_inventory` also maps every pair of leaves the seeded servers sit on to a zone in `switch_pair_zones` (`fake.placement.zone_for_pair`, ADR-0075), so `GET /switch-pairs/zone?switch=<leaf>&switch=<leaf>` answers for any seeded server's two leaves.
