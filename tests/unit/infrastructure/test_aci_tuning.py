"""The mounted tuning files that set the ACI job's knobs while it runs."""

from pathlib import Path

import pytest

from app.infrastructure.aci.tuning import AciTuning


def test_the_built_in_defaults_apply_without_a_directory() -> None:
    tuning = AciTuning()
    assert tuning.cached_server_concurrency() == 4
    assert tuning.interface_concurrency() == 4
    assert tuning.rate_limit_waits() == (70, 300, 600)
    assert tuning.port_error_grace_seconds() == 1800
    assert tuning.write_attempts() == 3
    assert tuning.credential_reload_seconds() == 60
    assert tuning.max_bad_logins() == 3
    assert tuning.bcs_timeout_seconds() == 30


def test_the_environment_beats_the_default_and_a_bad_one_falls_back() -> None:
    tuning = AciTuning(
        env={"INVENTORY_ACI_WRITE_ATTEMPTS": "5", "INVENTORY_ACI_MAX_BAD_LOGINS": "nope"}
    )
    assert tuning.write_attempts() == 5
    assert tuning.max_bad_logins() == 3


def test_a_changed_file_is_picked_up_mid_run(tmp_path: Path) -> None:
    tuning = AciTuning(str(tmp_path), {"INVENTORY_ACI_CACHED_SERVER_CONCURRENCY": "4"})
    assert tuning.cached_server_concurrency() == 4
    (tmp_path / "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY").write_text("8\n")
    assert tuning.cached_server_concurrency() == 8
    (tmp_path / "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY").write_text("2")
    assert tuning.cached_server_concurrency() == 2


@pytest.mark.parametrize(
    ("key", "good", "bad"),
    [
        ("INVENTORY_ACI_CACHED_SERVER_CONCURRENCY", "6", ["lots", "0", "-3", "33"]),
        ("INVENTORY_ACI_INTERFACE_CONCURRENCY", "6", ["0", "17", "x"]),
        ("INVENTORY_ACI_RATE_LIMIT_WAITS_SECONDS", "10,20", ["", ",", "0,5", "a,b", "9999"]),
        ("INVENTORY_ACI_WRITE_ATTEMPTS", "6", ["0", "11"]),
        ("INVENTORY_ACI_MAX_BAD_LOGINS", "6", ["0", "11"]),
        ("INVENTORY_ACI_BCS_TIMEOUT_SECONDS", "45", ["0", "601", "fast"]),
        ("INVENTORY_ACI_CREDENTIAL_RELOAD_SECONDS", "30", ["0", "9999"]),
        ("INVENTORY_ACI_PORT_ERROR_GRACE_SECONDS", "60", ["-1", "999999"]),
    ],
)
def test_an_out_of_range_or_malformed_value_keeps_the_last_good_one(
    tmp_path: Path, key: str, good: str, bad: list[str]
) -> None:
    tuning = AciTuning(str(tmp_path))
    getters = {
        "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY": tuning.cached_server_concurrency,
        "INVENTORY_ACI_INTERFACE_CONCURRENCY": tuning.interface_concurrency,
        "INVENTORY_ACI_RATE_LIMIT_WAITS_SECONDS": tuning.rate_limit_waits,
        "INVENTORY_ACI_WRITE_ATTEMPTS": tuning.write_attempts,
        "INVENTORY_ACI_MAX_BAD_LOGINS": tuning.max_bad_logins,
        "INVENTORY_ACI_BCS_TIMEOUT_SECONDS": tuning.bcs_timeout_seconds,
        "INVENTORY_ACI_CREDENTIAL_RELOAD_SECONDS": tuning.credential_reload_seconds,
        "INVENTORY_ACI_PORT_ERROR_GRACE_SECONDS": tuning.port_error_grace_seconds,
    }
    get = getters[key]
    (tmp_path / key).write_text(good)
    kept = get()
    for value in bad:
        (tmp_path / key).write_text(value)
        assert get() == kept
