"""The mounted tuning file that sets the cached-server width while the job runs."""

from pathlib import Path

from app.application.services.aci_setup import CACHED_CONCURRENCY, cached_concurrency
from app.config.settings import Settings


def _settings(directory: Path, default: int = 4) -> Settings:
    return Settings(
        aci_tuning_dir=str(directory), aci_cached_server_concurrency=default, _env_file=None
    )


def test_the_default_applies_until_a_file_says_otherwise(tmp_path: Path) -> None:
    assert cached_concurrency(_settings(tmp_path))() == 4


def test_a_changed_file_is_picked_up_mid_run(tmp_path: Path) -> None:
    current = cached_concurrency(_settings(tmp_path))
    (tmp_path / CACHED_CONCURRENCY).write_text("8\n")
    assert current() == 8
    (tmp_path / CACHED_CONCURRENCY).write_text("2")
    assert current() == 2


def test_a_malformed_or_zero_value_keeps_the_last_good_one(tmp_path: Path) -> None:
    current = cached_concurrency(_settings(tmp_path))
    (tmp_path / CACHED_CONCURRENCY).write_text("6")
    assert current() == 6
    for bad in ("lots", "0", "-3"):
        (tmp_path / CACHED_CONCURRENCY).write_text(bad)
        assert current() == 6
