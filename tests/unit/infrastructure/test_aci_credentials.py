"""Credentials re-read while the ACI job runs (ADR-0073)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import structlog.testing

from app.domain.services.aci import LookupKind
from app.infrastructure.aci.bcs_client import BcsClient, parse_accounts
from app.infrastructure.aci.credentials import (
    BCS_ACCOUNTS,
    IDRAC_PASSWORD,
    IDRAC_USERNAME,
    BcsAccountsReloader,
    CredentialFiles,
    IdracCredentialSource,
)


class _Bcs:
    """A BCS that accepts every password except `bad`, recording each login."""

    def __init__(self) -> None:
        self.logins: list[tuple[str, str]] = []
        self.lookups_as: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            body = json.loads(request.content)
            self.logins.append((body["username"], body["password"]))
            answer = "false" if body["password"] == "bad" else f"jwt-{body['username']}"
            return httpx.Response(200, json={"answer": answer})
        self.lookups_as.append(request.headers["Authorization"].removeprefix("Bearer jwt-"))
        return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/36"})


async def _setup(tmp_path: Path, accounts: str) -> tuple[BcsClient, BcsAccountsReloader, _Bcs]:
    (tmp_path / BCS_ACCOUNTS).write_text(accounts)
    files = CredentialFiles(str(tmp_path), {})
    bcs = _Bcs()

    async def no_sleep(seconds: float) -> None:
        return None

    client = BcsClient(
        base_url="https://bcs.example",
        accounts=parse_accounts(accounts),
        verify_tls=False,
        timeout_seconds=5,
        transport=httpx.MockTransport(bcs),
        sleep=no_sleep,
    )
    reloader = BcsAccountsReloader(files, client, accounts)
    await client.login()
    return client, reloader, bcs


def test_a_file_wins_over_the_environment_and_an_empty_one_keeps_the_last_value(
    tmp_path: Path,
) -> None:
    files = CredentialFiles(str(tmp_path), {IDRAC_USERNAME: "from-env"})
    assert files.get(IDRAC_USERNAME) == "from-env"

    (tmp_path / IDRAC_USERNAME).write_text("from-file")
    assert files.get(IDRAC_USERNAME) == "from-file"

    (tmp_path / IDRAC_USERNAME).write_text("")
    assert files.get(IDRAC_USERNAME) == "from-file"
    (tmp_path / IDRAC_USERNAME).unlink()
    assert files.get(IDRAC_USERNAME) == "from-file"


def test_without_a_directory_only_the_environment_is_used() -> None:
    assert CredentialFiles("", {IDRAC_USERNAME: "u"}).get(IDRAC_USERNAME) == "u"


def test_the_idrac_login_follows_the_files(tmp_path: Path) -> None:
    (tmp_path / IDRAC_USERNAME).write_text("root")
    (tmp_path / IDRAC_PASSWORD).write_text("old")
    source = IdracCredentialSource(CredentialFiles(str(tmp_path), {}))
    assert source().password == "old"

    (tmp_path / IDRAC_PASSWORD).write_text("new")

    assert source().password == "new"


async def test_an_added_user_is_logged_in_at_once_and_used(tmp_path: Path) -> None:
    client, reload, bcs = await _setup(tmp_path, "u1:p1")
    await client.leaf_port("Fabric-A", "m1")

    (tmp_path / BCS_ACCOUNTS).write_text("u1:p1,u2:p2")
    await reload()
    await client.leaf_port("Fabric-A", "m2")

    assert bcs.logins == [("u1", "p1"), ("u2", "p2")]
    # u1 is still inside its pacing interval, so the new user takes the next lookup.
    assert bcs.lookups_as == ["u1", "u2"]


async def test_an_unchanged_file_logs_nobody_in_again(tmp_path: Path) -> None:
    _, reload, bcs = await _setup(tmp_path, "u1:p1")

    await reload()
    await reload()

    assert bcs.logins == [("u1", "p1")]


async def test_a_failed_login_is_an_error_and_a_fixed_password_re_enables_it(
    tmp_path: Path,
) -> None:
    with structlog.testing.capture_logs() as logs:
        client, reload, bcs = await _setup(tmp_path, "u1:p1,u2:bad")

    rejected = [e for e in logs if e["event"] == "aci.bcs_login_rejected"]
    assert [(e["user"], e["log_level"]) for e in rejected] == [("u2", "error")]
    assert client.failed_logins == ["u2"]

    (tmp_path / BCS_ACCOUNTS).write_text("u1:p1,u2:good")
    await reload()

    assert client.failed_logins == []
    assert bcs.logins[-1] == ("u2", "good")


async def test_a_new_user_with_a_wrong_password_is_an_error_at_once(tmp_path: Path) -> None:
    client, reload, _ = await _setup(tmp_path, "u1:p1")

    (tmp_path / BCS_ACCOUNTS).write_text("u1:p1,u2:bad")
    with structlog.testing.capture_logs() as logs:
        await reload()

    errors = {e["event"] for e in logs if e["log_level"] == "error"}
    assert errors == {"aci.bcs_login_rejected", "aci.bcs_accounts"}
    assert client.failed_logins == ["u2"]


async def test_a_removed_user_is_no_longer_used(tmp_path: Path) -> None:
    client, reload, bcs = await _setup(tmp_path, "u1:p1,u2:p2")

    (tmp_path / BCS_ACCOUNTS).write_text("u2:p2")
    await reload()
    for mac in ("m1", "m2"):
        assert (await client.leaf_port("Fabric-A", mac)).kind is LookupKind.RESOLVED

    assert bcs.lookups_as == ["u2", "u2"]


async def test_a_malformed_value_keeps_the_current_accounts_and_hides_passwords(
    tmp_path: Path,
) -> None:
    client, reload, bcs = await _setup(tmp_path, "u1:p1")

    (tmp_path / BCS_ACCOUNTS).write_text("u1:p1,secret-without-user:")
    with structlog.testing.capture_logs() as logs:
        await reload()
    await client.leaf_port("Fabric-A", "m1")

    assert bcs.lookups_as == ["u1"]
    assert [e["event"] for e in logs] == ["aci.bcs_accounts_reload_failed"]
    assert "secret-without-user" not in json.dumps(logs)


class _Login:
    """A BCS whose login answers one fixed status, counting the attempts."""

    def __init__(self, status: int, body: object = None) -> None:
        self.status = status
        self.body = body if body is not None else {}
        self.logins = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            self.logins += 1
            return httpx.Response(self.status, json=self.body)
        return httpx.Response(200, json={})


def _bare_client(handler: _Login, now: list[float]) -> BcsClient:
    return BcsClient(
        base_url="https://bcs.example",
        accounts=[("u1", "p1")],
        verify_tls=False,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
        clock=lambda: now[0],
    )


async def _read_ports(client: BcsClient, times: int) -> None:
    await asyncio.gather(
        *(client.interface_info("Fabric-A", "topology/pod-1/node-101", "1") for _ in range(times))
    )


async def test_a_401_login_disables_the_account_after_one_attempt() -> None:
    bcs = _Login(401)
    client = _bare_client(bcs, [0.0])

    await _read_ports(client, 20)

    assert bcs.logins == 1
    assert client.failed_logins == ["u1"]


async def test_a_server_error_on_login_waits_a_cooldown_and_never_disables() -> None:
    bcs, now = _Login(503), [0.0]
    client = _bare_client(bcs, now)

    await _read_ports(client, 20)
    assert bcs.logins == 1

    for _ in range(5):
        now[0] += 100
        await _read_ports(client, 4)
    assert bcs.logins == 6


async def test_an_unexpected_login_answer_disables_after_three() -> None:
    bcs, now = _Login(200, {"detail": "nope"}), [0.0]
    client = _bare_client(bcs, now)

    for _ in range(10):
        await _read_ports(client, 4)
        now[0] += 100

    assert bcs.logins == 3


async def test_parallel_reads_send_a_rejected_password_once() -> None:
    bcs = _Login(200, {"answer": "false"})
    client = _bare_client(bcs, [0.0])

    await _read_ports(client, 4)

    assert bcs.logins == 1


async def test_a_changed_password_keeps_the_accounts_pacing(tmp_path: Path) -> None:
    client, reload, bcs = await _setup(tmp_path, "u1:p1")
    await client.leaf_port("Fabric-A", "m1")
    before = client._accounts[0]

    (tmp_path / BCS_ACCOUNTS).write_text("u1:p2")
    await reload()

    assert client._accounts[0] is before
    assert before.last_call is not None
    assert bcs.logins[-1] == ("u1", "p2")


async def test_an_edit_made_before_the_first_reload_is_still_applied(tmp_path: Path) -> None:
    (tmp_path / BCS_ACCOUNTS).write_text("u1:p1,u2:p2")
    bcs = _Bcs()
    client = BcsClient(
        base_url="https://bcs.example",
        accounts=[("u1", "p1")],
        verify_tls=False,
        timeout_seconds=5,
        transport=httpx.MockTransport(bcs),
    )

    await BcsAccountsReloader(CredentialFiles(str(tmp_path), {}), client, "u1:p1")()

    assert ("u2", "p2") in bcs.logins


def test_a_password_ending_in_a_newline_is_kept_exactly(tmp_path: Path) -> None:
    (tmp_path / IDRAC_PASSWORD).write_bytes(b"secret\r\n")

    assert CredentialFiles(str(tmp_path), {}).get(IDRAC_PASSWORD) == "secret\r\n"


async def test_accounts_that_cannot_log_in_are_not_reported_as_rate_limited() -> None:
    client = _bare_client(_Login(503), [0.0])

    answer = await client.leaf_port("Fabric-A", "m1")

    assert answer.rate_limited is False
    assert answer.detail == "no BCS account could log in"
