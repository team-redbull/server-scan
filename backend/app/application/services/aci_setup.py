"""Shared ACI wiring: settings checks and the BCS and iDRAC clients (ADR-0073).

Used by the weekly job (`tools.collect_aci`) and, with `INVENTORY_ACI_LIVE_RECHECK_ENABLED`, by
the API for "Fetch now" and the live recheck of `/servers/available`.
"""

from __future__ import annotations

import json
import ssl
from datetime import timedelta

import structlog

from app.application.services.aci_live import AciLiveRefresh
from app.application.services.aci_mapping import AciConfig, AciMappingService
from app.application.services.audit_service import AuditService
from app.application.services.health_policy_service import HealthPolicyService
from app.config.settings import Settings
from app.domain.services.aci import normalize_mac, parse_site_fabric_map
from app.domain.services.health.metrics import build_default_registry
from app.infrastructure.aci.bcs_client import (
    BcsClient,
    BcsConfigError,
    Pacing,
    parse_accounts,
)
from app.infrastructure.aci.credentials import (
    BCS_ACCOUNTS,
    IDRAC_PASSWORD,
    IDRAC_USERNAME,
    BcsAccountsReloader,
    CredentialFiles,
    IdracCredentialSource,
)
from app.infrastructure.aci.idrac_switch import IdracSwitchReader
from app.infrastructure.aci.tuning import AciTuning
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.aci_cache_repository import MongoAciCacheRepository
from app.infrastructure.mongodb.audit_event_repository import MongoAuditEventRepository
from app.infrastructure.mongodb.health_policy_repository import MongoHealthPolicyRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository

logger = structlog.get_logger(__name__)


class ConfigError(ValueError):
    """The job's settings are incomplete or malformed."""


def parse_fixups(raw: str) -> dict[str, str]:
    """
    `INVENTORY_ACI_MAC_FIXUPS`: a JSON object of corrupted MAC -> true MAC.

    Args:
        raw (str): The setting; empty means none.

    Returns:
        dict[str, str]: Both sides normalized.

    Raises:
        ConfigError: When it is not a JSON object of strings.
    """
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"INVENTORY_ACI_MAC_FIXUPS is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in data.items()
    ):
        raise ConfigError("INVENTORY_ACI_MAC_FIXUPS must be a JSON object of MAC -> MAC strings")
    return {normalize_mac(k): normalize_mac(v) for k, v in data.items()}


def build_tuning(settings: Settings) -> AciTuning:
    """
    The live-editable knobs: the mounted ConfigMap's files, else the environment.

    Args:
        settings (Settings): The process settings.

    Returns:
        AciTuning: Re-read on every call of a getter.
    """
    return AciTuning(
        settings.aci_tuning_dir,
        {
            "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY": str(settings.aci_cached_server_concurrency),
            "INVENTORY_ACI_INTERFACE_CONCURRENCY": str(settings.aci_interface_concurrency),
            "INVENTORY_ACI_RATE_LIMIT_WAITS_SECONDS": settings.aci_rate_limit_waits_seconds,
            "INVENTORY_ACI_PORT_ERROR_GRACE_SECONDS": str(settings.aci_port_error_grace_seconds),
            "INVENTORY_ACI_WRITE_ATTEMPTS": str(settings.aci_write_attempts),
            "INVENTORY_ACI_CREDENTIAL_RELOAD_SECONDS": str(settings.aci_credential_reload_seconds),
            "INVENTORY_ACI_MAX_BAD_LOGINS": str(settings.aci_max_bad_logins),
            "INVENTORY_ACI_BCS_TIMEOUT_SECONDS": str(settings.aci_bcs_timeout_seconds),
        },
    )


def credential_files(settings: Settings) -> CredentialFiles:
    """
    The credentials as they are now: the mounted files, else the environment.

    Args:
        settings (Settings): The process settings.

    Returns:
        CredentialFiles: Re-read on every `get`.
    """
    return CredentialFiles(
        settings.aci_credentials_dir,
        {
            BCS_ACCOUNTS: settings.aci_bcs_accounts.get_secret_value(),
            IDRAC_USERNAME: settings.aci_idrac_username,
            IDRAC_PASSWORD: settings.aci_idrac_password.get_secret_value(),
        },
    )


def build_config(settings: Settings, *, dry_run: bool) -> AciConfig:
    """
    Parse and check every ACI setting the run needs.

    Args:
        settings (Settings): The process settings.
        dry_run (bool): Write nothing.

    Returns:
        AciConfig: The parsed settings.

    Raises:
        ConfigError: Naming the variable to fix.
    """
    files = credential_files(settings)
    missing = [
        name
        for name, value in (
            ("INVENTORY_ACI_BCS_URL", settings.aci_bcs_url),
            (BCS_ACCOUNTS, files.get(BCS_ACCOUNTS)),
            ("INVENTORY_ACI_SITE_FABRIC_MAP", settings.aci_site_fabric_map),
            (IDRAC_USERNAME, files.get(IDRAC_USERNAME)),
            (IDRAC_PASSWORD, files.get(IDRAC_PASSWORD)),
        )
        if not value.strip()
    ]
    if missing:
        raise ConfigError(f"the ACI job needs {', '.join(missing)}")
    if not settings.aci_bcs_url.strip().lower().startswith("https://"):
        raise ConfigError(
            "INVENTORY_ACI_BCS_URL must be an https:// URL (it carries BCS passwords)"
        )
    try:
        site_fabric = parse_site_fabric_map(settings.aci_site_fabric_map)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return AciConfig(
        site_fabric=site_fabric,
        exclude=[e.strip().lower() for e in settings.aci_exclude_servers.split(",") if e.strip()],
        mac_fixups=parse_fixups(settings.aci_mac_fixups),
        idrac_concurrency=settings.aci_idrac_concurrency,
        mac_max_age=timedelta(days=settings.aci_mac_cache_days),
        lookup_budget_seconds=settings.aci_lookup_budget_seconds,
        dry_run=dry_run,
    )


def build_bcs(
    settings: Settings, accounts: list[tuple[str, str]], tuning: AciTuning | None = None
) -> BcsClient:
    """
    The BCS client for these accounts, with the configured pacing and TLS.

    Args:
        settings (Settings): The process settings.
        accounts (list[tuple[str, str]]): The parsed BCS accounts.
        tuning (AciTuning | None): The live knobs; the environment's when None.

    Returns:
        BcsClient: Not yet logged in.
    """
    return BcsClient(
        base_url=settings.aci_bcs_url,
        accounts=accounts,
        verify_tls=settings.aci_bcs_verify_tls,
        timeout_seconds=settings.aci_bcs_timeout_seconds,
        ca_bundle=settings.aci_bcs_ca_bundle,
        tuning=tuning or build_tuning(settings),
        pacing=Pacing(
            start=settings.aci_lookup_interval_seconds,
            floor=settings.aci_lookup_interval_seconds,
            ceiling=max(Pacing().ceiling, settings.aci_lookup_interval_seconds),
        ),
    )


def build_reader(settings: Settings, files: CredentialFiles) -> IdracSwitchReader:
    """
    The iDRAC reader with the ACI job's own login.

    Args:
        settings (Settings): The process settings.
        files (CredentialFiles): Where the iDRAC login is read from.

    Returns:
        IdracSwitchReader: The reader.
    """
    return IdracSwitchReader(
        credential=IdracCredentialSource(files),
        port=settings.aci_idrac_port,
        verify_tls=settings.aci_idrac_verify_tls,
        ca_bundle=settings.redfish_ca_bundle or None,
        connect_timeout=settings.redfish_connect_timeout_seconds,
        read_timeout=settings.redfish_read_timeout_seconds,
        tls_min_version=settings.redfish_tls_min_version,
    )


def build_live_refresh(settings: Settings, mongo: MongoClientHolder) -> AciLiveRefresh | None:
    """
    The API's live ACI refresh, or None when it is off or its settings are not usable.

    Args:
        settings (Settings): The process settings.
        mongo (MongoClientHolder): The connected database.

    Returns:
        AciLiveRefresh | None: Built once for the process; its BCS login happens on first use.
    """
    if not settings.aci_live_recheck_enabled:
        return None
    try:
        config = build_config(settings, dry_run=False)
        files = credential_files(settings)
        raw_accounts = files.get(BCS_ACCOUNTS)
        tuning = build_tuning(settings)
        bcs = build_bcs(settings, parse_accounts(raw_accounts), tuning)
        reader = build_reader(settings, files)
    except (ConfigError, BcsConfigError, OSError, ssl.SSLError) as exc:
        logger.error("aci.live_refresh_disabled", error=str(exc))  # noqa: TRY400 - the cause
        return None
    service = AciMappingService(
        repo=MongoServerRepository(mongo, cursor_secret=settings.cursor_secret),
        cache=MongoAciCacheRepository(mongo),
        fabric=bcs,
        reader=reader,
        audit=AuditService(repo=MongoAuditEventRepository(mongo)),
        health=HealthPolicyService(
            policy_repo=MongoHealthPolicyRepository(mongo), registry=build_default_registry()
        ),
        config=config,
        reload=BcsAccountsReloader(files, bcs, raw_accounts),
        tuning=tuning,
    )
    logger.info("aci.live_refresh_enabled", bcs_url=settings.aci_bcs_url)
    return AciLiveRefresh(
        service=service, timeout_seconds=settings.aci_live_timeout_seconds, close=bcs.aclose
    )
