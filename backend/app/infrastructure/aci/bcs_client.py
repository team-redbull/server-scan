"""Client for the BCS backend that fronts the ACI controllers (ADR-0073).

`/leaf_port_by_mac` is rate-limited per username (10/min, 50/h, per backend pod), so each account
keeps its own JWT, pacing interval and cooldown. Each lookup opens a new connection with no
cookies, because the limit is counted per BCS pod; a 429 rotates to the next ready account, and
a 429 from all of them is reported as `rate_limited` for the job to wait out.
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
    interface_arg,
    is_interface_data,
)
from app.infrastructure.aci.tuning import AciTuning

logger = structlog.get_logger(__name__)

_LOGIN = "/Login/getAuth"
_LEAF_PORT = "/leaf_port_by_mac"
_INTERFACE = "/interface_info"
_MAC_LOCATION = "/mac_location"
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

    start: float = 36.0
    floor: float = 36.0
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
        disabled (bool): True after a rejected login; skipped until its password changes.
        login_retry_at (float): Monotonic time before which a failed login is not retried.
        bad_logins (int): Unexpected login answers in a row.
        lock (asyncio.Lock): One login at a time, so a wrong password is not sent in parallel.
    """

    username: str
    password: str = field(repr=False)
    interval: float = 36.0
    last_call: float | None = None
    cooldown_until: float = 0.0
    token: str | None = field(default=None, repr=False)
    disabled: bool = False
    login_retry_at: float = 0.0
    bad_logins: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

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


_RETRY_SECONDS = 10.0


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
        tuning: AciTuning | None = None,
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
            timeout_seconds (float): Per-request timeout, unless `tuning` supplies one.
            ca_bundle (str): A PEM file to trust when verifying (BCS is self-signed), or "".
            tuning (AciTuning | None): The live timeout and bad-login limit; fixed ones when None.
            pacing (Pacing | None): Rate-limit timing; default 36 s between one account's lookups.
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
        self._tuning = tuning or AciTuning(
            env={"INVENTORY_ACI_BCS_TIMEOUT_SECONDS": str(timeout_seconds)}
        )
        self._pacing = pacing or Pacing()
        self._accounts = [
            _Account(username=user, password=password, interval=self._pacing.start)
            for user, password in accounts
        ]
        self._clock = clock
        self._sleep = sleep
        if not verify_tls:
            logger.warning("aci.bcs_tls_unverified", reason="INVENTORY_ACI_BCS_VERIFY_TLS is off")
        verify = build_verify(verify_tls=verify_tls, ca_bundle=ca_bundle)
        options: dict[str, Any] = {
            "base_url": base_url.rstrip("/"),
            "verify": verify,
            "timeout": timeout_seconds,
            "transport": transport,
            "follow_redirects": False,
        }
        self._http = httpx.AsyncClient(**options)
        # The limit is counted per BCS pod: a connection kept (or a route cookie) pins one pod.
        self._lookup_http = httpx.AsyncClient(
            **options, limits=httpx.Limits(max_keepalive_connections=0)
        )
        self.lookups = 0
        self.rate_limited = 0
        self._login_failed: set[str] = set()

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()
        await self._lookup_http.aclose()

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
        http = self._http
        if path in (_LEAF_PORT, _MAC_LOCATION):
            http = self._lookup_http
            http.cookies.clear()
        kwargs.setdefault("timeout", self._tuning.bcs_timeout_seconds())
        async with http.stream(method, path, **kwargs) as response:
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

    async def _login(self, account: _Account, stale: str | None = None) -> bool:
        """
        Get the account a token, one login at a time per account.

        A rejection (401, 403, `"false"`, or repeated unexpected answers) disables the account;
        any other failure waits a cooldown, so a bad password is never hammered at the directory.

        Args:
            account (_Account): The account.
            stale (str | None): A token BCS just refused, which must be replaced.

        Returns:
            bool: Whether the account now holds a usable token.
        """
        async with account.lock:
            if account.disabled:
                return False
            if account.token is not None and account.token != stale:
                return True
            account.token = None
            if self._clock() < account.login_retry_at:
                return False
            try:
                reply = await self._send(
                    "POST",
                    _LOGIN,
                    json={"username": account.username, "password": account.password},
                )
            except httpx.HTTPError as exc:
                self._login_failure(account)
                logger.error(  # noqa: TRY400 - the type is the cause; a traceback could hold the body
                    "aci.bcs_login_failed", user=account.username, error=type(exc).__name__
                )
                return False
            body = reply.json() if reply.status_code == 200 else None
            answer = body.get("answer") if isinstance(body, dict) else None
            refused = reply.status_code in (401, 403)
            if not refused and (reply.status_code != 200 or not isinstance(answer, str)):
                self._login_failure(account)
                logger.error(
                    "aci.bcs_login_failed", user=account.username, status=reply.status_code
                )
                if reply.status_code < 500 and reply.status_code != 429:
                    account.bad_logins += 1
                if account.bad_logins < self._tuning.max_bad_logins():
                    return False
                refused = True
            if refused or not answer or answer.lower() == "false":
                self._login_failed.add(account.username)
                account.disabled = True
                logger.error(
                    "aci.bcs_login_rejected",
                    user=account.username,
                    hint="check this user's name and password; not used again until changed",
                )
                return False
            account.token = answer
            account.bad_logins = 0
            self._login_failed.discard(account.username)
            logger.info("aci.bcs_login_ok", user=account.username)
            return True

    def _login_failure(self, account: _Account) -> None:
        """
        Remember a failed login and when it may be tried again.

        Args:
            account (_Account): The account.
        """
        self._login_failed.add(account.username)
        account.login_retry_at = self._clock() + self._pacing.cooldown

    async def login(self) -> None:
        """
        Log every account in; the run needs at least one.

        Raises:
            BcsLoginError: When none could.
        """
        results = [await self._login(account) for account in self._accounts]
        self._log_accounts()
        if not any(results):
            raise BcsLoginError("no INVENTORY_ACI_BCS_ACCOUNTS account could log in to BCS")

    @property
    def failed_logins(self) -> list[str]:
        """The configured users whose latest login did not succeed."""
        configured = {account.username for account in self._accounts}
        return sorted(self._login_failed & configured)

    def _log_accounts(self) -> None:
        """Say how many accounts there are and which cannot log in."""
        failed = self.failed_logins
        log = logger.error if failed else logger.info
        log("aci.bcs_accounts", configured=len(self._accounts), failed_logins=failed)

    async def set_accounts(self, accounts: list[tuple[str, str]]) -> None:
        """
        Replace the account list while running, logging new and changed users in at once.

        Every user that stays keeps its pacing. A password is swapped under the account's lock,
        so a login in flight with the old one cannot mark the new one rejected.

        Args:
            accounts (list[tuple[str, str]]): (username, password) pairs, at least one.
        """
        current = {account.username: account for account in self._accounts}
        merged: list[_Account] = []
        to_login: list[_Account] = []
        added, changed = [], []
        for username, password in dict(accounts).items():
            old = current.get(username)
            if old is not None and old.password == password:
                merged.append(old)
                continue
            if old is None:
                added.append(username)
                account = _Account(
                    username=username, password=password, interval=self._pacing.start
                )
            else:
                changed.append(username)
                account = old
                async with account.lock:
                    account.password, account.token = password, None
                    account.disabled, account.bad_logins, account.login_retry_at = False, 0, 0.0
            merged.append(account)
            to_login.append(account)
        removed = sorted(set(current) - {account.username for account in merged})
        self._accounts = merged
        logger.info("aci.bcs_accounts_reloaded", added=added, changed=changed, removed=removed)
        for account in to_login:
            await self._login(account)
        self._log_accounts()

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
        used = account.token
        reply = await self._send(
            "GET", path, params=params, headers={"Authorization": f"Bearer {used}"}
        )
        if not reply.token_error:
            return reply
        logger.info("aci.bcs_token_expired", user=account.username)
        if not await self._login(account, stale=used):
            raise _NoTokenError(account.username)
        return await self._send(
            "GET", path, params=params, headers={"Authorization": f"Bearer {account.token}"}
        )

    def _retry_fits(self, not_after: float | None) -> bool:
        """
        Whether the wait before a retry ends inside the caller's time limit.

        Args:
            not_after (float | None): The `clock` time no request may be sent past.

        Returns:
            bool: True with no limit, or with room for the wait.
        """
        return not_after is None or self._clock() + _RETRY_SECONDS < not_after

    async def _before_retry(self, path: str, cause: str) -> None:
        """
        Wait before the one retry of a temporary BCS failure.

        Args:
            path (str): The endpoint.
            cause (str): What failed.
        """
        logger.warning("aci.bcs_retry", path=path, cause=cause, wait_seconds=_RETRY_SECONDS)
        await self._sleep(_RETRY_SECONDS)

    def _usable(self) -> list[_Account]:
        """
        The accounts not disabled by a rejected login.

        Returns:
            list[_Account]: In configured order.
        """
        return [account for account in self._accounts if not account.disabled]

    async def leaf_port(self, fabric: str, mac: str, not_after: float | None = None) -> LeafPort:
        """
        Resolve one switch-port MAC to its leaf and port, paced and rotated across accounts.

        Args:
            fabric (str): The ACI fabric name.
            mac (str): The MAC, colon-separated.
            not_after (float | None): Monotonic time no lookup is sent at or after.

        Returns:
            LeafPort: RESOLVED, MISS (the fabric's own answer), or SKIPPED (never cached).
        """
        return await self._paced_lookup(
            _LEAF_PORT, {"fabric_name": fabric, "mac": mac}, self._leaf_port_result, not_after
        )

    async def mac_location(self, fabric: str, mac: str, not_after: float | None = None) -> LeafPort:
        """
        Where the fabric learned a server's own MAC; same limit and pacing as `leaf_port`.

        Args:
            fabric (str): The ACI fabric name.
            mac (str): The server NIC's MAC, colon-separated.
            not_after (float | None): Monotonic time no lookup is sent at or after.

        Returns:
            LeafPort: RESOLVED with a port or a VPC name, MISS when not learned, or SKIPPED.
        """
        return await self._paced_lookup(
            _MAC_LOCATION, {"fabric_name": fabric, "mac": mac}, self._location_result, not_after
        )

    async def _paced_lookup(
        self,
        path: str,
        params: dict[str, str],
        read: Callable[[_Reply], LeafPort],
        not_after: float | None,
    ) -> LeafPort:
        """
        Send one rate-limited lookup, paced and rotated across accounts.

        Args:
            path (str): The endpoint.
            params (dict[str, str]): Its query.
            read (Callable[[_Reply], LeafPort]): Reads a non-429 answer.
            not_after (float | None): Monotonic time no lookup is sent at or after.

        Returns:
            LeafPort: The answer.
        """
        tried: set[str] = set()
        limited = False
        retried = False
        while True:
            candidates = [a for a in self._usable() if a.username not in tried]
            if not candidates:
                if limited:
                    reason = "every BCS account was rate-limited"
                else:
                    reason = "no BCS account could log in" if tried else "no usable BCS account"
                return LeafPort(LookupKind.SKIPPED, detail=reason, rate_limited=limited)
            account = min(candidates, key=lambda a: a.ready_at())
            wait = account.ready_at() - self._clock()
            if not_after is not None and self._clock() + max(wait, 0.0) >= not_after:
                detail = "lookup budget spent"
                return LeafPort(LookupKind.SKIPPED, detail=detail, rate_limited=limited)
            if wait > 0:
                await self._sleep(wait)
                if account not in self._accounts or account.disabled:
                    continue
            account.last_call = self._clock()
            self.lookups += 1
            try:
                reply = await self._get(account, path, params)
            except _NoTokenError:
                tried.add(account.username)
                continue
            except httpx.HTTPError as exc:
                if (
                    not retried
                    and isinstance(exc, httpx.TransportError)
                    and self._retry_fits(not_after)
                ):
                    retried = True
                    await self._before_retry(path, type(exc).__name__)
                    continue
                return LeafPort(
                    LookupKind.SKIPPED, detail=f"BCS request failed ({type(exc).__name__})"
                )
            if reply.status_code >= 500 and not retried and self._retry_fits(not_after):
                retried = True
                await self._before_retry(path, f"HTTP {reply.status_code}")
                continue
            if reply.status_code == 429:
                self.rate_limited += 1
                limited = True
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
            return read(reply)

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

    @staticmethod
    def _location_result(reply: _Reply) -> LeafPort:
        """
        Read a `/mac_location` answer, whose `port` is a physical port or a VPC policy name.

        Args:
            reply (_Reply): A non-429 reply.

        Returns:
            LeafPort: RESOLVED, MISS with the fabric's error, else SKIPPED.
        """
        if reply.token_error:
            return LeafPort(LookupKind.SKIPPED, detail="BCS kept refusing the token")
        body = reply.json()
        if reply.status_code == 200 and isinstance(body, dict):
            leaf, port = body.get("leaf"), body.get("port")
            if isinstance(leaf, str) and leaf and isinstance(port, str) and port.strip():
                name = leaf[:_MAX_NAME]
                if _PORT.match(port):
                    return LeafPort(LookupKind.RESOLVED, leaf=name, port=interface_arg(port))
                return LeafPort(LookupKind.RESOLVED, leaf=name, vpc=port.strip()[:_MAX_NAME])
            if isinstance(body.get("error"), str):
                return LeafPort(LookupKind.MISS, detail=body["error"][:_MAX_NAME])
        logger.debug("aci.bcs_unrecognized", status=reply.status_code, body=reply.text[:200])
        return LeafPort(LookupKind.SKIPPED, detail=reply.describe())

    async def interface_info(
        self, fabric: str, leaf_dn: str, interface: str, not_after: float | None = None
    ) -> InterfaceInfo:
        """
        Read one leaf port's AEP, policy, bindings, optic and neighbours (not rate-limited).

        Args:
            fabric (str): The ACI fabric name.
            leaf_dn (str): `topology/pod-<N>/node-<id>`.
            interface (str): `1/36`, a breakout `1/5/4` or a FEX `112/1/39`.
            not_after (float | None): The `clock` time no retry may be sent past.

        Returns:
            InterfaceInfo: OK with data, ERROR with the fabric's text, or FAILED (never cached).
        """
        params = {"fabric_name": fabric, "leaf_dn": leaf_dn, "interface": interface}
        retried = False
        while True:
            usable = self._usable()
            if not usable:
                return InterfaceInfo(InterfaceKind.FAILED, {}, "no usable BCS account")
            try:
                for account in sorted(usable, key=lambda a: a.token is None):
                    try:
                        reply = await self._get(account, _INTERFACE, params)
                        break
                    except _NoTokenError:
                        continue
                else:
                    return InterfaceInfo(InterfaceKind.FAILED, {}, "no BCS account could log in")
            except httpx.HTTPError as exc:
                if (
                    not retried
                    and isinstance(exc, httpx.TransportError)
                    and self._retry_fits(not_after)
                ):
                    retried = True
                    await self._before_retry(_INTERFACE, type(exc).__name__)
                    continue
                return InterfaceInfo(
                    InterfaceKind.FAILED, {}, f"BCS request failed ({type(exc).__name__})"
                )
            if reply.status_code >= 500 and not retried and self._retry_fits(not_after):
                retried = True
                await self._before_retry(_INTERFACE, f"HTTP {reply.status_code}")
                continue
            break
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
