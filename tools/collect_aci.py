"""CLI: map every Dell server's NICs to their ACI leaf ports into `Server.aci` (ADR-0073).

Run weekly by the server-scan chart's `aci-map` CronJob (`concurrencyPolicy: Forbid`, so two
scheduled runs never overlap). The iDRAC login is its own (`INVENTORY_ACI_IDRAC_*`).

Usage:
    uv run python -m tools.collect_aci [--dry-run] [--purge-mac-cache]

Exit codes: 0 done (per-server problems are logged, not fatal), 1 no BCS account could log in or
no non-excluded Dell server was read (no BMC host, unmapped site or failed iDRAC read), 2 the
configuration is incomplete or malformed (a non-https BCS URL included).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import sys
from collections import Counter
from datetime import timedelta

import structlog

from app.application.services.aci_mapping import AciConfig, AciMappingService, AciRunSummary
from app.application.services.audit_service import AuditService
from app.application.services.health_policy_service import HealthPolicyService
from app.config import get_settings
from app.config.settings import Settings
from app.domain.services.aci import normalize_mac, parse_site_fabric_map
from app.domain.services.health.metrics import build_default_registry
from app.infrastructure.aci.bcs_client import (
    BcsClient,
    BcsConfigError,
    BcsLoginError,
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
from app.infrastructure.logging import configure_logging
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.aci_cache_repository import MongoAciCacheRepository
from app.infrastructure.mongodb.audit_event_repository import MongoAuditEventRepository
from app.infrastructure.mongodb.health_policy_repository import MongoHealthPolicyRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository

logger = structlog.get_logger(__name__)

EXIT_OK = 0
EXIT_SYSTEMIC = 1
EXIT_CONFIG = 2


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


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """
    Parse the command line.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.

    Returns:
        argparse.Namespace: `dry_run` and `purge_mac_cache`.
    """
    parser = argparse.ArgumentParser(prog="python -m tools.collect_aci", description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="read and resolve, write nothing (the cache included)",
    )
    parser.add_argument(
        "--purge-mac-cache",
        action="store_true",
        help="drop every cached MAC -> leaf/port first (after leaves were renamed or moved)",
    )
    return parser.parse_args(argv)


def _log_summary(summary: AciRunSummary) -> None:
    """
    Log the run's counts and how its problems break down; each one was logged as it happened.

    Args:
        summary (AciRunSummary): The run's summary.
    """
    by_kind = Counter(line[1 : line.index("]")] for line in summary.errors if "]" in line)
    logger.info(
        "aci.run_completed",
        seconds=summary.seconds,
        servers=summary.servers,
        excluded=summary.excluded,
        scanned=summary.scanned,
        nic_rows=summary.nic_rows,
        redfish_failures=summary.redfish_failures,
        unmapped_site=summary.unmapped_site,
        no_bmc=summary.no_bmc,
        mac_cache_hits=summary.mac_cache_hits,
        mac_lookups=summary.mac_lookups,
        mac_misses=summary.mac_misses,
        mac_reverified=summary.mac_reverified,
        mac_moved=summary.mac_moved,
        mac_skipped=summary.mac_skipped,
        mac_not_learned=summary.mac_not_learned,
        rate_limit_waits=summary.rate_limit_waits,
        rate_limit_wait_seconds=summary.rate_limit_wait_seconds,
        stale_skipped=summary.stale_skipped,
        interface_fetched=summary.interface_fetched,
        written=summary.written,
        unchanged=summary.unchanged,
        conflicts=summary.conflicts,
        errors=len(summary.errors),
        errors_by_kind=dict(sorted(by_kind.items())),
    )


async def _run(args: argparse.Namespace) -> int:
    """
    One run against the configured databases, iDRACs and BCS.

    Args:
        args (argparse.Namespace): The parsed command line.

    Returns:
        int: The process exit code.
    """
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        service_name=settings.service_name,
        environment=settings.environment,
    )
    try:
        config = build_config(settings, dry_run=args.dry_run)
        files = credential_files(settings)
        raw_accounts = files.get(BCS_ACCOUNTS)
        accounts = parse_accounts(raw_accounts)
        bcs = BcsClient(
            base_url=settings.aci_bcs_url,
            accounts=accounts,
            verify_tls=settings.aci_bcs_verify_tls,
            timeout_seconds=settings.aci_bcs_timeout_seconds,
            ca_bundle=settings.aci_bcs_ca_bundle,
            pacing=Pacing(
                start=settings.aci_lookup_interval_seconds,
                floor=settings.aci_lookup_interval_seconds,
                ceiling=max(Pacing().ceiling, settings.aci_lookup_interval_seconds),
            ),
        )
    except (ConfigError, BcsConfigError, OSError, ssl.SSLError) as exc:
        logger.error("aci.config_invalid", error=str(exc))  # noqa: TRY400 - the message is the cause
        return EXIT_CONFIG
    logger.info(
        "aci.config_loaded",
        bcs_url=settings.aci_bcs_url,
        bcs_accounts=len(accounts),
        credentials_dir=settings.aci_credentials_dir or None,
        bcs_verify_tls=settings.aci_bcs_verify_tls,
        bcs_ca_bundle=settings.aci_bcs_ca_bundle or None,
        idrac_verify_tls=settings.aci_idrac_verify_tls,
        idrac_ca_bundle=settings.redfish_ca_bundle or None,
        lookup_interval_seconds=settings.aci_lookup_interval_seconds,
        mac_cache_days=settings.aci_mac_cache_days,
        log_level=settings.log_level,
    )
    reader = IdracSwitchReader(
        credential=IdracCredentialSource(files),
        port=settings.aci_idrac_port,
        verify_tls=settings.aci_idrac_verify_tls,
        ca_bundle=settings.redfish_ca_bundle or None,
        connect_timeout=settings.redfish_connect_timeout_seconds,
        read_timeout=settings.redfish_read_timeout_seconds,
        tls_min_version=settings.redfish_tls_min_version,
    )
    mongo = MongoClientHolder(settings)
    await mongo.connect()
    try:
        cache = MongoAciCacheRepository(mongo)
        await bcs.login()
        if args.purge_mac_cache and args.dry_run:
            logger.warning("aci.mac_cache_purge_skipped", reason="--dry-run writes nothing")
        elif args.purge_mac_cache:
            logger.info("aci.mac_cache_purged", deleted=await cache.purge_macs())
        service = AciMappingService(
            repo=MongoServerRepository(mongo, cursor_secret=settings.cursor_secret),
            cache=cache,
            fabric=bcs,
            reader=reader,
            audit=AuditService(repo=MongoAuditEventRepository(mongo)),
            health=HealthPolicyService(
                policy_repo=MongoHealthPolicyRepository(mongo), registry=build_default_registry()
            ),
            config=config,
            reload=BcsAccountsReloader(files, bcs, raw_accounts),
        )
        summary = await service.run()
        if bcs.failed_logins:
            logger.error("aci.bcs_logins_failed", users=bcs.failed_logins)
    except BcsLoginError as exc:
        summary, unavailable = None, str(exc)
    else:
        unavailable = None
    finally:
        await bcs.aclose()
        await mongo.close()
    if summary is None:
        logger.error("aci.bcs_unavailable", error=unavailable)
        return EXIT_SYSTEMIC
    _log_summary(summary)
    if summary.scanned == 0 and summary.servers > summary.excluded:
        logger.error("aci.nothing_scanned", reason="see the aci.server_error lines above")
        return EXIT_SYSTEMIC
    return EXIT_OK


def main(argv: list[str] | None = None) -> None:
    """
    Entry point for `python -m tools.collect_aci`.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.
    """
    sys.exit(asyncio.run(_run(_parse_args(argv))))


if __name__ == "__main__":
    main()
