"""`tools.collect_aci` config: a missing or malformed setting is a ConfigError (ADR-0073)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr
from tools.collect_aci import ConfigError, build_config, parse_fixups

from app.config.settings import Settings

pytestmark = pytest.mark.unit

_GOOD: dict[str, Any] = {
    "aci_bcs_url": "https://bcs.example.internal",
    "aci_bcs_accounts": "svc-a:pw-a",
    "aci_site_fabric_map": "TLV=Fabric-TLV, Bat=Fabric-BAT",
    "aci_idrac_username": "root",
    "aci_idrac_password": "calvin",
}


def _settings(**overrides: Any) -> Settings:
    """Explicit values only, so a developer's `.env` never decides the outcome."""
    return Settings(_env_file=None, **{**_GOOD, **overrides})


@pytest.mark.parametrize(
    ("field", "variable"),
    [
        ("aci_bcs_url", "INVENTORY_ACI_BCS_URL"),
        ("aci_bcs_accounts", "INVENTORY_ACI_BCS_ACCOUNTS"),
        ("aci_site_fabric_map", "INVENTORY_ACI_SITE_FABRIC_MAP"),
        ("aci_idrac_username", "INVENTORY_ACI_IDRAC_USERNAME"),
        ("aci_idrac_password", "INVENTORY_ACI_IDRAC_PASSWORD"),
    ],
)
def test_a_missing_setting_is_named(field: str, variable: str) -> None:
    with pytest.raises(ConfigError, match=variable):
        build_config(_settings(**{field: "  "}), dry_run=False)


def test_every_missing_setting_is_named_at_once() -> None:
    settings = Settings(_env_file=None)
    with pytest.raises(ConfigError) as excinfo:
        build_config(settings, dry_run=False)
    message = str(excinfo.value)
    for variable in (
        "INVENTORY_ACI_BCS_URL",
        "INVENTORY_ACI_BCS_ACCOUNTS",
        "INVENTORY_ACI_SITE_FABRIC_MAP",
        "INVENTORY_ACI_IDRAC_USERNAME",
        "INVENTORY_ACI_IDRAC_PASSWORD",
    ):
        assert variable in message


@pytest.mark.parametrize("raw", ["sitea", "tlv=", "=Fabric-TLV", "tlv=Fabric-TLV,bat"])
def test_a_malformed_site_fabric_map_is_a_config_error(raw: str) -> None:
    with pytest.raises(ConfigError, match="INVENTORY_ACI_SITE_FABRIC_MAP"):
        build_config(_settings(aci_site_fabric_map=raw), dry_run=False)


@pytest.mark.parametrize("raw", ["{not json", '["38:aa:09:dc:1b:aa"]', '{"38:aa:09:dc:1b:": 5}'])
def test_malformed_fixups_are_a_config_error(raw: str) -> None:
    with pytest.raises(ConfigError, match="INVENTORY_ACI_MAC_FIXUPS"):
        parse_fixups(raw)


def test_malformed_fixups_fail_the_whole_config() -> None:
    with pytest.raises(ConfigError, match="INVENTORY_ACI_MAC_FIXUPS"):
        build_config(_settings(aci_mac_fixups="{broken"), dry_run=False)


def test_empty_fixups_are_none() -> None:
    assert parse_fixups("") == {}
    assert parse_fixups("   ") == {}


def test_fixups_are_normalized_on_both_sides() -> None:
    assert parse_fixups('{"38-AA-09-DC-1B-": "38-AA-09-DC-1B-AA"}') == {
        "38:aa:09:dc:1b:": "38:aa:09:dc:1b:aa"
    }


def test_a_good_config_parses() -> None:
    config = build_config(
        _settings(
            aci_exclude_servers=" Lab-Box-01 , ,-TEST-",
            aci_mac_fixups='{"38-AA-09-DC-1B-AA": "38-AA-09-DC-1B-AB"}',
            aci_idrac_concurrency=4,
            aci_interface_cache_days=2.5,
            aci_lookup_budget_seconds=60.0,
        ),
        dry_run=True,
    )
    assert dict(config.site_fabric) == {"tlv": "Fabric-TLV", "bat": "Fabric-BAT"}
    assert config.exclude == ["lab-box-01", "-test-"]
    assert dict(config.mac_fixups) == {"38:aa:09:dc:1b:aa": "38:aa:09:dc:1b:ab"}
    assert config.idrac_concurrency == 4
    assert config.interface_max_age.total_seconds() == 2.5 * 86400
    assert config.lookup_budget_seconds == 60.0
    assert config.dry_run is True


def test_a_minimal_config_takes_the_defaults() -> None:
    config = build_config(_settings(), dry_run=False)
    assert config.exclude == []
    assert dict(config.mac_fixups) == {}
    assert config.interface_max_age.days == 1
    assert config.mac_max_age.days == 90
    assert config.dry_run is False


@pytest.mark.parametrize("url", ["http://bcs.example", "bcs.example", "ftp://bcs.example"])
def test_a_bcs_url_that_is_not_https_is_a_config_error(url: str) -> None:
    with pytest.raises(ConfigError, match="https"):
        build_config(_settings(aci_bcs_url=url), dry_run=False)


def test_the_openmanage_idrac_login_is_never_used() -> None:
    settings = _settings(aci_idrac_username="", aci_idrac_password="")
    settings.ome_bmc_username, settings.ome_bmc_password = "root", SecretStr("calvin")

    with pytest.raises(ConfigError, match="INVENTORY_ACI_IDRAC_USERNAME"):
        build_config(settings, dry_run=False)
