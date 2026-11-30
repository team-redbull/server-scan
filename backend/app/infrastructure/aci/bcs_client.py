"""Client for the BCS backend that fronts the ACI controllers (ADR-0073).

`/leaf_port_by_mac` is rate-limited per username (10/min, 50/h, per backend pod), so each account
keeps its own JWT, pacing interval and cooldown; a 429 rotates to the next ready account.
`/interface_info` is not limited. A token expiry is a 401 with `Error decoding token`; it is
recognized by that body whatever the status code, and the account logs in again once.
"""

from __future__ import annotations

import asyncio
import json
import re
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

from app.domain.services.aci import (
    INTERFACE_KEYS,
    InterfaceInfo,
    InterfaceKind,
    LeafPort,
    LookupKind,
    is_interface_data,
)

logger = structlog.get_logger(__name__)

_LOGIN = "/Login/getAuth"
_LEAF_PORT = "/leaf_port_by_mac"
_INTERFACE = "/interface_info"
_MAX_BODY_BYTES = 1024 * 1024
_MAX_NAME = 500
_PORT = re.compile(r"^(eth(ernet)?)?\d+(/\d+){1,2}$", re.IGNORECASE)
_TOKEN_ERROR = "error decoding token"  # noqa: S105 - a response body marker, not a secret


class BcsConfigError(ValueError):
    """`INVENTORY_ACI_BCS_ACCOUNTS` or the BCS URL cannot be used."""


class BcsLoginError(Exception):
    """No configured account could log in."""


class _NoTokenError(Exception):
    """This account has no token and could not get one."""


@dataclass(frozen=True, slots=True)
class Pacing:
    """
    Per-account timing for the rate-limited lookup.

    Attributes:
        start (float): Seconds between calls on a fresh account.
        floor (float): The shortest interval success may shrink it to.
        ceiling (float): The longest interval a 429 may grow it to.
        growth (float): Interval multiplier on a 429.
        shrink (float): Interval multiplier on a success.
        cooldown (float): Seconds an account rests after a 429.
    """

    start: float = 20.0
    floor: float = 15.0
    ceiling: float = 90.0
    growth: float = 1.6
    shrink: float = 0.95
    cooldown: float = 70.0


@dataclass(slots=True)
class _Account:
    """
    One BCS login and its own pacing state.

    Attributes:
        username (str): The login.
        password (str): Its password.
        interval (float): Seconds between this account's lookups.
        last_call (float | None): Monotonic time of its last lookup.
        cooldown_until (float): Monotonic time before which it must not be used.
        token (str | None): Its JWT.
        disabled (bool): True after a rejected login; skipped for the rest of the run.
    """

    username: str
    password: str = field(repr=False)
    interval: float = 20.0
    last_call: float | None = None
    cooldown_until: float = 0.0
    token: str | None = field(default=None, repr=False)
    disabled: bool = False

    def ready_at(self) -> float:
        """
        When this account may make its next rate-limited call.

        Returns:
            float: A monotonic time.
        """
        paced = self.last_call + self.interval if self.last_call is not None else 0.0
        return max(paced, self.cooldown_until)


def parse_accounts(raw: str) -> list[tuple[str, str]]:
    """
    Read `INVENTORY_ACI_BCS_ACCOUNTS`.

    Args:
        raw (str): `user1:pass1,user2:pass2`, or a JSON list `[{"u": ..., "p": ...}]` when a
            password holds `,` or `:`.

    Returns:
        list[tuple[str, str]]: (username, password) pairs, in order.

    Raises:
        BcsConfigError: On an empty value or an entry with no username or password.
    """
    text = raw.strip()
    pairs: list[tuple[str, str]] = []
    if text.startswith("["):
        try:
            entries = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BcsConfigError(
                f"INVENTORY_ACI_BCS_ACCOUNTS is not valid JSON: {exc.msg}"
            ) from exc
        pairs.extend(
            (str(entry.get("u") or ""), str(entry.get("p") or ""))
            for entry in (entries if isinstance(entries, list) else [])
            if isinstance(entry, dict)
        )
    else:
        for entry in text.split(","):
            if entry.strip():
                user, _, password = entry.strip().partition(":")
                pairs.append((user.strip(), password))
    if not pairs or any(not user or not password for user, password in pairs):
        raise BcsConfigError(
            "INVENTORY_ACI_BCS_ACCOUNTS needs at least one user:password (or a JSON list of "
            '{"u": ..., "p": ...}), each with both parts.'
        )
    return pairs


@dataclass(frozen=True, slots=True)
class _Reply:
    """
    One BCS response, read with a size cap.

    Attributes:
        status_code (int): The HTTP status.
        text (str): The body as text ("" when it was too large).
        too_large (bool): The body exceeded `_MAX_BODY_BYTES` and was not read.
    """

    status_code: int
    text: str
    too_large: bool = False

    def json(self) -> Any:
        """
        Decode the body as JSON.

        Returns:
            Any: The decoded body, or None when it is not JSON.
        """
        try:
            return json.loads(self.text)
        except ValueError:
            return None

    @property
    def token_error(self) -> bool:
        """
        Whether this is the BCS expired-token answer (a 429 never is).

        Returns:
            bool: True for a 401, or any body carrying `Error decoding token`.
        """
        if self.status_code == 429:
            return False
        return self.status_code == 401 or _TOKEN_ERROR in self.text.lower()

    def describe(self) -> str:
        """
        A fixed sentence for an unusable answer; the body is never stored or shown.

        Returns:
            str: e.g. `unrecognized BCS answer (HTTP 502)`.
        """
        if self.too_large:
            return f"BCS answer too large (HTTP {self.status_code})"
        return f"unrecognized BCS answer (HTTP {self.status_code})"


def build_verify(*, verify_tls: bool, ca_bundle: str) -> ssl.SSLContext | bool:
    """
    The TLS setting for BCS.

    Args:
        verify_tls (bool): False skips certificate verification (BCS is self-signed by default).
        ca_bundle (str): A PEM file trusted in addition to the system store, or "".

    Returns:
        ssl.SSLContext | bool: A verifying context, or False.
    """
    if not verify_tls:
        return False
    context = ssl.create_default_context()
    if ca_bundle:
        context.load_verify_locations(cafile=ca_bundle)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class BcsClient:
    """Paced, multi-account access to the two BCS endpoints this job reads."""

    def __init__(
        self,
        *,
        base_url: str,
        accounts: list[tuple[str, str]],
        verify_tls: bool,
        timeout_seconds: float,
        ca_bundle: str = "",
        pacing: Pacing | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """
        Build the client. No I/O happens here.

        Args:
            base_url (str): The BCS origin.
            accounts (list[tuple[str, str]]): (username, password) pairs, at least one.
            verify_tls (bool): Verify the certificate.
            timeout_seconds (float): Per-request timeout.
            ca_bundle (str): A PEM file to trust when verifying (BCS is self-signed), or "".
            pacing (Pacing | None): Rate-limit timing; the defaults are what the estate tolerates.
            transport (httpx.AsyncBaseTransport | None): A test seam.
            clock (Callable[[], float]): Monotonic clock, a test seam.
            sleep (Callable[[float], Awaitable[None]]): Sleep, a test seam.

        Raises:
            BcsConfigError: With no URL or no account.
        """
        if not base_url.strip():
            raise BcsConfigError("INVENTORY_ACI_BCS_URL is empty.")
        if not accounts:
            raise BcsConfigError("INVENTORY_ACI_BCS_ACCOUNTS is empty.")
        self._pacing = pacing or Pacing()
        self._accounts = [
            _Account(username=user, password=password, interval=self._pacing.start)
            for user, password in accounts
        ]
        self._clock = clock
        self._sleep = sleep
        if not verify_tls:
            logger.warning("aci.bcs_tls_unverified", reason="INVENTORY_ACI_BCS_VERIFY_TLS is off")
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            verify=build_verify(verify_tls=verify_tls, ca_bundle=ca_bundle),
            timeout=timeout_seconds,
            transport=transport,
            follow_redirects=False,
        )
        self.lookups = 0
        self.rate_limited = 0

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def _send(self, method: str, path: str, **kwargs: Any) -> _Reply:
        """
        One request, reading at most `_MAX_BODY_BYTES` of the body.

        Args:
            method (str): The HTTP method.
            path (str): The endpoint.
            **kwargs (Any): Passed to httpx (`json`, `params`, `headers`).

        Returns:
            _Reply: The status and the capped body.
        """
        started = self._clock()
        async with self._http.stream(method, path, **kwargs) as response:
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > _MAX_BODY_BYTES:
                    logger.warning("aci.bcs_body_too_large", path=path, status=response.status_code)
                    return _Reply(response.status_code, "", too_large=True)
                chunks.append(chunk)
        logger.debug(
            "aci.bcs_request",
            method=method,
            path=path,
            status=response.status_code,
            bytes=size,
            ms=round((self._clock() - started) * 1000),
        )
        return _Reply(response.status_code, b"".join(chunks).decode("utf-8", "replace"))

    async def _login(self, account: _Account) -> bool:
        """
        Log one account in; only a rejected credential disables it for the run.

        Args:
            account (_Account): The account.

        Returns:
            bool: False when BCS rejected it (`answer` is `"false"`) or could not answer.
        """
        try:
            reply = await self._send(
                "POST",
                _LOGIN,
                json={"username": account.username, "password": account.password},
            )
        except httpx.HTTPError as exc:
            logger.warning("aci.bcs_login_failed", user=account.username, error=type(exc).__name__)
            return False
        body = reply.json() if reply.status_code == 200 else None
        answer = body.get("answer") if isinstance(body, dict) else None
        if reply.status_code != 200 or not isinstance(answer, str):
            logger.warning("aci.bcs_login_failed", user=account.username, status=reply.status_code)
            return False
        if not answer or answer.lower() == "false":
            logger.error("aci.bcs_login_rejected", user=account.username)
            account.disabled = True
            return False
        account.token = answer
        logger.info("aci.bcs_login_ok", user=account.username)
        return True

    async def login(self) -> None:
        """
        Log every account in; the run needs at least one.

        Raises:
            BcsLoginError: When none could.
        """
        results = [await self._login(account) for account in self._accounts]
        if not any(results):
            raise BcsLoginError("no INVENTORY_ACI_BCS_ACCOUNTS account could log in to BCS")

    async def _get(self, account: _Account, path: str, params: dict[str, str]) -> _Reply:
        """
        One authenticated GET, logging in again once on a token error.

        Args:
            account (_Account): The account to call as.
            path (str): The endpoint.
            params (dict[str, str]): Query parameters.

        Returns:
            _Reply: The reply; still a token error when the re-login did not help.

        Raises:
            _NoTokenError: When the account cannot log in.
        """
        if account.token is None and not await self._login(account):
            raise _NoTokenError(account.username)
        reply = await self._send(
            "GET", path, params=params, headers={"Authorization": f"Bearer {account.token}"}
        )
        if not reply.token_error:
            return reply
        logger.info("aci.bcs_token_expired", user=account.username)
        if not await self._login(account):
            return reply
        return await self._send(
            "GET", path, params=params, headers={"Authorization": f"Bearer {account.token}"}
        )

    def _usable(self) -> list[_Account]:
        """
        The accounts not disabled by a rejected login.

        Returns:
            list[_Account]: In configured order.
        """
        return [account for account in self._accounts if not account.disabled]

    async def leaf_port(self, fabric: str, mac: str) -> LeafPort:
        """
        Resolve one switch-port MAC to its leaf and port, paced and rotated across accounts.

        Args:
            fabric (str): The ACI fabric name.
            mac (str): The MAC, colon-separated.

        Returns:
            LeafPort: RESOLVED, MISS (the fabric's own answer), or SKIPPED (never cached).
        """
        params = {"fabric_name": fabric, "mac": mac}
        tried: set[str] = set()
        while True:
            candidates = [a for a in self._usable() if a.username not in tried]
            if not candidates:
                reason = "every BCS account was rate-limited" if tried else "no usable BCS account"
                return LeafPort(LookupKind.SKIPPED, detail=reason)
            account = min(candidates, key=lambda a: a.ready_at())
            wait = account.ready_at() - self._clock()
            if wait > 0:
                await self._sleep(wait)
            account.last_call = self._clock()
            self.lookups += 1
            try:
                reply = await self._get(account, _LEAF_PORT, params)
            except _NoTokenError:
                tried.add(account.username)
                continue
            except httpx.HTTPError as exc:
                return LeafPort(
                    LookupKind.SKIPPED, detail=f"BCS request failed ({type(exc).__name__})"
                )
            if reply.status_code == 429:
                self.rate_limited += 1
                account.cooldown_until = self._clock() + self._pacing.cooldown
                account.interval = min(account.interval * self._pacing.growth, self._pacing.ceiling)
                logger.warning(
                    "aci.bcs_rate_limited",
                    user=account.username,
                    interval_seconds=round(account.interval, 1),
                    cooldown_seconds=self._pacing.cooldown,
                )
                tried.add(account.username)
                continue
            account.interval = max(account.interval * self._pacing.shrink, self._pacing.floor)
            return self._leaf_port_result(reply)

    @staticmethod
    def _leaf_port_result(reply: _Reply) -> LeafPort:
        """
        Read a `/leaf_port_by_mac` answer.

        Args:
            reply (_Reply): A non-429 reply.

        Returns:
            LeafPort: RESOLVED with leaf/port, MISS with the fabric's error, else SKIPPED.
        """
        if reply.token_error:
            return LeafPort(LookupKind.SKIPPED, detail="BCS kept refusing the token")
        body = reply.json()
        if reply.status_code == 200 and isinstance(body, dict):
            leaf, port = body.get("leaf"), body.get("port")
            if isinstance(leaf, str) and leaf and isinstance(port, str) and _PORT.match(port):
                return LeafPort(LookupKind.RESOLVED, leaf=leaf[:_MAX_NAME], port=port)
            if isinstance(body.get("error"), str):
                return LeafPort(LookupKind.MISS, detail=body["error"][:_MAX_NAME])
        logger.debug("aci.bcs_unrecognized", status=reply.status_code, body=reply.text[:200])
        return LeafPort(LookupKind.SKIPPED, detail=reply.describe())

    async def interface_info(self, fabric: str, leaf_dn: str, interface: str) -> InterfaceInfo:
        """
        Read one leaf port's AEP, policy, bindings, optic and neighbours (not rate-limited).

        Args:
            fabric (str): The ACI fabric name.
            leaf_dn (str): `topology/pod-<N>/node-<id>`.
            interface (str): `36`, or a breakout `1/5/4`.

        Returns:
            InterfaceInfo: OK with data, ERROR with the fabric's text, or FAILED (never cached).
        """
        usable = self._usable()
        if not usable:
            return InterfaceInfo(InterfaceKind.FAILED, {}, "no usable BCS account")
        params = {"fabric_name": fabric, "leaf_dn": leaf_dn, "interface": interface}
        try:
            reply = await self._get(usable[0], _INTERFACE, params)
        except _NoTokenError:
            return InterfaceInfo(InterfaceKind.FAILED, {}, "the BCS account could not log in")
        except httpx.HTTPError as exc:
            return InterfaceInfo(
                InterfaceKind.FAILED, {}, f"BCS request failed ({type(exc).__name__})"
            )
        if reply.token_error:
            return InterfaceInfo(InterfaceKind.FAILED, {}, "BCS kept refusing the token")
        body = reply.json()
        if reply.status_code == 200 and is_interface_data(body):
            return InterfaceInfo(
                InterfaceKind.OK, {key: body[key] for key in INTERFACE_KEYS if key in body}
            )
        if (
            reply.status_code == 200
            and isinstance(body, dict)
            and isinstance(body.get("error"), str)
        ):
            return InterfaceInfo(InterfaceKind.ERROR, {}, body["error"][:_MAX_NAME])
        logger.debug("aci.bcs_unrecognized", status=reply.status_code, body=reply.text[:200])
        return InterfaceInfo(InterfaceKind.FAILED, {}, reply.describe())
