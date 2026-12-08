"""Centralized application configuration.

All environment lookups go through this module — never scatter `os.environ`
calls through the codebase. Settings are loaded once at startup and injected
via FastAPI dependencies (see `app.main`), not imported as a bare module-level
singleton, so tests can override them cleanly with `dependency_overrides`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_INSECURE_DEV_CURSOR_SECRET = "dev-insecure-cursor-secret-change-in-production"  # noqa: S105 - dev default, not a real secret
_INSECURE_DEV_SESSION_SECRET = "dev-insecure-session-secret-change-in-production"  # noqa: S105 - dev default, not a real secret


class Settings(BaseSettings):
    """
    Application settings, sourced from environment variables and an optional `.env` file.

    Every field's environment variable is prefixed `INVENTORY_`; see
    `.env.example` for the full list with explanations.
    """

    model_config = SettingsConfigDict(
        env_prefix="INVENTORY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "server-scan-api"
    environment: Literal["development", "test", "staging", "production"] = "development"

    # Bound inside the container, where 127.0.0.1 would be unreachable from
    # the pod network; exposure is the Service/network policy's job.
    host: str = "0.0.0.0"  # noqa: S104
    port: int = 8080
    # NoDecode: pydantic-settings would otherwise JSON-decode a list-typed
    # env var before `_split_csv` sees the comma-separated string.
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    skill_dir: str | None = None

    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "server-scan"
    mongo_connect_timeout_ms: int = 5_000
    mongo_server_selection_timeout_ms: int = 5_000
    mongo_socket_timeout_ms: int = 10_000
    mongo_max_pool_size: int = 100
    mongo_min_pool_size: int = 0

    # The operator's warranty collection (ADR-0070); an empty URI turns warranty off.
    warranty_mongo_uri: str = ""
    warranty_database: str = "MongoDB-Nitur"
    warranty_collection: str = "warranty-excel-new"
    warranty_expiring_days: int = 90

    redis_uri: str = "redis://localhost:6379/0"
    redis_connect_timeout_seconds: float = 2.0
    redis_socket_timeout_seconds: float = 2.0
    redis_max_connections: int = 50

    default_page_size: int = 50
    max_page_size: int = 200
    cursor_secret: str = _INSECURE_DEV_CURSOR_SECRET

    max_available_count: int = 20
    available_max_attempts: int = 5

    capacity_aliases: str = ""

    available_recheck_timeouts: str = ""

    # `seed:count[:epoch]` of a `tools.seed_inventory` fleet; development only (ADR-0064).
    fake_managers: str = ""

    sites: str = ""
    site_bmc_prefixes: str = ""

    # The field name must equal the env var suffix — deploy/README.md,
    # "Configuration notes".
    gpu_models: str = ""

    nic_os_names: str = ""

    regex_max_pattern_length: int = 200
    regex_match_timeout_seconds: float = 0.25

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    metrics_enabled: bool = True
    stale_after_seconds: int = 43200
    metrics_fleet_refresh_seconds: float = 30.0

    # --- Pruning (tools/prune_servers.py, ADR-0037) ---
    prune_enabled: bool = False
    prune_after_seconds: int = 86400
    prune_max_fraction: float = 0.2
    prune_max_run_age_seconds: int = 21600

    # --- Audit retention (tools/prune_events.py, ADR-0045) ---
    audit_retention_days: int = 180
    audit_retention_report_only: bool = True
    audit_retention_batch_size: int = 5000
    audit_retention_max_batches: int = Field(default=200, ge=1)

    # --- iDRAC reset on all-UNKNOWN disks/NICs (OPENMANAGE collector, ADR-0050) ---
    idrac_reset_report_only: bool = True
    idrac_reset_cooldown_hours: float = Field(default=12.0, gt=0)
    idrac_reset_max_per_run: int = Field(default=10, ge=0)  # 0 turns the reset off

    # --- Fleet rename sweep (tools/rename_fleet.py, ADR-0071); an empty URL turns it off ---
    renamer_url: str = ""
    renamer_username: str = ""
    renamer_password: SecretStr = SecretStr("")
    renamer_report_only: bool = True
    renamer_verify_tls: bool = True
    renamer_ca_bundle: str = ""
    renamer_chunk_size: int = Field(default=5, ge=1)
    renamer_cooldown_hours: float = Field(default=24.0, gt=0)
    renamer_max_per_run: int = Field(default=50, ge=1)
    renamer_timeout_seconds: float = Field(default=310.0, gt=0)
    renamer_run_budget_seconds: float = Field(default=540.0, gt=0)
    # Comma-separated; a server whose name contains any of these (case-insensitive) is never sent.
    renamer_skip_name_contains: str = "-mce-,-seed-"

    # --- Collectors (tools/run_collector.py, not the API process) ---
    ucs_manager_username: str = ""
    ucs_manager_password: SecretStr = SecretStr("")

    ucs_central_ip: str = ""
    ucs_central_username: str = ""
    ucs_central_password: SecretStr = SecretStr("")

    oneview_ip: str = ""
    oneview_username: str = ""
    oneview_password: SecretStr = SecretStr("")

    oneview_api_version: int = 0

    oneview_verify_tls: bool = False

    oneview_page_size: int = 256

    oneview_collect_psus: bool = True

    oneview_psu_concurrency: int = 8

    oneview_collect_cpu_threads: bool = True
    oneview_cpu_threads_concurrency: int = 8
    oneview_nic_links_concurrency: int = 8

    ome_ip: str = ""
    ome_username: str = ""
    ome_password: SecretStr = SecretStr("")

    ome_bmc_username: str = ""
    ome_bmc_password: SecretStr = SecretStr("")
    ome_bmc_port: int = 443

    ome_bmc_verify_tls: bool = False

    # The weekly ACI leaf-port job (ADR-0073). Its iDRAC login is its own, never the ome_bmc_* one.
    aci_bcs_url: str = ""
    aci_bcs_accounts: SecretStr = SecretStr("")
    aci_bcs_verify_tls: bool = False
    aci_bcs_ca_bundle: str = ""
    aci_bcs_timeout_seconds: float = Field(default=30.0, gt=0)
    aci_site_fabric_map: str = ""
    aci_exclude_servers: str = ""
    aci_mac_fixups: str = ""
    # A mounted Secret directory, re-read while the job runs; its files win over the variables.
    aci_credentials_dir: str = ""
    aci_idrac_username: str = ""
    aci_idrac_password: SecretStr = SecretStr("")
    aci_idrac_port: int = 443
    aci_idrac_verify_tls: bool = False
    aci_idrac_concurrency: int = Field(default=16, ge=1)
    aci_cached_server_concurrency: int = Field(default=4, ge=1)
    aci_interface_concurrency: int = Field(default=4, ge=1)
    aci_rate_limit_waits_seconds: str = "70,300,600"
    aci_port_error_grace_seconds: float = Field(default=1800.0, ge=0)
    aci_write_attempts: int = Field(default=3, ge=1)
    aci_credential_reload_seconds: float = Field(default=60.0, ge=1)
    aci_max_bad_logins: int = Field(default=3, ge=1)
    # A mounted ConfigMap directory, re-read mid-run (ADR-0073).
    aci_tuning_dir: str = ""
    aci_live_recheck_enabled: bool = False
    aci_live_timeout_seconds: float = Field(default=20.0, gt=0)
    # Least seconds between one BCS account's lookups; the limit is 50 an hour per BCS pod.
    aci_lookup_interval_seconds: float = Field(default=36.0, ge=1)
    aci_mac_cache_days: float = Field(default=90.0, gt=0)
    aci_lookup_budget_seconds: float = Field(default=36000.0, gt=0)

    intersight_ip: str = ""
    intersight_api_key_id: str = ""
    intersight_api_key_pem: SecretStr = SecretStr("")

    intersight_management_modes: str = "Intersight,IntersightStandalone"

    intersight_page_size: int = 1000

    intersight_read_timeout_seconds: float = 60.0

    intersight_run_budget_seconds: float = 1800.0

    collector_connect_timeout_seconds: float = 15.0

    redfish_username: str = ""
    redfish_password: SecretStr = SecretStr("")

    redfish_inventory_file: str = ""
    redfish_credentials_file: str = ""

    redfish_ca_bundle: str = ""
    redfish_tls_min_version: Literal["TLSv1", "TLSv1_1", "TLSv1_2", "TLSv1_3"] = "TLSv1_2"

    redfish_connect_timeout_seconds: float = 10.0
    redfish_read_timeout_seconds: float = 30.0

    redfish_host_budget_seconds: float = 180.0
    redfish_run_budget_seconds: float = 3600.0

    redfish_fleet_concurrency: int = 16

    redfish_pcie_gpu_detection: bool = False
    redfish_pcie_gpu_max_devices: int = 50
    redfish_pcie_gpu_max_gpus: int = 16
    redfish_pcie_gpu_models: str = ""
    redfish_pcie_gpu_concurrency: int = 3

    ucs_central_domain_concurrency: int = 4

    # KubeVirt VMs through kubevirt-redfish (ADR-0058); connect timeout is the factory's.
    kubevirt_url: str = ""
    kubevirt_username: str = ""
    kubevirt_password: SecretStr = SecretStr("")
    kubevirt_verify_tls: bool = True
    kubevirt_ca_bundle: str = ""
    kubevirt_read_timeout_seconds: float = Field(default=35.0, gt=0)
    kubevirt_vm_budget_seconds: float = Field(default=60.0, gt=0)
    kubevirt_run_budget_seconds: float = Field(default=1800.0, gt=0)
    kubevirt_concurrency: int = Field(default=4, ge=1)
    # The cluster the facade serves; must equal that cluster's nodes-status name (ADR-0059).
    kubevirt_cluster_name: str = ""

    collector_name_pattern: str = ""

    # `None` inherits `collector_name_pattern`; an explicit "" opts out of it.
    ucs_central_name_pattern: str | None = None
    intersight_name_pattern: str | None = None
    ome_name_pattern: str | None = None
    oneview_name_pattern: str | None = None
    redfish_name_pattern: str | None = None
    kubevirt_name_pattern: str | None = None

    openshift_cluster_name: str = ""

    openshift_silent_after_seconds: int = 604800

    openshift_silent_check_seconds: int = 900

    openshift_mce_name: str = ""

    openshift_exclude_name_parts: str = "infra,control-plane,master"

    openshift_request_timeout_seconds: float = 30.0

    # Serial fallback for a hostname that no longer uniquely names a server
    # (docs/adr/0035). Empty disables it — the reconcile then behaves exactly
    # as it did before this setting existed.
    openshift_ssh_key_file: str = ""
    openshift_ssh_user: str = "core"
    openshift_ssh_connect_timeout_seconds: float = 10.0
    openshift_ssh_concurrency: int = 10

    # --- AD login (docs/adr/0034) ---
    # Off by default: auto-admin until an operator points this at a real AD.
    auth_enabled: bool = False

    ldap_server: str = ""
    ldap_port: int = 389
    ldap_domain: str = ""
    # Plain LDAP sends the bind password in cleartext; set only against a
    # server that terminates LDAPS on this port.
    ldap_use_ssl: bool = False

    ad_api_url: str = ""
    ad_api_client_id: SecretStr = SecretStr("")
    ad_api_ca_bundle: str = ""
    ad_api_verify_tls: bool = True
    # Per-attempt AD API read/write timeout; connect is `auth_connect_timeout_seconds`
    # (docs/adr/0042). The AD API answers in ~50 ms, so 4 s is generous.
    auth_request_timeout_seconds: float = Field(default=4.0, gt=0)
    auth_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    # Whole seconds: ldap3 packs it with `struct.pack('LL', ...)`, which rejects a float.
    ldap_receive_timeout_seconds: int = Field(default=5, ge=1)
    ad_api_retries: int = Field(default=1, ge=0, le=3)
    auth_login_deadline_seconds: float = Field(default=10.0, gt=0)
    # Recursive group membership cached in Redis, shared by every user; 0 disables.
    auth_group_cache_ttl_seconds: int = Field(default=120, ge=0)

    # Comma-separated `sAMAccountName`/group lists, matched case-insensitively.
    # Admin is checked before viewer, and a user's own list is checked
    # before its group list, so a listed user never costs an AD API call.
    admin_groups: str = ""
    view_groups: str = ""
    admin_users: str = ""
    viewer_users: str = ""
    # Read-only plus the audit trail (docs/adr/0043); checked after admin, before viewer.
    auditor_groups: str = ""
    auditor_users: str = ""
    # Refused at login and on every request even when a list or group above admits them.
    blocked_users: str = ""

    # A live-mounted file (ConfigMap volume, not envFrom) holding the same
    # CSV list, re-read on every login instead of once at startup — see
    # deploy/README.md "Configuration notes". Blank falls back to the field above.
    admin_groups_file: str = ""
    view_groups_file: str = ""
    admin_users_file: str = ""
    viewer_users_file: str = ""
    auditor_groups_file: str = ""
    auditor_users_file: str = ""
    blocked_users_file: str = ""

    session_secret: str = _INSECURE_DEV_SESSION_SECRET
    session_ttl_seconds: int = 28_800

    # Failed logins per username before `POST /auth/login` answers 429 (docs/adr/0039); 0 disables.
    login_max_failures: int = Field(default=5, ge=0)
    login_lockout_seconds: int = Field(default=900, gt=0)

    # A machine caller (e.g. the BMH generator) sends `Authorization: Bearer
    # <token>` instead of logging in. Blank disables that token. Viewer reads everything but the
    # audit trail; auditor is read-only plus the audit trail (docs/adr/0043).
    api_token_admin: SecretStr = SecretStr("")
    api_token_viewer: SecretStr = SecretStr("")
    api_token_auditor: SecretStr = SecretStr("")
    personal_token_ttl_days: int = Field(default=90, ge=1, le=365)

    @field_validator("audit_retention_days")
    @classmethod
    def _audit_retention_days_is_zero_or_a_week_plus(cls, value: int) -> int:
        """
        Reject a retention shorter than a week; 0 means keep forever.

        Args:
            value (int): The configured number of days.

        Returns:
            int: The same value.

        Raises:
            ValueError: If it is negative or 1-6.
        """
        if value != 0 and value < 7:
            raise ValueError("audit_retention_days must be 0 (keep forever) or at least 7")
        return value

    @field_validator("audit_retention_batch_size")
    @classmethod
    def _audit_retention_batch_size_in_range(cls, value: int) -> int:
        """
        Keep the delete batch between 100 and 50000 events.

        Args:
            value (int): The configured batch size.

        Returns:
            int: The same value.

        Raises:
            ValueError: If it is outside 100..50000.
        """
        if not 100 <= value <= 50000:
            raise ValueError("audit_retention_batch_size must be between 100 and 50000")
        return value

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _refuse_the_dev_cursor_secret_in_production(self) -> Settings:
        """
        Refuse the committed dev cursor secret, or a blank one, in production.

        Why this fails startup rather than warning: deploy/README.md,
        "Configuration notes".

        Returns:
            Settings: `self`, unchanged, once the check passes.

        Raises:
            ValueError: If `environment` is `"production"` and
                `cursor_secret` is still the committed insecure default,
                or blank.
        """
        if self.environment != "production":
            return self
        if not self.cursor_secret.strip():
            # An empty `secretKeyRef` value still counts as "set" to
            # pydantic-settings — a different mistake from never setting
            # it, and one that must fail the same way.
            raise ValueError(
                "INVENTORY_CURSOR_SECRET is blank with INVENTORY_ENVIRONMENT=production. "
                "Set INVENTORY_CURSOR_SECRET to a real, deployment-specific secret — "
                "see deploy/helm/server-scan's cursorSecret value."
            )
        if self.cursor_secret == _INSECURE_DEV_CURSOR_SECRET:
            raise ValueError(
                "INVENTORY_CURSOR_SECRET is still the committed dev default "
                f"({_INSECURE_DEV_CURSOR_SECRET!r}) with INVENTORY_ENVIRONMENT=production. "
                "Set INVENTORY_CURSOR_SECRET to a real, deployment-specific secret — "
                "see deploy/helm/server-scan's cursorSecret value."
            )
        if self.auth_enabled and self.session_secret == _INSECURE_DEV_SESSION_SECRET:
            raise ValueError(
                "INVENTORY_SESSION_SECRET is still the committed dev default "
                f"({_INSECURE_DEV_SESSION_SECRET!r}) with INVENTORY_ENVIRONMENT=production "
                "and INVENTORY_AUTH_ENABLED=true. Set INVENTORY_SESSION_SECRET to a real, "
                "deployment-specific secret — see deploy/helm/server-scan's "
                "auth.sessionSecret value."
            )
        return self

    @model_validator(mode="after")
    def _api_tokens_must_differ(self) -> Settings:
        """
        Refuse two roles sharing one bearer token.

        Returns:
            Settings: `self`, unchanged, once the check passes.

        Raises:
            ValueError: Two non-blank `INVENTORY_API_TOKEN_*` values are equal, which would
                silently grant the first-checked (more privileged) role to both holders.
        """
        tokens = {
            "ADMIN": self.api_token_admin.get_secret_value(),
            "VIEWER": self.api_token_viewer.get_secret_value(),
            "AUDITOR": self.api_token_auditor.get_secret_value(),
        }
        seen: dict[str, str] = {}
        for role, value in tokens.items():
            if not value:
                continue
            if value in seen:
                raise ValueError(
                    f"INVENTORY_API_TOKEN_{seen[value]} and INVENTORY_API_TOKEN_{role} are the "
                    "same value; every role needs its own token."
                )
            seen[value] = role
        return self

    @model_validator(mode="after")
    def _require_ad_config_when_auth_enabled(self) -> Settings:
        """
        Fail fast if `auth_enabled` is set without the AD/LDAP config it needs.

        Returns:
            Settings: `self`, unchanged, once the check passes.

        Raises:
            ValueError: `auth_enabled` is true but `ldap_server`, `ldap_domain`,
                `ad_api_url` or `ad_api_client_id` is blank.
        """
        if not self.auth_enabled:
            return self
        missing = [
            name
            for name, value in (
                ("INVENTORY_LDAP_SERVER", self.ldap_server),
                ("INVENTORY_LDAP_DOMAIN", self.ldap_domain),
                ("INVENTORY_AD_API_URL", self.ad_api_url),
                ("INVENTORY_AD_API_CLIENT_ID", self.ad_api_client_id.get_secret_value()),
            )
            if not value.strip()
        ]
        if missing:
            raise ValueError(
                "INVENTORY_AUTH_ENABLED=true requires "
                f"{', '.join(missing)} to be set. See .env.example."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """
    Return the cached `Settings` singleton, constructing it on first call.

    Tests can call `get_settings.cache_clear()` after
    `monkeypatch.setenv(...)` to pick up overrides.

    Returns:
        Settings: The process-wide settings instance.
    """
    return Settings()
