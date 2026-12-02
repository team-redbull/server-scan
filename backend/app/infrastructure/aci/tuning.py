"""The ACI job's knobs, re-read from a mounted ConfigMap while it runs (ADR-0073).

A mounted ConfigMap's files change inside a running pod (its environment never does), so
`oc edit configmap <release>-aci-tuning` reaches a job that is already running. Each getter
reads its file on every call; a missing, empty or out-of-range value keeps the last good one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import structlog

logger = structlog.get_logger(__name__)

MAX_CACHED_SERVER_CONCURRENCY = 32


@dataclass(frozen=True, slots=True)
class _Knob[T]:
    """
    One tunable value.

    Attributes:
        key (str): The file and variable name.
        default (str): The built-in value.
        parse (Callable[[str], T]): Text to value; raises ValueError when malformed.
        valid (Callable[[T], bool]): Whether the parsed value is in range.
    """

    key: str
    default: str
    parse: Callable[[str], T]
    valid: Callable[[T], bool]


def _waits(raw: str) -> tuple[int, ...]:
    """
    Parse `70,300,600`.

    Args:
        raw (str): Comma-separated seconds.

    Returns:
        tuple[int, ...]: The waits, in order.
    """
    return tuple(int(part) for part in raw.split(",") if part.strip())


def _between[N: (int, float)](low: N, high: N) -> Callable[[N], bool]:
    """
    A range check.

    Args:
        low (N): The least allowed.
        high (N): The most allowed.

    Returns:
        Callable[[N], bool]: Whether a parsed number is inside the range.
    """
    return lambda value: low <= value <= high


_CACHED = _Knob(
    "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY", "4", int, _between(1, MAX_CACHED_SERVER_CONCURRENCY)
)
_INTERFACES = _Knob("INVENTORY_ACI_INTERFACE_CONCURRENCY", "4", int, _between(1, 16))
_WAITS = _Knob(
    "INVENTORY_ACI_RATE_LIMIT_WAITS_SECONDS",
    "70,300,600",
    _waits,
    lambda v: bool(v) and all(1 <= s <= 3600 for s in v),
)
_GRACE = _Knob("INVENTORY_ACI_PORT_ERROR_GRACE_SECONDS", "1800", float, _between(0.0, 86400.0))
_ATTEMPTS = _Knob("INVENTORY_ACI_WRITE_ATTEMPTS", "3", int, _between(1, 10))
_RELOAD = _Knob("INVENTORY_ACI_CREDENTIAL_RELOAD_SECONDS", "60", float, _between(1.0, 3600.0))
_LOGINS = _Knob("INVENTORY_ACI_MAX_BAD_LOGINS", "3", int, _between(1, 10))
_TIMEOUT = _Knob("INVENTORY_ACI_BCS_TIMEOUT_SECONDS", "30", float, _between(1.0, 600.0))


class AciTuning:
    """The job's live-editable values: built-in default, then the environment, then the file."""

    def __init__(self, directory: str = "", env: Mapping[str, str] | None = None) -> None:
        """
        Remember where to read and the environment's values.

        Args:
            directory (str): The mounted ConfigMap directory, or "" for the defaults only.
            env (Mapping[str, str] | None): Variable name -> value from the settings.
        """
        self._directory = Path(directory) if directory else None
        self._env = dict(env or {})
        self._last: dict[str, object] = {}
        self._warned: set[tuple[str, str]] = set()

    def _get[T](self, knob: _Knob[T]) -> T:
        """
        The newest good value of one knob.

        Args:
            knob (_Knob[T]): Which value.

        Returns:
            T: The file's value, else the last good one, else the environment's, else the default.
        """
        if knob.key not in self._last:
            self._last[knob.key] = self._parsed(knob, self._env.get(knob.key, ""))
        last: T = self._last[knob.key]  # ty: ignore[invalid-assignment]
        if self._directory is None:
            return last
        try:
            raw = (self._directory / knob.key).read_bytes().decode()
        except (OSError, UnicodeError):
            return last
        if not raw.strip():
            return last
        value = self._check(knob, raw)
        if value is None:
            if (knob.key, raw) not in self._warned:
                self._warned.add((knob.key, raw))
                logger.warning("aci.tuning_invalid", key=knob.key, value=raw.strip(), keeping=last)
            return last
        if value != last:
            logger.info("aci.tuning_changed", key=knob.key, old=last, new=value)
            self._last[knob.key] = value
        return value

    @staticmethod
    def _check[T](knob: _Knob[T], raw: str) -> T | None:
        """
        Parse and range-check one raw value.

        Args:
            knob (_Knob[T]): Which value.
            raw (str): The text.

        Returns:
            T | None: The value, or None when it is malformed or out of range.
        """
        try:
            value = knob.parse(raw.strip())
        except ValueError:
            return None
        return value if knob.valid(value) else None

    def _parsed[T](self, knob: _Knob[T], raw: str) -> T:
        """
        The environment's value, falling back to the built-in default when it is bad.

        Args:
            knob (_Knob[T]): Which value.
            raw (str): The environment's text, "" when unset.

        Returns:
            T: A valid value.
        """
        value = self._check(knob, raw) if raw.strip() else None
        return value if value is not None else knob.parse(knob.default)

    def cached_server_concurrency(self) -> int:
        """
        Servers answered from the cache finished at once.

        Returns:
            int: 1 to 32.
        """
        return self._get(_CACHED)

    def interface_concurrency(self) -> int:
        """
        Interface reads in flight at once.

        Returns:
            int: 1 to 16.
        """
        return self._get(_INTERFACES)

    def rate_limit_waits(self) -> tuple[int, ...]:
        """
        Seconds to wait after each rate limit on every account; the last repeats.

        Returns:
            tuple[int, ...]: At least one wait.
        """
        return self._get(_WAITS)

    def port_error_grace_seconds(self) -> float:
        """
        Extra seconds past the lookup budget that port reads may run.

        Returns:
            float: 0 to a day.
        """
        return self._get(_GRACE)

    def write_attempts(self) -> int:
        """
        Write tries on a revision conflict.

        Returns:
            int: 1 to 10.
        """
        return self._get(_ATTEMPTS)

    def credential_reload_seconds(self) -> float:
        """
        Longest between two credential re-reads while the job waits.

        Returns:
            float: 1 to 3600.
        """
        return self._get(_RELOAD)

    def max_bad_logins(self) -> int:
        """
        Failed BCS logins before an account is dropped.

        Returns:
            int: 1 to 10.
        """
        return self._get(_LOGINS)

    def bcs_timeout_seconds(self) -> float:
        """
        Per-request BCS timeout.

        Returns:
            float: 1 to 600.
        """
        return self._get(_TIMEOUT)
