"""The BCS client's pacing, rotation and token handling (ADR-0073), against a mock transport."""

from __future__ import annotations

import json
import ssl
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app.domain.services.aci import InterfaceKind, LookupKind
from app.infrastructure.aci.bcs_client import (
    BcsClient,
    BcsConfigError,
    BcsLoginError,
    Pacing,
    build_verify,
    parse_accounts,
)

Handler = Callable[[httpx.Request], httpx.Response]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


def _user(request: httpx.Request) -> str:
    return request.headers["Authorization"].removeprefix("Bearer jwt-")


def _client(handler: Handler, accounts: list[tuple[str, str]], clock: _Clock) -> BcsClient:
    return BcsClient(
        base_url="https://bcs.example",
        accounts=accounts,
        verify_tls=False,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    )


def _login_ok(request: httpx.Request) -> httpx.Response:
    user = json.loads(request.content)["username"]
    return httpx.Response(200, json={"answer": f"jwt-{user}"})


class TestParseAccounts:
    def test_csv(self) -> None:
        assert parse_accounts("u1:p1, u2:p:2") == [("u1", "p1"), ("u2", "p:2")]

    def test_json_for_passwords_with_separators(self) -> None:
        assert parse_accounts('[{"u": "u1", "p": "a,b:c"}]') == [("u1", "a,b:c")]

    @pytest.mark.parametrize("raw", ["", "u1", "u1:", ":p1", "[]", "[{bad json"])
    def test_refuses_an_unusable_value(self, raw: str) -> None:
        with pytest.raises(BcsConfigError):
            parse_accounts(raw)


async def test_resolves_a_mac_and_paces_the_next_call() -> None:
    clock = _Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        assert request.url.params["fabric_name"] == "Fabric-A"
        return httpx.Response(200, json={"leaf": "Leaf-101-F1-P1-R1-U01", "port": "1/36"})

    client = _client(handler, [("u1", "p1")], clock)
    await client.login()

    first = await client.leaf_port("Fabric-A", "8c:44:a5:c1:af:50")
    await client.leaf_port("Fabric-A", "8c:44:a5:c1:af:51")

    assert first.kind is LookupKind.RESOLVED
    assert (first.leaf, first.port) == ("Leaf-101-F1-P1-R1-U01", "1/36")
    assert clock.slept == [19.0]  # 20 s start, shrunk 5 % by the success
    await client.aclose()


async def test_a_429_cools_the_account_and_retries_on_the_next() -> None:
    clock = _Clock()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        calls.append(_user(request))
        if _user(request) == "u1":
            return httpx.Response(
                429, text="you reached 50 requests in the last hour, try again later"
            )
        return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/1"})

    client = _client(handler, [("u1", "p1"), ("u2", "p2")], clock)
    await client.login()

    answer = await client.leaf_port("Fabric-A", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.RESOLVED
    assert calls == ["u1", "u2"]
    assert client.rate_limited == 1
    account = client._accounts[0]
    assert account.cooldown_until == pytest.approx(clock.now + 70.0)
    assert account.interval == pytest.approx(32.0)
    await client.aclose()


async def test_every_account_429_skips_the_lookup() -> None:
    clock = _Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(429, text="try again later")

    client = _client(handler, [("u1", "p1"), ("u2", "p2")], clock)
    await client.login()

    answer = await client.leaf_port("Fabric-A", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.SKIPPED
    assert "rate-limited" in (answer.detail or "")
    assert answer.rate_limited is True
    await client.aclose()


async def test_the_interval_never_exceeds_the_ceiling() -> None:
    clock = _Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(429, text="try again later")

    client = _client(handler, [("u1", "p1")], clock)
    await client.login()
    for _ in range(10):
        await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert client._accounts[0].interval == Pacing().ceiling
    await client.aclose()


@pytest.mark.parametrize(
    ("status", "body"),
    [(401, {"message": "Error decoding token"}), (200, {"message": "Error decoding token"})],
)
async def test_an_expired_token_logs_in_again_whatever_the_status(
    status: int, body: dict[str, str]
) -> None:
    clock = _Clock()
    logins: list[str] = []
    expired = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            logins.append("login")
            return _login_ok(request)
        if not expired["done"]:
            expired["done"] = True
            return httpx.Response(status, json=body)
        return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/1"})

    client = _client(handler, [("u1", "p1")], clock)
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.RESOLVED
    assert logins == ["login", "login"]
    await client.aclose()


async def test_a_rejected_login_answers_false_and_disables_the_account() -> None:
    clock = _Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            user = json.loads(request.content)["username"]
            answer = "false" if user == "bad" else f"jwt-{user}"
            return httpx.Response(200, json={"answer": answer})
        assert _user(request) == "good"
        return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/1"})

    client = _client(handler, [("bad", "x"), ("good", "y")], clock)
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.RESOLVED
    assert client._accounts[0].disabled is True
    await client.aclose()


async def test_no_account_logging_in_is_a_login_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answer": "false"})

    client = _client(handler, [("u1", "p1")], _Clock())

    with pytest.raises(BcsLoginError):
        await client.login()
    await client.aclose()


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (200, {"error": "backplane mac not found in the fabric"}, LookupKind.MISS),
        (500, {"detail": "internal"}, LookupKind.SKIPPED),
        (200, {"unexpected": True}, LookupKind.SKIPPED),
    ],
)
async def test_a_miss_is_definite_and_anything_odd_is_skipped(
    status: int, body: dict[str, object], kind: LookupKind
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(status, json=body)

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    assert (await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")).kind is kind
    await client.aclose()


async def test_a_transport_failure_is_skipped_never_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        raise httpx.ReadTimeout("slow", request=request)

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.SKIPPED
    await client.aclose()


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (200, {"speed": "25G", "aep": "AEP_A", "policy": "VPC_1"}, InterfaceKind.OK),
        (200, {"error": "might not be ethernet or might be breakout port"}, InterfaceKind.ERROR),
        (200, {}, InterfaceKind.FAILED),
        (502, {"speed": "25G"}, InterfaceKind.FAILED),
    ],
)
async def test_interface_info_answers(
    status: int, body: dict[str, object], kind: InterfaceKind
) -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        seen.update(dict(request.url.params))
        return httpx.Response(status, json=body)

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    info = await client.interface_info("Fabric-A", "topology/pod-2/node-618", "1/5/4")

    assert info.kind is kind
    assert seen == {
        "fabric_name": "Fabric-A",
        "leaf_dn": "topology/pod-2/node-618",
        "interface": "1/5/4",
    }
    await client.aclose()


def test_refuses_an_empty_url() -> None:
    with pytest.raises(BcsConfigError):
        BcsClient(base_url=" ", accounts=[("u", "p")], verify_tls=False, timeout_seconds=1)


@pytest.mark.parametrize(
    "response",
    [httpx.Response(503, text="maintenance"), httpx.Response(200, json=["not", "an", "object"])],
)
async def test_a_login_that_could_not_answer_keeps_the_account(response: httpx.Response) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response

    client = _client(handler, [("u1", "p1")], _Clock())

    with pytest.raises(BcsLoginError):
        await client.login()
    assert client._accounts[0].disabled is False
    await client.aclose()


async def test_a_token_refused_after_a_relogin_is_skipped_never_a_miss() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(200, json={"error": "Error decoding token"})

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")
    info = await client.interface_info("F", "topology/pod-1/node-101", "36")

    assert answer.kind is LookupKind.SKIPPED
    assert info.kind is InterfaceKind.FAILED
    await client.aclose()


async def test_a_429_carrying_the_token_marker_is_a_rate_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(429, text="Error decoding token, try later")

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.SKIPPED
    assert client.rate_limited == 1
    await client.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"x" * (1024 * 1024 + 1)),
        httpx.Response(200, json={"leaf": "Leaf-101", "port": "../../etc"}),
        httpx.Response(502, text="<html>Bad gateway</html>"),
    ],
)
async def test_an_unusable_answer_is_skipped_and_its_body_never_stored(
    response: httpx.Response,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return response

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    answer = await client.leaf_port("F", "aa:bb:cc:dd:ee:ff")

    assert answer.kind is LookupKind.SKIPPED
    assert "html" not in (answer.detail or "").lower()
    assert "HTTP" in (answer.detail or "")
    await client.aclose()


async def test_interface_info_keeps_only_the_fields_it_uses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        return httpx.Response(200, json={"aep": "AEP_A", "junk": "x" * 1000})

    client = _client(handler, [("u1", "p1")], _Clock())
    await client.login()

    info = await client.interface_info("F", "topology/pod-1/node-101", "36")

    assert info.data == {"aep": "AEP_A"}
    await client.aclose()


def test_verify_off_is_false_and_on_is_a_context(tmp_path: Path) -> None:
    assert build_verify(verify_tls=False, ca_bundle="") is False
    assert isinstance(build_verify(verify_tls=True, ca_bundle=""), ssl.SSLContext)
    with pytest.raises(OSError):
        build_verify(verify_tls=True, ca_bundle=str(tmp_path / "missing.pem"))


async def test_pacing_that_would_pass_the_deadline_sends_nothing() -> None:
    clock = _Clock()
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return _login_ok(request)
        sent.append(request.url.params["mac"])
        return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/36"})

    client = _client(handler, [("u1", "p1")], clock)
    await client.login()
    await client.leaf_port("Fabric-A", "m1")

    # The account is ready again in 19 s; only 10 s are left.
    answer = await client.leaf_port("Fabric-A", "m2", clock.now + 10)

    assert sent == ["m1"]
    assert answer.kind is LookupKind.SKIPPED
    assert answer.detail == "lookup budget spent"
    assert clock.slept == []


async def test_a_failed_token_renewal_rotates_on_and_keeps_the_rate_limit_flag() -> None:
    logins: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            user = json.loads(request.content)["username"]
            logins.append(user)
            if user == "u2" and logins.count("u2") > 1:
                return httpx.Response(200, json={"answer": "false"})
            return httpx.Response(200, json={"answer": f"jwt-{user}"})
        if _user(request) == "u1":
            return httpx.Response(429, text="rate limited")
        return httpx.Response(401, json={"message": "Error decoding token"})

    client = _client(handler, [("u1", "p1"), ("u2", "p2")], _Clock())
    await client.login()

    answer = await client.leaf_port("Fabric-A", "m1")

    assert answer.kind is LookupKind.SKIPPED
    assert answer.rate_limited is True
