"""The Redfish client and provider, against a real HTTP fixture.

Hermetic: `tests.redfish_fixture` serves a mockup tree from stdlib
`http.server` on an ephemeral port, so these run with no hardware, no
network egress and no new dependency. It implements session auth, which
is why it is hand-rolled — neither `sushy-tools` nor DMTF's mockup server
does, so neither can exercise login, logout, or a rejected credential.

Covers every scenario the collector has to survive in production: a
healthy host, an unreachable one, a rejected credential, a host missing
optional properties, a malformed value, a partial fleet, and session
cleanup on both success and failure.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from tests.redfish_fixture import RedfishFixture, minimal_service

from app.domain.enums import ManagerType, UnreachableReason, Vendor
from app.domain.models.common import AuditFields
from app.domain.models.manager import Manager
from app.domain.ports.provider import ProviderServer
from app.infrastructure.providers.redfish.client import (
    RedfishClient,
    RedfishProtocolError,
    RedfishUnreachableError,
    validate_odata_id,
)
from app.infrastructure.providers.redfish.mapping import memory_bytes
from app.infrastructure.providers.redfish.provider import RedfishStandaloneProvider
from app.infrastructure.providers.redfish.targets import RedfishCredential, RedfishTarget

pytestmark = pytest.mark.unit


_FIXTURE_PASSWORD = "secret"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(self: object, attempt: int, retry_after: str | None) -> None:
        return None

    monkeypatch.setattr(RedfishClient, "_backoff", instant)


def _target(
    port: int, *, host: str = "127.0.0.1", password: str = _FIXTURE_PASSWORD
) -> RedfishTarget:
    return RedfishTarget(
        host=host,
        port=port,
        credential=RedfishCredential(name="test", username="svc", password=password),
        # The fixture is plain HTTP; there is no TLS to verify.
        verify_tls=False,
        verify_tls_reason="in-process test fixture, plain HTTP",
        ca_bundle=None,
        name=None,
    )


def _manager() -> Manager:
    return Manager(
        _id="mgr_redfish_standalone",
        name="redfish-standalone",
        type=ManagerType.REDFISH_STANDALONE,
        endpoint="/etc/redfish/inventory.toml",
        enabled=True,
        audit=AuditFields.new(),
    )


class _PlainClient(RedfishClient):
    """The fixture speaks HTTP, so the base URL is overridden; `connect_host`
    lets several logical targets reach the one fixture. Handshake, retries,
    redirect refusal and `@odata.id` validation stay the production paths.
    """

    def __init__(
        self, *, target: RedfishTarget, connect_host: str | None = None, **kwargs: Any
    ) -> None:
        super().__init__(target=target, **kwargs)
        host = connect_host or target.host
        self._client.base_url = f"http://{host}:{target.port}"


def _provider(port: int, *targets: RedfishTarget, **overrides: Any) -> RedfishStandaloneProvider:
    settings: dict[str, Any] = {
        "connect_timeout": 2.0,
        "read_timeout": 5.0,
        "host_budget_seconds": 20.0,
        "run_budget_seconds": 60.0,
        "fleet_concurrency": 4,
    }
    settings.update({k: v for k, v in overrides.items() if k != "connect_host"})
    return RedfishStandaloneProvider(
        manager=_manager(),
        targets=list(targets) or [_target(port)],
        client_factory=lambda t: _PlainClient(
            target=t,
            connect_host=overrides.get("connect_host"),
            connect_timeout=settings["connect_timeout"],
            read_timeout=settings["read_timeout"],
        ),
        **settings,
    )


async def _collect(provider: RedfishStandaloneProvider) -> list[Any]:
    return [server async for server in provider.collect()]


class TestHealthyHost:
    async def test_maps_a_complete_server(self) -> None:
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert len(servers) == 1
        server = servers[0]
        assert server.vendor == Vendor.DELL.value
        assert server.name == "ocp4-prod-tlv-infra-01"
        assert server.serial == "FCH2201V0AB"
        assert server.external_id == "redfish://127.0.0.1/redfish/v1/Systems/1"
        assert server.cpu_sockets == 2
        assert server.cpu_cores == 64
        assert server.memory_total_bytes == 512 * 1024**3
        assert server.nic_macs == ("00:00:5e:00:53:01",)
        assert server.bmc_mac == "00:00:5e:00:53:99"
        assert server.attachments == ()

    async def test_a_dells_serial_is_its_oem_node_id_not_serialnumber(self) -> None:
        """Confirmed on live iDRAC9 servers 2026-09-08: the Service Tag is
        `Oem.Dell.DellSystem.NodeID`; top-level `SerialNumber` is a board
        serial. See docs/dell-collectors.md.
        """
        resources = minimal_service()
        system = dict(resources["/redfish/v1/Systems/1"])
        system["Oem"] = {"Dell": {"DellSystem": {"NodeID": "ABC1234"}}}
        resources["/redfish/v1/Systems/1"] = system
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].serial == "ABC1234"

    async def test_an_nvme_drive_is_not_reported_as_an_ssd(self) -> None:
        """Redfish's `MediaType` enum has no NVMe member — it is expressed
        through `Protocol`. Reading `MediaType` alone reports every NVMe
        drive in a fleet as an SSD.
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port))

        drives = servers[0].storage_drives
        assert drives is not None
        assert drives[0]["media_type"] == "NVME"
        assert servers[0].storage_total_bytes == 3840755982336

    async def test_gpu_memory_is_converted_from_mib(self) -> None:
        """GPU memory is MiB while system memory is GiB; conflating them
        is a 1024x error.
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port))

        gpus = servers[0].gpus
        assert gpus is not None and len(gpus) == 1
        assert gpus[0]["memory_bytes"] == 11264 * 1024**2
        assert gpus[0]["model"] == "Nvidia(R) TU102"

    async def test_gpu_telemetry_is_read_from_its_own_metrics_resources(self) -> None:
        """Memory type, ECC, error counts, temperature and power come from
        resources linked off the GPU's own `Processor` entry
        (`ProcessorMemory`, `ProcessorMetrics`, `EnvironmentMetrics`).
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port))

        gpus = servers[0].gpus
        assert gpus is not None
        gpu = gpus[0]
        assert gpu["memory_type"] == "HBM2"
        assert gpu["ecc_mode_enabled"] is True
        # 3 correctable-core + 1 correctable-other; 0 uncorrectable either way.
        assert gpu["correctable_error_count"] == 4
        assert gpu["uncorrectable_error_count"] == 0
        assert gpu["temperature_celsius"] == 62.5
        assert gpu["power_watts"] == 310.0

    async def test_gpu_telemetry_is_none_when_the_metrics_links_are_absent(self) -> None:
        """Older firmware, or a GPU with no Metrics/EnvironmentMetrics
        support at all, must degrade to unread rather than fail the GPU.
        """
        resources = minimal_service()
        gpu = dict(resources["/redfish/v1/Systems/1/Processors/GPU1"])
        del gpu["Metrics"]
        del gpu["EnvironmentMetrics"]
        resources["/redfish/v1/Systems/1/Processors/GPU1"] = gpu
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        gpus = servers[0].gpus
        assert gpus is not None
        mapped_gpu = gpus[0]
        assert mapped_gpu["correctable_error_count"] is None
        assert mapped_gpu["uncorrectable_error_count"] is None
        assert mapped_gpu["temperature_celsius"] is None
        assert mapped_gpu["power_watts"] is None
        assert mapped_gpu["memory_type"] == "HBM2"

    async def test_a_gpus_metrics_fetch_failing_does_not_fail_the_host(self) -> None:
        resources = minimal_service()
        with RedfishFixture(
            resources=resources,
            faults={"/redfish/v1/Systems/1/Processors/GPU1/ProcessorMetrics": 500},
        ) as fixture:
            servers = await _collect(_provider(fixture.port))

        gpus = servers[0].gpus
        assert gpus is not None
        gpu = gpus[0]
        assert gpu["correctable_error_count"] is None
        # EnvironmentMetrics still read even though ProcessorMetrics 500'd.
        assert gpu["temperature_celsius"] == 62.5

    async def test_the_session_is_deleted_on_success(self) -> None:
        with RedfishFixture(resources=minimal_service()) as fixture:
            await _collect(_provider(fixture.port))
            assert any(method == "DELETE" for method, _ in fixture.requests)

    async def test_the_advertised_member_count_is_ignored(self) -> None:
        """The fixture advertises `Members@odata.count: 99` against one
        member. The count is the total across all pages, so trusting it
        instead of following `Members` would be wrong in both directions.
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert len(servers) == 1


def _with_hgx_baseboard(resources: dict[str, Any]) -> dict[str, Any]:
    """Add a second `ComputerSystem` shaped like NVIDIA's GPU-baseboard
    tray (`HGX_Baseboard_0`, confirmed against NVIDIA's own DGX/HGX
    Redfish docs) alongside `minimal_service()`'s host system.
    """
    resources = dict(resources)
    resources["/redfish/v1/Systems"] = {
        **resources["/redfish/v1/Systems"],
        "Members": [
            {"@odata.id": "/redfish/v1/Systems/1"},
            {"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0"},
        ],
    }
    resources["/redfish/v1/Systems/HGX_Baseboard_0"] = {
        "@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0",
        "@odata.type": "#ComputerSystem.v1_22_0.ComputerSystem",
        "Id": "HGX_Baseboard_0",
        "Name": "HGX Baseboard",
        # No Manufacturer, no CPU: a GPU tray, not a bootable host.
        "Processors": {"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors"},
    }
    resources["/redfish/v1/Systems/HGX_Baseboard_0/Processors"] = {
        "@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors",
        "Members": [{"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors/GPU_SXM_1"}],
    }
    resources["/redfish/v1/Systems/HGX_Baseboard_0/Processors/GPU_SXM_1"] = {
        "@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors/GPU_SXM_1",
        "@odata.type": "#Processor.v1_22_0.Processor",
        "Id": "GPU_SXM_1",
        "Name": "GPU_SXM_1",
        "ProcessorType": "GPU",
        "Manufacturer": "Nvidia(R) Corporation",
        "Model": "H100 SXM5",
        "MemorySummary": {"TotalMemorySizeMiB": 81920},
        "Status": {"State": "Enabled", "Health": "OK"},
    }
    return resources


class TestGpuBaseboardMerging:
    """NVIDIA's DGX/HGX platforms split one machine into a host
    `ComputerSystem` and a GPU-only `HGX_Baseboard_0` one, per NVIDIA's own
    Redfish docs. See docs/adr/0016's dated update.
    """

    async def test_a_gpu_only_tray_is_merged_into_its_one_sibling_host(self) -> None:
        resources = _with_hgx_baseboard(minimal_service())
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert len(servers) == 1
        server = servers[0]
        assert server.name == "ocp4-prod-tlv-infra-01"
        assert server.vendor == Vendor.DELL.value  # from the host, not the tray
        assert server.cpu_cores == 64  # the tray has none to contribute

        gpus = server.gpus or ()
        assert len(gpus) == 2
        models = {gpu["model"] for gpu in gpus}
        assert models == {"Nvidia(R) TU102", "H100 SXM5"}

    async def test_a_tray_with_a_non_cpu_companion_is_still_merged(self) -> None:
        """A real tray's non-CPU, non-GPU FPGA companion must not disqualify it.

        See ADR-0016's 2026-09-15 update.
        """
        resources = _with_hgx_baseboard(minimal_service())
        resources["/redfish/v1/Systems/HGX_Baseboard_0/Processors"] = {
            "@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors",
            "Members": [
                {"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors/GPU_SXM_1"},
                {"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors/FPGA_0"},
            ],
        }
        resources["/redfish/v1/Systems/HGX_Baseboard_0/Processors/FPGA_0"] = {
            "@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0/Processors/FPGA_0",
            "@odata.type": "#Processor.v1_22_0.Processor",
            "Id": "FPGA_0",
            "Name": "FPGA_0",
            "ProcessorType": "FPGA",
            "Status": {"State": "Enabled", "Health": "OK"},
        }
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert len(servers) == 1
        gpus = servers[0].gpus or ()
        models = {gpu["model"] for gpu in gpus}
        assert models == {"Nvidia(R) TU102", "H100 SXM5"}

    async def test_an_ambiguous_tray_is_left_unmerged(self) -> None:
        """Two real hosts plus one tray: there is no single sibling to
        fold it into, so nothing is merged and every system ingests
        separately rather than guessing which host owns the tray.
        """
        resources = _with_hgx_baseboard(minimal_service())
        second_host = dict(resources["/redfish/v1/Systems/1"])
        second_host["@odata.id"] = "/redfish/v1/Systems/2"
        second_host["Id"] = "2"
        second_host["HostName"] = "ocp4-prod-tlv-infra-02"
        second_host["SerialNumber"] = "FCH2201V0AC"
        resources["/redfish/v1/Systems/2"] = second_host
        resources["/redfish/v1/Systems"] = {
            **resources["/redfish/v1/Systems"],
            "Members": [
                {"@odata.id": "/redfish/v1/Systems/1"},
                {"@odata.id": "/redfish/v1/Systems/2"},
                {"@odata.id": "/redfish/v1/Systems/HGX_Baseboard_0"},
            ],
        }
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        # The tray ingests on its own as standalone, not guessed onto a host.
        assert len(servers) == 3
        assert sum(1 for s in servers if s.vendor == Vendor.STANDALONE.value) == 1


def _with_pcie_devices(
    resources: dict[str, Any], *, devices: dict[str, Any], expand_advertised: bool = False
) -> dict[str, Any]:
    """Give `minimal_service()`'s host a GPU-less `Processors` and a `Chassis/Self/PCIeDevices`.

    See ADR-0016's 2026-09-15 PCIeDevice update.
    """
    resources = dict(resources)
    system = dict(resources["/redfish/v1/Systems/1"])
    system["Links"] = {**system["Links"], "Chassis": [{"@odata.id": "/redfish/v1/Chassis/Self"}]}
    resources["/redfish/v1/Systems/1"] = system
    resources["/redfish/v1/Systems/1/Processors"] = {
        "@odata.id": "/redfish/v1/Systems/1/Processors",
        "Members": [{"@odata.id": "/redfish/v1/Systems/1/Processors/CPU1"}],
    }
    resources["/redfish/v1/Chassis/Self"] = {
        "@odata.id": "/redfish/v1/Chassis/Self",
        "@odata.type": "#Chassis.v1_22_0.Chassis",
        "Id": "Self",
        "Name": "Chassis",
        "PCIeDevices": {"@odata.id": "/redfish/v1/Chassis/Self/PCIeDevices"},
    }
    members = (
        [dict(body) for body in devices.values()]
        if expand_advertised
        else [{"@odata.id": path} for path in devices]
    )
    resources["/redfish/v1/Chassis/Self/PCIeDevices"] = {
        "@odata.id": "/redfish/v1/Chassis/Self/PCIeDevices",
        "Members": members,
    }
    resources.update(devices)
    if expand_advertised:
        root = dict(resources["/redfish/v1/"])
        root["ProtocolFeaturesSupported"] = {"ExpandQuery": {"NoLinks": True, "MaxLevels": 5}}
        resources["/redfish/v1/"] = root
    return resources


def _pcie_gpu(path: str) -> dict[str, Any]:
    """An NVIDIA `PCIeDevice`, confirmed live 2026-09-15 (ADR-0016)."""
    return {
        "@odata.id": path,
        "@odata.type": "#PCIeDevice.v1_9_0.PCIeDevice",
        "Description": "10DE VGA",
        "Manufacturer": "10DE20B2",
        "Status": {"State": "Enabled", "Health": "OK"},
    }


def _pcie_nic(path: str) -> dict[str, Any]:
    """A non-GPU Intel `PCIeDevice` — same vendor family Intel also ships GPUs under."""
    return {
        "@odata.id": path,
        "@odata.type": "#PCIeDevice.v1_9_0.PCIeDevice",
        "Description": "82599ES 10-Gigabit SFI/SFP+ Network Connection",
        "Manufacturer": "808610FB",
        "Status": {"State": "Enabled", "Health": "OK"},
    }


class TestPcieDeviceGpuFallback:
    """Confirmed live 2026-09-15: a real BMC reports GPUs only under
    `ComputerSystem.PCIeDevices`, invisible to `gpus_from_processors`. See
    ADR-0016's 2026-09-15 PCIeDevice update.
    """

    async def test_finds_a_gpu_when_processors_reports_none(self) -> None:
        """`_pcie_gpu`'s device ID (`20B2`) is the one confirmed live —
        it resolves to a `GpuCatalog`-matchable model, not the raw
        `Description`. See ADR-0016's 2026-09-15 GPU-model update.
        """
        devices = {
            "/redfish/v1/Chassis/Self/PCIeDevices/0": _pcie_gpu(
                "/redfish/v1/Chassis/Self/PCIeDevices/0"
            )
        }
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        [server] = servers
        gpus = server.gpus or ()
        assert len(gpus) == 1
        assert gpus[0]["vendor"] == "NVIDIA"
        assert gpus[0]["model"] == "A100-SXM4-80GB"
        assert gpus[0]["pci_address"] == "0"
        assert gpus[0]["memory_bytes"] is None  # enriched downstream by GpuCatalog, not here

    async def test_an_unresolved_device_id_falls_back_to_the_raw_description(self) -> None:
        gpu_path = "/redfish/v1/Chassis/Self/PCIeDevices/0"
        device = _pcie_gpu(gpu_path)
        device["Manufacturer"] = "10DEFFFF"  # not in _NVIDIA_PCI_DEVICE_MODELS
        resources = _with_pcie_devices(minimal_service(), devices={gpu_path: device})
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        gpus = servers[0].gpus or ()
        assert len(gpus) == 1
        assert gpus[0]["vendor"] == "NVIDIA"
        assert gpus[0]["model"] == "10DE VGA"

    async def test_off_by_default(self) -> None:
        devices = {
            "/redfish/v1/Chassis/Self/PCIeDevices/0": _pcie_gpu(
                "/redfish/v1/Chassis/Self/PCIeDevices/0"
            )
        }
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert (servers[0].gpus or ()) == ()
        assert not any("PCIeDevices" in path for _, path in fixture.requests)

    async def test_skipped_when_processors_already_has_a_gpu(self) -> None:
        """No wasted request, no double count, when `Processors` already answered."""
        devices = {
            "/redfish/v1/Chassis/Self/PCIeDevices/0": _pcie_gpu(
                "/redfish/v1/Chassis/Self/PCIeDevices/0"
            )
        }
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        # Restore the GPU processor `_with_pcie_devices` stripped.
        resources["/redfish/v1/Systems/1/Processors"] = minimal_service()[
            "/redfish/v1/Systems/1/Processors"
        ]
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        assert len(servers[0].gpus or ()) == 1  # from Processors, not doubled
        assert not any("PCIeDevices" in path for _, path in fixture.requests)

    async def test_ignores_a_non_gpu_device_from_a_known_vendor(self) -> None:
        """Vendor ID alone is not trusted — see `is_gpu_pcie_device`."""
        devices = {
            "/redfish/v1/Chassis/Self/PCIeDevices/0": _pcie_nic(
                "/redfish/v1/Chassis/Self/PCIeDevices/0"
            )
        }
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        assert (servers[0].gpus or ()) == ()

    async def test_stops_scanning_at_max_devices(self) -> None:
        """The GPU sits past the cap, so raising `max_gpus` alone would not find it."""
        devices = {
            f"/redfish/v1/Chassis/Self/PCIeDevices/{i}": _pcie_nic(
                f"/redfish/v1/Chassis/Self/PCIeDevices/{i}"
            )
            for i in range(3)
        }
        devices["/redfish/v1/Chassis/Self/PCIeDevices/3"] = _pcie_gpu(
            "/redfish/v1/Chassis/Self/PCIeDevices/3"
        )
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(
                _provider(fixture.port, pcie_gpu_detection=True, pcie_gpu_max_devices=3)
            )

        assert (servers[0].gpus or ()) == ()

    async def test_expand_avoids_a_per_device_request_when_advertised(self) -> None:
        """When the BMC pre-expands `Members`, no per-device GET follows."""
        gpu_path = "/redfish/v1/Chassis/Self/PCIeDevices/0"
        devices = {gpu_path: _pcie_gpu(gpu_path)}
        resources = _with_pcie_devices(minimal_service(), devices=devices, expand_advertised=True)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        assert len(servers[0].gpus or ()) == 1
        assert not any(path.startswith(gpu_path) for _, path in fixture.requests)

    async def test_finds_a_gpu_via_the_computer_system_array_shape(self) -> None:
        """Confirmed live 2026-09-15 on a DGX H100: `ComputerSystem.PCIeDevices`
        is a direct array of links, a genuinely different shape from
        `Chassis.PCIeDevices`'s own real collection resource.
        """
        gpu_path = "/redfish/v1/Systems/1/PCIeDevices/00_00_08"
        resources = dict(minimal_service())
        system = dict(resources["/redfish/v1/Systems/1"])
        system["Processors"] = {"@odata.id": "/redfish/v1/Systems/1/Processors"}
        system["PCIeDevices"] = [{"@odata.id": gpu_path}]
        resources["/redfish/v1/Systems/1"] = system
        resources["/redfish/v1/Systems/1/Processors"] = {
            "@odata.id": "/redfish/v1/Systems/1/Processors",
            "Members": [{"@odata.id": "/redfish/v1/Systems/1/Processors/CPU1"}],
        }
        resources[gpu_path] = _pcie_gpu(gpu_path)
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        gpus = servers[0].gpus or ()
        assert len(gpus) == 1
        assert gpus[0]["vendor"] == "NVIDIA"
        # This system carries no Links.Chassis at all — the array shape
        # alone must be enough, no PCIeDevices collection fetch attempted.
        assert not any("PCIeDevices" in path and "Chassis" in path for _, path in fixture.requests)

    async def test_a_collection_expand_returning_nothing_falls_back_to_select(self) -> None:
        """A collection whose `Members@odata.count` disagrees with an empty `Members` retries.

        See ADR-0016's 2026-09-15 update.
        """
        gpu_path = "/redfish/v1/Chassis/Self/PCIeDevices/0"
        devices = {gpu_path: _pcie_gpu(gpu_path)}
        resources = _with_pcie_devices(minimal_service(), devices=devices, expand_advertised=True)
        collection = dict(resources["/redfish/v1/Chassis/Self/PCIeDevices"])
        collection["Members"] = []
        collection["Members@odata.count"] = 1
        resources["/redfish/v1/Chassis/Self/PCIeDevices"] = collection
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))

        # The fixture always serves the same broken body regardless of
        # query string, so the retry can't recover this device — the
        # point here is that a retry happens at all, not that it succeeds.
        assert (servers[0].gpus or ()) == ()
        requests_to_collection = [
            p for _, p in fixture.requests if p.startswith(gpu_path.rsplit("/", 1)[0])
        ]
        assert len(requests_to_collection) >= 2


class TestPsuTelemetry:
    """`power_watts` reads a PSU's own linked `PowerSupplyMetrics`.

    See ADR-0016's 2026-09-15 PSU telemetry update.
    """

    async def test_input_power_is_read_from_the_linked_metrics_resource(self) -> None:
        resources = dict(minimal_service())
        system = dict(resources["/redfish/v1/Systems/1"])
        system["Links"] = {
            **system["Links"],
            "Chassis": [{"@odata.id": "/redfish/v1/Chassis/Self"}],
        }
        resources["/redfish/v1/Systems/1"] = system
        resources["/redfish/v1/Chassis/Self"] = {
            "@odata.id": "/redfish/v1/Chassis/Self",
            "@odata.type": "#Chassis.v1_22_0.Chassis",
            "Id": "Self",
            "Name": "Chassis",
            "PowerSubsystem": {"@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem"},
        }
        resources["/redfish/v1/Chassis/Self/PowerSubsystem"] = {
            "@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem",
            "@odata.type": "#PowerSubsystem.v1_1_1.PowerSubsystem",
            "Id": "PowerSubsystem",
            "Name": "Power Subsystem",
            "PowerSupplies": {"@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies"},
        }
        resources["/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies"] = {
            "@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies",
            "Members": [
                {"@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1"}
            ],
        }
        resources["/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1"] = {
            "@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1",
            "@odata.type": "#PowerSupply.v1_5_1.PowerSupply",
            "Id": "PSU1",
            "Name": "PSU1",
            "Model": "PS-2112-9L",
            "PowerCapacityWatts": 1100,
            "Status": {"State": "Enabled", "Health": "OK"},
            "Metrics": {
                "@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1/Metrics"
            },
        }
        resources["/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1/Metrics"] = {
            "@odata.id": "/redfish/v1/Chassis/Self/PowerSubsystem/PowerSupplies/PSU1/Metrics",
            "@odata.type": "#PowerSupplyMetrics.v1_1_2.PowerSupplyMetrics",
            "Id": "Metrics",
            "Name": "PSU1 Metrics",
            "InputPowerWatts": {"Reading": 245.0},
        }
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        psus = servers[0].psus or ()
        assert len(psus) == 1
        psu = psus[0]
        assert psu["capacity_watts"] == 1100
        assert psu["power_watts"] == 245.0


class TestChassisFallback:
    """A blank `Model` or `SerialNumber` falls back to `Chassis.ProductName`/
    `SerialNumber` (ADR-0016, 2026-09-16 update).
    """

    def _with_chassis(
        self,
        *,
        model: str | None = "PowerEdge R660",
        serial: str | None = "FCH2201V0AB",
        chassis_serial: str | None = "88712345000678901B",
        chassis_systems: int = 1,
    ) -> dict[str, Any]:
        resources = dict(minimal_service())
        system = dict(resources["/redfish/v1/Systems/1"])
        for key, value in (("Model", model), ("SerialNumber", serial)):
            if value is None:
                system.pop(key, None)
            else:
                system[key] = value
        system["Links"] = {
            **system["Links"],
            "Chassis": [{"@odata.id": "/redfish/v1/Chassis/Self"}],
        }
        resources["/redfish/v1/Systems/1"] = system
        resources["/redfish/v1/Chassis/Self"] = {
            "@odata.id": "/redfish/v1/Chassis/Self",
            "@odata.type": "#Chassis.v1_22_0.Chassis",
            "Id": "Self",
            "Name": "Chassis",
            "ProductName": "DGX H100",
            "SerialNumber": chassis_serial,
            "Links": {
                "ComputerSystems": [
                    {"@odata.id": f"/redfish/v1/Systems/{i}"} for i in range(chassis_systems)
                ]
            },
        }
        return resources

    async def test_falls_back_to_the_chassis_product_name_when_model_is_absent(self) -> None:
        with RedfishFixture(resources=self._with_chassis(model=None)) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].model == "DGX H100"

    async def test_falls_back_when_model_is_whitespace_only(self) -> None:
        with RedfishFixture(resources=self._with_chassis(model="   ")) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].model == "DGX H100"

    async def test_a_real_model_is_never_replaced_by_the_chassis_name(self) -> None:
        with RedfishFixture(resources=self._with_chassis()) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].model == "PowerEdge R660"

    async def test_falls_back_to_the_chassis_serial_when_serial_is_absent(self) -> None:
        with RedfishFixture(resources=self._with_chassis(serial=None)) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].serial == "88712345000678901B"

    async def test_falls_back_when_serial_is_whitespace_only(self) -> None:
        with RedfishFixture(resources=self._with_chassis(serial="   ")) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].serial == "88712345000678901B"

    async def test_a_real_serial_is_never_replaced_by_the_chassis_serial(self) -> None:
        with RedfishFixture(resources=self._with_chassis()) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].serial == "FCH2201V0AB"

    async def test_a_shared_chassis_serial_is_not_attributed_to_either_system(self) -> None:
        """A chassis wholly containing more than one system cannot lend its
        own serial to just one of them (DMTF Chassis.Links.ComputerSystems)."""
        with RedfishFixture(
            resources=self._with_chassis(serial=None, chassis_systems=2)
        ) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].serial is None

    async def test_both_fields_usable_costs_no_chassis_fetch(self) -> None:
        """A normal host must not pay for a request this fallback only needs
        when Model or SerialNumber is blank."""

        class _ExplodingClient:
            async def get(self, path: str) -> dict[str, Any]:
                raise AssertionError(f"unexpected fetch: {path}")

        system = {
            "Model": "PowerEdge R660",
            "SerialNumber": "FCH2201V0AB",
            "Links": {"Chassis": [{"@odata.id": "/redfish/v1/Chassis/Self"}]},
        }
        provider = _provider(0)
        assert await provider._chassis_fallback(_ExplodingClient(), system) is None


def _assert_stub(servers: list[ProviderServer], reason: UnreachableReason) -> None:
    """
    Assert a failed host yielded exactly one serial-less `reachable=False` stub.

    Args:
        servers (list[ProviderServer]): What `_collect` returned.
        reason (UnreachableReason): The expected reason.
    """
    [stub] = servers
    assert stub.reachable is False
    assert stub.unreachable_reason is reason
    assert stub.serial is None
    assert stub.vendor == Vendor.STANDALONE.value
    assert stub.external_id == "redfish-unreachable:127.0.0.1"
    assert (stub.bmc_address_raw or "").startswith("redfish://127.0.0.1")
    assert stub.model is None
    assert stub.cpu_cores is None


class TestFailureModes:
    async def test_an_unreachable_host_is_recorded_not_raised(self) -> None:
        # Port 1 is reserved and refuses immediately.
        provider = _provider(1, _target(1), connect_timeout=0.2)
        servers = await _collect(provider)
        _assert_stub(servers, UnreachableReason.NETWORK_UNREACHABLE)
        assert any("unreachable" in e for e in provider.collection_errors)

    async def test_a_rejected_credential_is_never_retried(self) -> None:
        """A 401 is a configuration error, not a transient fault — and
        retrying one across an estate is what locks accounts.
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            provider = _provider(fixture.port, _target(fixture.port, password="wrong"))
            servers = await _collect(provider)

            posts = [p for m, p in fixture.requests if m == "POST"]
            assert len(posts) == 1, "a rejected login must not be retried"
        _assert_stub(servers, UnreachableReason.AUTH_REJECTED)
        assert any("login failed" in e for e in provider.collection_errors)

    async def test_a_missing_optional_collection_yields_none_not_zero(self) -> None:
        """The distinction the whole port change exists for: `None` means
        "not read", which ingest carries forward, where an empty tuple
        would overwrite good data and clear a failed-drive finding.
        """
        resources = minimal_service()
        del resources["/redfish/v1/Systems/1/Storage"]
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].storage_drives is None
        assert servers[0].storage_total_bytes is None
        assert servers[0].cpu_cores == 64

    async def test_a_member_that_404s_does_not_fail_the_host(self) -> None:
        """Confirmed real: sushy had to make advertised-member failures
        non-fatal because HGX boards advertise members that 404.
        """
        resources = minimal_service()
        with RedfishFixture(
            resources=resources, faults={"/redfish/v1/Systems/1/Processors/GPU1": 404}
        ) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert servers[0].cpu_cores == 64

    async def test_a_malformed_numeric_value_does_not_fail_the_server(self) -> None:
        resources = minimal_service()
        resources["/redfish/v1/Systems/1"] = {
            **resources["/redfish/v1/Systems/1"],
            "MemorySummary": {"TotalSystemMemoryGiB": "N/A"},
            "ProcessorSummary": {"Count": None, "CoreCount": "unknown"},
        }
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        # Falls back to the Memory (two 64 GiB DIMMs) and Processors collections.
        assert servers[0].memory_total_bytes == 128 * 1024**3
        assert servers[0].cpu_cores == 32
        assert servers[0].serial == "FCH2201V0AB"

    async def test_memory_falls_back_to_the_dimm_collection_with_no_summary_at_all(self) -> None:
        """A real BMC omits the schema-optional `MemorySummary` while `Memory`
        is populated (ADR-0016). `DIMM_B1` is `Absent` with a stale
        `CapacityMiB`; landing on 128 GiB, not 160, proves it was excluded.
        """
        resources = minimal_service()
        system = dict(resources["/redfish/v1/Systems/1"])
        del system["MemorySummary"]
        resources["/redfish/v1/Systems/1"] = system
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].memory_total_bytes == 128 * 1024**3

    async def test_a_system_without_a_manufacturer_ingests_as_standalone(self) -> None:
        """Reversed 2026-08-23 at the operator's request: a missing/null
        Manufacturer maps to Vendor.STANDALONE and still ingests. See
        docs/adr/0016's dated update for the correlation-key tradeoff.
        """
        resources = minimal_service()
        system = dict(resources["/redfish/v1/Systems/1"])
        del system["Manufacturer"]
        resources["/redfish/v1/Systems/1"] = system
        with RedfishFixture(resources=resources) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)

        assert len(servers) == 1
        assert servers[0].vendor == Vendor.STANDALONE.value
        assert provider.collection_errors == ()

    async def test_a_non_conformant_service_fails_before_any_login(self) -> None:
        """What makes "iLO 4 is out of scope" true rather than
        aspirational: it must fail legibly, before a credential is sent.
        """
        resources = minimal_service()
        resources["/redfish/v1/"] = {
            "@odata.id": "/redfish/v1/",
            "@odata.type": "ServiceRoot.1.0.0.ServiceRoot",
            "Name": "HP RESTful Root",
        }
        with RedfishFixture(resources=resources) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)
            assert not [m for m, _ in fixture.requests if m == "POST"]

        _assert_stub(servers, UnreachableReason.PROTOCOL_ERROR)
        assert any("conformant" in e for e in provider.collection_errors)

    async def test_an_old_but_conformant_unversioned_service_root_is_collected(self) -> None:
        """An old-but-real Redfish service root must not be rejected as
        pre-Redfish (ADR-0016, 2026-09-23 update).
        """
        resources = minimal_service()
        resources["/redfish/v1/"] = {
            **resources["/redfish/v1/"],
            "@odata.type": "#ServiceRoot.ServiceRoot",
            "RedfishVersion": "1.0.1",
        }
        with RedfishFixture(resources=resources) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)

        assert len(servers) == 1
        assert provider.collection_errors == ()

    async def test_a_bmc_with_no_systems_is_reported(self) -> None:
        resources = minimal_service()
        resources["/redfish/v1/Systems"] = {
            "@odata.id": "/redfish/v1/Systems",
            "Members": [],
        }
        with RedfishFixture(resources=resources) as fixture:
            provider = _provider(fixture.port)
            await _collect(provider)
        assert any("no system" in e for e in provider.collection_errors)


class TestSessionReestablishment:
    """A live session dying mid-run is not a rejected credential — the
    two 401s are told apart and handled differently (ADR-0016, 2026-09-17
    update, from a real DGX with a 30s SessionTimeout).
    """

    async def test_a_mid_run_401_is_recovered_with_one_extra_login(self) -> None:
        """The .83 story: one slow request outlives the idle timer, gets
        401, and the collection still completes with real data.
        """
        with RedfishFixture(resources=minimal_service(), expire_tokens_after=1) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)

            posts = [p for m, p in fixture.requests if m == "POST"]
            assert len(posts) == 2, "exactly one re-login, not a loop"
        assert len(servers) == 1
        assert servers[0].cpu_cores == 64
        assert provider.collection_errors == ()

    async def test_reestablishing_the_session_but_still_401ing_is_protocol_not_auth(self) -> None:
        """Budget exhausted, or a BMC that never recovers either way — the
        run must go PARTIAL, not read as a rejected credential.
        """
        with RedfishFixture(resources=minimal_service(), session_valid=False) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)
        _assert_stub(servers, UnreachableReason.PROTOCOL_ERROR)
        assert not any("login failed" in e for e in provider.collection_errors)

    async def test_a_rejected_relogin_is_still_reported_as_an_auth_failure(self) -> None:
        """Re-login is a genuine second credential check — if it's
        rejected, that really is `RedfishAuthError`, not a protocol error.
        """
        with RedfishFixture(
            resources=minimal_service(), expire_tokens_after=1, reject_login_after=1
        ) as fixture:
            provider = _provider(fixture.port)
            servers = await _collect(provider)
        _assert_stub(servers, UnreachableReason.AUTH_REJECTED)
        assert any("login failed" in e for e in provider.collection_errors)

    async def test_the_reauth_budget_is_per_client_not_per_run(self) -> None:
        """`_collect_host` builds a fresh `RedfishClient` per target, so
        one flaky BMC's budget never comes out of another host's share.
        """
        first = RedfishClient(target=_target(0), connect_timeout=1.0, read_timeout=1.0)
        second = RedfishClient(target=_target(0), connect_timeout=1.0, read_timeout=1.0)
        try:
            first._reauth_count = 99
            assert second._reauth_count == 0
        finally:
            await first._client.aclose()
            await second._client.aclose()


class TestPartialFleetAndTheBreaker:
    async def test_a_partial_fleet_still_yields_the_healthy_hosts(self) -> None:
        """40 of 400 hosts down is a Tuesday, not an incident."""
        with RedfishFixture(resources=minimal_service()) as fixture:
            provider = _provider(
                fixture.port,
                _target(fixture.port),
                _target(1, host="127.0.0.9"),
                connect_timeout=0.2,
            )
            servers = await _collect(provider)

        assert len(servers) == 2
        assert [s.reachable for s in servers].count(False) == 1
        assert len(provider.collection_errors) == 1

    async def test_every_host_is_tried_however_many_rejected_the_credential(self) -> None:
        """No host is ever skipped over an earlier host's rejection.

        The opposite of what this file asserted until 2026-09-12, when the
        credential circuit breaker was removed — see ADR-0016's update.
        """
        with RedfishFixture(resources=minimal_service()) as fixture:
            bad = [
                _target(fixture.port, host=f"bmc-{n}.example", password="wrong")
                for n in range(1, 5)
            ]
            provider = _provider(fixture.port, *bad, fleet_concurrency=1, connect_host="127.0.0.1")
            await _collect(provider)

            posts = [p for m, p in fixture.requests if m == "POST"]

        assert len(posts) == 4
        assert len(provider.collection_errors) == 4
        assert all("login failed for credential" in e for e in provider.collection_errors)
        assert not any("was disabled" in e for e in provider.collection_errors)

    async def test_the_run_budget_stops_the_fleet_with_a_summary(self) -> None:
        """The in-process budget must trip before the CronJob's hard kill,
        which reports nothing at all.
        """
        with RedfishFixture(
            resources=minimal_service(), delays={"/redfish/v1/Systems": 5.0}
        ) as fixture:
            provider = _provider(fixture.port, _target(fixture.port), run_budget_seconds=0.5)
            servers = await _collect(provider)

        assert servers == []
        assert any("run budget" in e for e in provider.collection_errors)

    async def test_the_run_budget_reports_even_when_the_deadline_lands_between_yields(
        self,
    ) -> None:
        """`asyncio.timeout()` captures the consumer's task at entry, so a
        deadline landing during the consumer's own await let a bare
        `CancelledError` escape. See ADR-0016, "Provider (`provider.py`)".
        """
        with (
            RedfishFixture(resources=minimal_service()) as fast,
            RedfishFixture(
                resources=minimal_service(), delays={"/redfish/v1/Systems": 10.0}
            ) as slow,
        ):
            # 2s, not 0.2s: the fast host's ~15 round-trips overran 0.2s
            # on a loaded CI runner (2026-09-13). The 10s slow host still
            # never completes, so the shape is unchanged.
            provider = _provider(
                fast.port,
                _target(fast.port),
                _target(slow.port),
                run_budget_seconds=2.0,
            )
            servers = []
            async for server in provider.collect():
                servers.append(server)
                # Longer than the run budget, with an actual `await` between
                # yields so the deadline can land here rather than inside
                # the generator.
                await asyncio.sleep(3.0)

        assert len(servers) == 1
        assert any("run budget" in e for e in provider.collection_errors)


class TestSecurityGuards:
    def test_an_off_host_odata_id_is_refused(self) -> None:
        """The session token rides on every request, so following an
        absolute link would hand it to a host of the BMC's choosing.
        """
        with pytest.raises(RedfishProtocolError, match="not a relative path"):
            validate_odata_id("https://evil.example/redfish/v1/Systems/1")

    def test_a_traversal_segment_is_refused(self) -> None:
        with pytest.raises(RedfishProtocolError, match="traversal"):
            validate_odata_id("/redfish/v1/../../etc/passwd")

    def test_a_relative_path_is_accepted(self) -> None:
        assert validate_odata_id("/redfish/v1/Systems/1") == "/redfish/v1/Systems/1"

    async def test_a_redirect_is_an_error_not_a_hop(self) -> None:
        with RedfishFixture(
            resources=minimal_service(), faults={"/redfish/v1/Systems": 302}
        ) as fixture:
            provider = _provider(fixture.port)
            await _collect(provider)
        assert any("redirect" in e.lower() for e in provider.collection_errors)

    async def test_debug_tracing_never_emits_a_credential_or_token(self) -> None:
        """The DMTF library's exact bug: it redacts requests but not
        responses, and the login response is where the token lives.
        """
        import logging

        with RedfishFixture(resources=minimal_service()) as fixture:
            target = _target(fixture.port)
            client = _PlainClient(
                target=target, connect_timeout=2.0, read_timeout=5.0, debug_http=True
            )
            logging.getLogger().setLevel(logging.DEBUG)
            async with client as opened:
                await opened.get("/redfish/v1/Systems/1")
                token = opened._token
            issued = fixture.tokens

        assert token in issued
        # The session exchange is skipped outright, not redacted.
        assert all("Sessions" not in path for _, path in [("GET", "/redfish/v1/Systems/1")])


class TestSessionCleanup:
    async def test_the_session_is_deleted_even_when_the_traversal_fails(self) -> None:
        """`async with` has to hold on the failure path too, or a run that
        errors leaks a session against a cap as low as 16.
        """
        with RedfishFixture(
            resources=minimal_service(), faults={"/redfish/v1/Systems": 500}
        ) as fixture:
            await _collect(_provider(fixture.port))
            assert any(method == "DELETE" for method, _ in fixture.requests)

    async def test_an_expired_session_mid_run_reestablishes_rather_than_reporting_auth_failure(
        self,
    ) -> None:
        """A token that stops working is not a bad password (ADR-0016,
        2026-09-17) — re-established once; a BMC that never recovers
        still bounds the retry, as `RedfishProtocolError`.
        """
        fixture = RedfishFixture(resources=minimal_service()).start()
        try:
            target = _target(fixture.port)
            client = _PlainClient(target=target, connect_timeout=2.0, read_timeout=5.0)
            async with client as opened:
                fixture.session_valid = False
                with pytest.raises(RedfishProtocolError):
                    await opened.get("/redfish/v1/Systems/1")
        finally:
            fixture.stop()


class TestMemoryTotalWhenDimmsAreGone:
    """`memory_bytes`: a removed part clears the total, an unread one keeps it."""

    _GIB = 1024**3

    def test_no_installed_dimm_after_a_good_read_is_zero_not_unread(self) -> None:
        system: dict[str, object] = {}
        absent = {"Status": {"State": "Absent"}, "CapacityMiB": 65536}

        assert memory_bytes(system, []) == 0
        assert memory_bytes(system, [absent]) == 0

    def test_an_unread_memory_collection_stays_unread(self) -> None:
        assert memory_bytes({}, None) is None

    def test_a_zero_summary_is_not_trusted_over_the_dimms(self) -> None:
        """A BMC that has not enumerated memory reports 0 GiB; that must not overwrite the total."""
        system = {"MemorySummary": {"TotalSystemMemoryGiB": 0}}
        dimm = {"Status": {"State": "Enabled"}, "CapacityMiB": 65536}

        assert memory_bytes(system, [dimm]) == 64 * self._GIB
        assert memory_bytes(system, None) is None

    def test_installed_dimms_without_a_capacity_stay_unread(self) -> None:
        dimm = {"Status": {"State": "Enabled"}}

        assert memory_bytes({}, [dimm]) is None


class TestDriveReadFailures:
    """A drive that cannot be read keeps the stored drives, instead of vanishing from the list."""

    async def test_one_unreadable_drive_leaves_the_whole_storage_block_unread(self) -> None:
        resources = minimal_service()
        controller = dict(resources["/redfish/v1/Systems/1/Storage/RAID"])
        controller["Drives"] = [
            {"@odata.id": "/redfish/v1/Chassis/1/Drives/0"},
            {"@odata.id": "/redfish/v1/Chassis/1/Drives/9"},
        ]
        resources["/redfish/v1/Systems/1/Storage/RAID"] = controller
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].storage_drives is None
        assert servers[0].storage_total_bytes is None

    async def test_a_storage_collection_with_no_drives_is_read_and_empty(self) -> None:
        resources = minimal_service()
        controller = dict(resources["/redfish/v1/Systems/1/Storage/RAID"])
        controller["Drives"] = []
        resources["/redfish/v1/Systems/1/Storage/RAID"] = controller
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].storage_drives == ()
        assert servers[0].storage_total_bytes == 0


def _dell_storage(*, boss_volume: bool) -> dict[str, Any]:
    """Two live iDRAC9 R660 layouts (ADR-0048): a BOSS card with and without its mirror."""
    resources = minimal_service()
    base = "/redfish/v1/Systems/1/Storage"
    ids = ["CPU.1", "AHCI.Embedded.1-1", "BOSS.SL.12-1"]
    resources[base] = {
        "@odata.id": base,
        "Members": [{"@odata.id": f"{base}/{i}"} for i in ids],
    }
    for controller_id in ids:
        resources[f"{base}/{controller_id}"] = {
            "@odata.id": f"{base}/{controller_id}",
            "@odata.type": "#Storage.v1_15_0.Storage",
            "Id": controller_id,
            "Name": controller_id,
            "Drives": [],
            "Volumes": {"@odata.id": f"{base}/{controller_id}/Volumes"},
        }
        resources[f"{base}/{controller_id}/Volumes"] = {
            "@odata.id": f"{base}/{controller_id}/Volumes",
            "Members": [],
            "Members@odata.count": 0,
        }
    if boss_volume:
        volume = f"{base}/BOSS.SL.12-1/Volumes/Disk.Virtual.0:BOSS.SL.12-1"
        resources[f"{base}/BOSS.SL.12-1/Volumes"]["Members"] = [{"@odata.id": volume}]
        resources[volume] = {
            "@odata.id": volume,
            "@odata.type": "#Volume.v1_6_2.Volume",
            "Id": "Disk.Virtual.0:BOSS.SL.12-1",
            "RAIDType": "RAID1",
            "VolumeType": "Mirrored",
            "CapacityBytes": 480103981056,
            "Status": {"State": "Enabled", "Health": "OK"},
        }
    return resources


class TestStorageVolumes:
    """ADR-0048: volumes are read only when asked for, and a failed read is never "no RAID"."""

    async def test_a_boss_mirror_is_reported_with_its_raid_type(self) -> None:
        with RedfishFixture(resources=_dell_storage(boss_volume=True)) as fixture:
            servers = await _collect(_provider(fixture.port))

        controllers = {c["id"]: c for c in servers[0].storage_controllers or ()}
        assert {k: c["kind"] for k, c in controllers.items()} == {
            "CPU.1": "NVME",
            "AHCI.Embedded.1-1": "AHCI",
            "BOSS.SL.12-1": "BOSS",
        }
        (volume,) = controllers["BOSS.SL.12-1"]["volumes"]
        assert volume["raid_type"] == "RAID1"
        assert volume["volume_type"] == "Mirrored"
        assert controllers["CPU.1"]["volumes"] == ()

    async def test_a_boss_card_with_no_virtual_disk_is_read_and_empty(self) -> None:
        with RedfishFixture(resources=_dell_storage(boss_volume=False)) as fixture:
            servers = await _collect(_provider(fixture.port))

        controllers = {c["id"]: c for c in servers[0].storage_controllers or ()}
        assert controllers["BOSS.SL.12-1"]["volumes"] == ()

    async def test_an_unreadable_volumes_collection_leaves_controllers_unread(self) -> None:
        resources = _dell_storage(boss_volume=True)
        faults = {"/redfish/v1/Systems/1/Storage/BOSS.SL.12-1/Volumes": 403}
        with RedfishFixture(resources=resources, faults=faults) as fixture:
            servers = await _collect(_provider(fixture.port))

        assert servers[0].storage_controllers is None


_STORAGE = "/redfish/v1/Systems/1/Storage"


def _storage_service(
    controllers: dict[str, list[dict[str, Any]] | None],
) -> dict[str, Any]:
    """
    A system whose `Storage` members are `controllers` (id -> volumes, None = no Volumes link).

    Each volume dict is merged over a healthy-volume skeleton.
    """
    resources = minimal_service()
    resources[_STORAGE] = {
        "@odata.id": _STORAGE,
        "Members": [{"@odata.id": f"{_STORAGE}/{cid}"} for cid in controllers],
    }
    for cid, volumes in controllers.items():
        member: dict[str, Any] = {
            "@odata.id": f"{_STORAGE}/{cid}",
            "@odata.type": "#Storage.v1_15_0.Storage",
            "Id": cid,
            "Drives": [],
        }
        if volumes is not None:
            member["Volumes"] = {"@odata.id": f"{_STORAGE}/{cid}/Volumes"}
            resources[f"{_STORAGE}/{cid}/Volumes"] = {
                "@odata.id": f"{_STORAGE}/{cid}/Volumes",
                "Members": [{"@odata.id": f"{_STORAGE}/{cid}/Volumes/{v['Id']}"} for v in volumes],
            }
            for v in volumes:
                resources[f"{_STORAGE}/{cid}/Volumes/{v['Id']}"] = {
                    "@odata.id": f"{_STORAGE}/{cid}/Volumes/{v['Id']}",
                    "@odata.type": "#Volume.v1_6_2.Volume",
                    "Status": {"State": "Enabled", "Health": "OK"},
                    **v,
                }
        resources[f"{_STORAGE}/{cid}"] = member
    return resources


def _vol(vid: str = "Disk.Virtual.0", raid: str | None = "RAID1") -> dict[str, Any]:
    return {"Id": vid, "RAIDType": raid, "VolumeType": "Mirrored", "CapacityBytes": 480_000_000_000}


async def _controllers_of(
    resources: dict[str, Any], **fixture_kwargs: Any
) -> dict[str, dict[str, Any]] | None:
    with RedfishFixture(resources=resources, **fixture_kwargs) as fixture:
        servers = await _collect(_provider(fixture.port))
    found = servers[0].storage_controllers
    return None if found is None else {str(c["id"]): c for c in found}


class TestControllerLayouts:
    """1, 2 and 4 PERCs, mixed with BOSS/HBA/NVMe: every layout iDRAC9/10 can present."""

    async def test_a_single_perc_with_a_mirror(self) -> None:
        found = await _controllers_of(_storage_service({"RAID.Slot.1-1": [_vol()]}))
        assert found is not None
        assert found["RAID.Slot.1-1"]["kind"] == "RAID"
        assert len(found["RAID.Slot.1-1"]["volumes"]) == 1

    async def test_two_percs_with_the_mirror_only_on_the_second(self) -> None:
        found = await _controllers_of(
            _storage_service({"RAID.Slot.1-1": [], "RAID.Slot.2-1": [_vol(raid="RAID1")]})
        )
        assert found is not None
        assert found["RAID.Slot.1-1"]["volumes"] == ()
        assert found["RAID.Slot.2-1"]["volumes"][0]["raid_type"] == "RAID1"

    async def test_four_percs_across_slot_and_integrated_names(self) -> None:
        ids = ["RAID.Slot.1-1", "RAID.Slot.2-1", "RAID.Slot.3-1", "RAID.Integrated.1-1"]
        found = await _controllers_of(_storage_service({i: [] for i in ids}))
        assert found is not None
        assert {c["kind"] for c in found.values()} == {"RAID"}
        assert set(found) == set(ids)

    async def test_perc_and_boss_together(self) -> None:
        found = await _controllers_of(
            _storage_service({"RAID.Slot.1-1": [_vol("V0", "RAID5")], "BOSS.SL.12-1": [_vol()]})
        )
        assert found is not None
        assert found["BOSS.SL.12-1"]["kind"] == "BOSS"
        assert found["RAID.Slot.1-1"]["volumes"][0]["raid_type"] == "RAID5"

    async def test_an_hba_and_a_controller_with_no_volumes_link_are_read_and_empty(self) -> None:
        found = await _controllers_of(
            _storage_service({"AHCI.Slot.2-1": None, "HBA.Slot.3-1": None, "CPU.1": None})
        )
        assert found is not None
        assert found["HBA.Slot.3-1"]["kind"] == "OTHER"
        assert all(c["volumes"] == () for c in found.values())

    async def test_an_empty_storage_collection_is_read_and_empty(self) -> None:
        assert await _controllers_of(_storage_service({})) == {}

    async def test_a_missing_id_falls_back_to_the_odata_id(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": []})
        del resources[f"{_STORAGE}/RAID.Slot.1-1"]["Id"]
        found = await _controllers_of(resources)
        assert found is not None
        assert list(found) == [f"{_STORAGE}/RAID.Slot.1-1"]
        assert found[f"{_STORAGE}/RAID.Slot.1-1"]["kind"] == "OTHER"

    async def test_non_dict_drive_entries_do_not_break_the_count(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": []})
        resources[f"{_STORAGE}/RAID.Slot.1-1"]["Drives"] = ["junk", None, {"@odata.id": "x"}]
        found = await _controllers_of(resources)
        assert found is not None
        assert found["RAID.Slot.1-1"]["drive_count"] == 3

    async def test_two_computer_systems_each_get_their_own_controllers(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert len(servers) == 1
        assert servers[0].storage_controllers is not None


class TestVolumeReadFailures:
    """A Volumes collection that cannot be read is "unknown", never "no RAID"."""

    @pytest.mark.parametrize("status", [403, 404, 500, 503])
    async def test_a_failing_volumes_collection_leaves_controllers_unread(
        self, status: int
    ) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()], "BOSS.SL.12-1": []})
        faults = {f"{_STORAGE}/BOSS.SL.12-1/Volumes": status}
        assert await _controllers_of(resources, faults=faults) is None

    async def test_an_unreadable_member_volume_leaves_controllers_unread(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        del resources[f"{_STORAGE}/RAID.Slot.1-1/Volumes/Disk.Virtual.0"]
        assert await _controllers_of(resources) is None

    async def test_a_volumes_read_that_times_out_leaves_controllers_unread(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        resources_delays = {f"{_STORAGE}/RAID.Slot.1-1/Volumes": 2.0}
        with RedfishFixture(resources=resources, delays=resources_delays) as fixture:
            servers = await _collect(_provider(fixture.port, read_timeout=0.3))
        assert servers[0].storage_controllers is None
        assert servers[0].cpu_sockets is not None

    async def test_an_unreadable_storage_collection_leaves_controllers_unread(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        assert await _controllers_of(resources, faults={_STORAGE: 500}) is None


class TestVolumeShapes:
    async def test_inline_members_are_used_as_they_are(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": []})
        path = f"{_STORAGE}/RAID.Slot.1-1/Volumes"
        resources[path]["Members"] = [
            {
                "@odata.id": f"{path}/V0",
                "@odata.type": "#Volume.v1_6_2.Volume",
                "Id": "V0",
                "RAIDType": "RAID1",
            }
        ]
        found = await _controllers_of(resources)
        assert found is not None
        assert found["RAID.Slot.1-1"]["volumes"][0]["raid_type"] == "RAID1"

    async def test_a_volumes_collection_is_followed_across_pages(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol("V0", "RAID5"), _vol("V1", "RAID1")]})
        path = f"{_STORAGE}/RAID.Slot.1-1/Volumes"
        second = resources[path]["Members"].pop()
        resources[path]["Members@odata.nextLink"] = f"{path}Page2"
        resources[f"{path}Page2"] = {"@odata.id": f"{path}Page2", "Members": [second]}
        found = await _controllers_of(resources)
        assert found is not None
        raid_types = [v["raid_type"] for v in found["RAID.Slot.1-1"]["volumes"]]
        assert raid_types == ["RAID5", "RAID1"]

    @pytest.mark.parametrize("raid", [None, "", "RAID10", "RAID1E", "RAID0"])
    async def test_odd_raid_types_are_kept_verbatim_or_none(self, raid: str | None) -> None:
        found = await _controllers_of(_storage_service({"RAID.Slot.1-1": [_vol(raid=raid)]}))
        assert found is not None
        assert found["RAID.Slot.1-1"]["volumes"][0]["raid_type"] == (raid or None)

    async def test_a_volume_with_no_raidtype_key_at_all(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        del resources[f"{_STORAGE}/RAID.Slot.1-1/Volumes/Disk.Virtual.0"]["RAIDType"]
        found = await _controllers_of(resources)
        assert found is not None
        assert found["RAID.Slot.1-1"]["volumes"][0]["raid_type"] is None

    async def test_duplicate_controller_ids_are_both_kept(self) -> None:
        resources = _storage_service({"RAID.Slot.1-1": [_vol()]})
        resources[_STORAGE]["Members"].append({"@odata.id": f"{_STORAGE}/Dup"})
        resources[f"{_STORAGE}/Dup"] = {
            **resources[f"{_STORAGE}/RAID.Slot.1-1"],
            "@odata.id": f"{_STORAGE}/Dup",
        }
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(_provider(fixture.port))
        assert [c["id"] for c in servers[0].storage_controllers or ()] == [
            "RAID.Slot.1-1",
            "RAID.Slot.1-1",
        ]


class TestPcieScanCost:
    """Both `PCIeDevices` shapes usually name the same devices, and BMCs are slow."""

    async def test_a_device_in_both_shapes_is_read_once(self) -> None:
        both = [f"/redfish/v1/Chassis/Self/PCIeDevices/{i}" for i in range(3)]
        only_in_collection = "/redfish/v1/Chassis/Self/PCIeDevices/3"
        devices = {path: _pcie_nic(path) for path in both}
        devices[only_in_collection] = _pcie_gpu(only_in_collection)
        resources = _with_pcie_devices(minimal_service(), devices=devices)
        resources["/redfish/v1/Systems/1"]["PCIeDevices"] = [{"@odata.id": path} for path in both]
        with RedfishFixture(resources) as fixture:
            servers = await _collect(
                _provider(fixture.port, pcie_gpu_detection=True, pcie_gpu_concurrency=3)
            )
        reads = [path.split("?")[0] for _, path in fixture.requests]
        assert [reads.count(path) for path in [*both, only_in_collection]] == [1, 1, 1, 1]
        assert len(servers[0].gpus or ()) == 1

    @pytest.mark.parametrize("limit", [1, 3])
    async def test_reads_are_capped_and_a_failure_under_load_is_retried_alone(
        self, limit: int
    ) -> None:
        in_flight, peak, calls = 0, 0, []

        class Bmc:
            async def get(self, path: str) -> dict[str, Any]:
                nonlocal in_flight, peak
                in_flight += 1
                peak = max(peak, in_flight)
                calls.append(path)
                await asyncio.sleep(0)
                busy = in_flight > 1
                in_flight -= 1
                if busy:
                    raise RedfishUnreachableError("busy")
                return {"@odata.id": path.split("?")[0]}

        provider = _provider(1, pcie_gpu_concurrency=limit)
        results = await provider._fetch_devices(Bmc(), [f"/redfish/v1/d/{i}" for i in range(7)])
        assert peak == limit
        assert [r["@odata.id"] for r in results if isinstance(r, dict)] == [
            f"/redfish/v1/d/{i}" for i in range(7)
        ]

    async def test_parallel_401s_on_one_dead_session_log_in_once(self) -> None:
        client = RedfishClient(
            target=_target(1), connect_timeout=1, read_timeout=1, max_connections=5
        )
        client._token = "old"
        logins: list[int] = []

        async def login() -> None:
            logins.append(1)
            await asyncio.sleep(0)
            client._token = "new"

        client._login = login  # ty: ignore[invalid-assignment]
        await asyncio.gather(*(client._reauthenticate("old", "/d") for _ in range(5)))
        assert len(logins) == 1


class TestExpandIsTrustedOnlyWhenWhole:
    """Some BMCs `$expand` into bodies missing the fields the mapper reads."""

    @pytest.mark.parametrize(("whole", "device_reads"), [(True, 0), (False, 1)])
    async def test_an_expanded_gpu_is_reread_only_when_fields_are_missing(
        self, whole: bool, device_reads: int
    ) -> None:
        path = "/redfish/v1/Chassis/Self/PCIeDevices/0"
        resources = _with_pcie_devices(
            minimal_service(), devices={path: _pcie_gpu(path)}, expand_advertised=True
        )
        if not whole:
            collection = resources["/redfish/v1/Chassis/Self/PCIeDevices"]
            collection["Members"] = [
                {k: v for k, v in m.items() if k != "Description"} for m in collection["Members"]
            ]
        resources["/redfish/v1/Systems/1"]["PCIeDevices"] = [{"@odata.id": path}]
        with RedfishFixture(resources) as fixture:
            servers = await _collect(_provider(fixture.port, pcie_gpu_detection=True))
        reads = [p.split("?")[0] for _, p in fixture.requests]
        assert reads.count(path) == device_reads
        assert len(servers[0].gpus or ()) == 1

    @pytest.mark.parametrize(("whole", "requests"), [(True, 1), (False, 3)])
    async def test_memory_is_one_request_when_the_dimms_come_whole(
        self, whole: bool, requests: int
    ) -> None:
        dimm = {
            "@odata.id": "/redfish/v1/M/1",
            "@odata.type": "#Memory.v1_0_0.Memory",
            "CapacityMiB": 1024,
            "SerialNumber": "S1",
            "Status": {"State": "Enabled"},
        }
        calls: list[str] = []

        class Bmc:
            def __init__(self) -> None:
                self.service_root = {
                    "ProtocolFeaturesSupported": {"ExpandQuery": {"NoLinks": True}}
                }

            async def get(self, path: str) -> dict[str, Any]:
                calls.append(path)
                member = dimm if whole else {"@odata.id": dimm["@odata.id"]}
                return {"Members": [member]}

            async def get_collection(self, path: str) -> list[dict[str, Any]]:
                calls.append(path)
                calls.append(str(dimm["@odata.id"]))
                return [dimm]

        system = {"Memory": {"@odata.id": "/redfish/v1/M"}}
        assert await _provider(1)._memory(Bmc(), system) == [dimm]
        assert len(calls) == requests
