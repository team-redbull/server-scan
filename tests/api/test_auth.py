"""API tests for AD login (docs/adr/0034): `POST /auth/login`,
`POST /auth/logout`, `GET /auth/me`, the dev bypass when
`auth_enabled=False`, and that `require_admin` actually gates the
maintenance endpoints once a session or token exists.

`_auth_service` is overridden with a fake whose `authenticate` result is
fixed per test — the LDAP bind and AD API calls themselves are covered by
`tests/unit/infrastructure/ad/test_client.py` and
`tests/unit/application/services/test_auth_service.py`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from structlog.testing import capture_logs
from tests.fake_redis import FakeRedisHolder
from tests.uncached_logger import UncachedLogger

import app.api.v1.auth as auth_module
import app.dependencies as dependencies_module
import app.exception_handlers as handlers_module
from app.api.v1.auth import _auth_service
from app.config import get_settings
from app.config.settings import Settings
from app.dependencies import get_redis_holder
from app.domain.enums import HealthSeverity, InstallationType, Vendor
from app.domain.models.audit_event import Role
from app.domain.models.classification import Classification
from app.domain.models.health import Health
from app.domain.models.server import Identity, Server
from app.domain.services.authz import LoginResult
from app.domain.services.normalize import normalize_text
from app.domain.services.search_tokens import build_search_tokens
from app.domain.services.session import encode_session
from app.errors import ServiceUnavailableError
from app.infrastructure.mongodb.client import MongoClientHolder
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.main import create_app
from app.utils.ids import new_id
from app.utils.timeutil import utcnow


def _make_server(name: str, *, index: int = 0) -> Server:
    now = utcnow()
    serial = f"AUTHAPI{index:06d}"
    server = Server(
        _id=new_id("server"),
        name=name,
        name_normalized=normalize_text(name),
        identity=Identity(
            vendor=Vendor.CISCO,
            serial=serial,
            serial_normalized=normalize_text(serial),
            system_uuid=f"auth-api-uuid-{index:06d}",
        ),
        classification=Classification(installation_type=InstallationType.UNCLASSIFIED),
        health=Health(overall=HealthSeverity.HEALTHY, connectivity=HealthSeverity.HEALTHY),
        created_at=now,
        updated_at=now,
        last_seen_at=now,
    )
    server.search_tokens = build_search_tokens(server)
    return server


class _FakeAuthService:
    """Stands in for `AuthService`: `authenticate` always returns (or raises) `result`."""

    def __init__(self, result: object) -> None:
        self._result = result

    async def authenticate(self, _username: str, _password: str) -> object:
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result


def _auth_enabled_app(login_result: object, **settings_overrides: object) -> FastAPI:
    holder = FakeRedisHolder()
    settings = get_settings().model_copy(
        update={
            "auth_enabled": True,
            "ldap_server": "dc.example.com",
            "ldap_domain": "EXAMPLE",
            "ad_api_url": "https://ad-api.example.com",
            "ad_api_client_id": SecretStr("test-client-id"),
            **settings_overrides,
        }
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[_auth_service] = lambda: _FakeAuthService(login_result)

    async def _holder(request: Request) -> object:
        # Only the login throttle gets the in-memory fake; the server cache keeps real Redis.
        if request.url.path.startswith("/api/v1/auth/"):
            return holder
        return await get_redis_holder(request)

    app.dependency_overrides[get_redis_holder] = _holder
    return app


@pytest.fixture
async def disabled_client() -> AsyncIterator[AsyncClient]:
    """The default: `auth_enabled=False`, exactly today's dev/test config."""
    app = create_app()
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        app.router.lifespan_context(app),
    ):
        yield client


class TestDevBypass:
    async def test_me_is_auto_admin_with_no_login_page(self, disabled_client: AsyncClient) -> None:
        resp = await disabled_client.get("/api/v1/auth/me")
        assert resp.status_code == 200
        assert resp.json() == {
            "login_required": False,
            "authenticated": True,
            "username": "dev",
            "role": "ADMIN",
        }

    async def test_reads_work_with_no_session_at_all(self, disabled_client: AsyncClient) -> None:
        assert (await disabled_client.get("/api/v1/servers")).status_code == 200


class TestMeWithAuthEnabled:
    async def test_no_cookie_is_not_authenticated(self) -> None:
        app = _auth_enabled_app(LoginResult.NO_PERMISSION)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.get("/api/v1/auth/me")
            assert resp.json() == {
                "login_required": True,
                "authenticated": False,
                "username": None,
                "role": None,
            }

    async def test_a_read_with_no_session_is_401(self) -> None:
        app = _auth_enabled_app(LoginResult.NO_PERMISSION)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.get("/api/v1/servers")
            assert resp.status_code == 401
            assert resp.json()["code"] == "UNAUTHORIZED"


class TestBlockedUsers:
    """`INVENTORY_BLOCKED_USERS` refuses a login and every later request of that user."""

    async def test_a_blocked_login_is_403_and_recorded(self) -> None:
        app = _auth_enabled_app(LoginResult.BLOCKED)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            mongo: MongoClientHolder = app.state.mongo
            await mongo.db["audit_events"].delete_many({"actor.id": "blocked.login"})
            resp = await client.post(
                "/api/v1/auth/login", json={"username": "Blocked.Login", "password": "x"}
            )
            docs = await mongo.db["audit_events"].find({"actor.id": "blocked.login"}).to_list(10)
            await mongo.db["audit_events"].delete_many({"actor.id": "blocked.login"})
        assert resp.status_code == 403
        assert resp.json()["detail"] == "Your account is blocked from this app."
        assert "server_scan_session" not in resp.cookies
        assert [d["event_type"] for d in docs] == ["LOGIN_DENIED"]
        assert docs[0]["data"] == {"user": "blocked.login", "role": "BLOCKED"}

    async def test_an_existing_session_stops_working_once_blocked(self) -> None:
        """Logged in before being blocked: the next request is 401 and /me says logged out."""
        session = encode_session(
            username="later.blocked",
            role=Role.ADMIN,
            secret=get_settings().session_secret,
            ttl_seconds=600,
        )
        app = _auth_enabled_app(Role.ADMIN, blocked_users="someone,Later.Blocked")
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            client.cookies.set("server_scan_session", session)
            servers = await client.get("/api/v1/servers")
            me = (await client.get("/api/v1/auth/me")).json()
        assert servers.status_code == 401
        assert me["authenticated"] is False

    async def test_an_unblocked_session_still_works(self) -> None:
        session = encode_session(
            username="fine.user",
            role=Role.VIEWER,
            secret=get_settings().session_secret,
            ttl_seconds=600,
        )
        app = _auth_enabled_app(Role.ADMIN, blocked_users="someone")
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            client.cookies.set("server_scan_session", session)
            resp = await client.get("/api/v1/auth/me")
        assert resp.json()["authenticated"] is True


class TestLoginThrottle:
    async def test_lockout_returns_429_with_retry_after_and_skips_the_bind(self) -> None:
        app = _auth_enabled_app(None, login_max_failures=2, login_lockout_seconds=300)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            body = {"username": "Mallory", "password": "guess"}
            for _ in range(2):
                assert (await client.post("/api/v1/auth/login", json=body)).status_code == 401
            resp = await client.post("/api/v1/auth/login", json=body)
            assert resp.status_code == 429
            assert resp.json()["code"] == "RATE_LIMITED"
            assert resp.headers["Retry-After"] == "300"
            other = await client.post(
                "/api/v1/auth/login", json={"username": "bob", "password": "x"}
            )
            assert other.status_code == 401

    async def test_a_good_login_clears_the_count(self) -> None:
        app = _auth_enabled_app(Role.ADMIN, login_max_failures=2)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})
            assert resp.status_code == 200


class TestLogin:
    async def test_success_sets_cookie_and_me_reflects_it(self) -> None:
        app = _auth_enabled_app(Role.ADMIN)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post(
                "/api/v1/auth/login", json={"username": "Admin.User", "password": "x"}
            )
            assert resp.status_code == 200
            assert resp.json() == {"username": "admin.user", "role": "ADMIN"}
            assert "server_scan_session" in resp.cookies

            me = (await client.get("/api/v1/auth/me")).json()
            assert me == {
                "login_required": True,
                "authenticated": True,
                "username": "admin.user",
                "role": "ADMIN",
            }

    async def test_wrong_password_is_401(self) -> None:
        app = _auth_enabled_app(None)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post(
                "/api/v1/auth/login", json={"username": "u", "password": "wrong"}
            )
            assert resp.status_code == 401
            assert resp.json()["code"] == "UNAUTHORIZED"
            assert "server_scan_session" not in resp.cookies

    async def test_no_permission_is_403(self) -> None:
        app = _auth_enabled_app(LoginResult.NO_PERMISSION)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})
            assert resp.status_code == 403
            assert resp.json()["code"] == "FORBIDDEN"

    async def test_directory_down_is_503_never_401(self) -> None:
        """The spec's own headline rule: an infra failure must never look like a wrong password."""
        app = _auth_enabled_app(ServiceUnavailableError("AD API is down"))
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})
            assert resp.status_code == 503
            assert resp.json()["code"] == "SERVICE_UNAVAILABLE"

    async def test_logout_clears_the_session(self) -> None:
        app = _auth_enabled_app(Role.ADMIN)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})
            assert (await client.get("/api/v1/auth/me")).json()["authenticated"] is True

            logout = await client.post("/api/v1/auth/logout")
            assert logout.status_code == 204
            assert (await client.get("/api/v1/auth/me")).json()["authenticated"] is False


@pytest.fixture(autouse=True)
def _live_loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (auth_module, handlers_module, dependencies_module):
        monkeypatch.setattr(module, "logger", UncachedLogger())


class TestLoginLogging:
    """Every login ends in one `auth.login` line; a 503 names the failing dependency and why."""

    async def test_a_503_log_line_names_the_dependency_and_reason(self) -> None:
        down = ServiceUnavailableError("read timed out", dependency="ad_api", reason="read_timeout")
        app = _auth_enabled_app(down)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            with capture_logs() as logs:
                resp = await client.post(
                    "/api/v1/auth/login", json={"username": "u", "password": "x"}
                )
        assert resp.status_code == 503
        failure = next(line for line in logs if line["event"] == "request.app_error")
        assert failure["dependency"] == "ad_api"
        assert failure["reason"] == "read_timeout"
        assert failure["detail"] == "read timed out"
        summary = next(line for line in logs if line["event"] == "auth.login")
        assert summary["outcome"] == "unavailable"
        assert summary["log_level"] == "warning"

    async def test_outcomes_are_logged_and_the_password_never_is(self) -> None:
        app = _auth_enabled_app(None)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            with capture_logs() as logs:
                await client.post(
                    "/api/v1/auth/login", json={"username": "Bob", "password": "hunter2-secret"}
                )
        summary = next(line for line in logs if line["event"] == "auth.login")
        assert summary["outcome"] == "wrong_password"
        assert "hunter2-secret" not in repr(logs)

    async def test_a_rejected_bearer_token_is_logged_without_the_token(self) -> None:
        app = _auth_enabled_app(None, api_token_admin=SecretStr("right-token"))
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            with capture_logs() as logs:
                resp = await client.get(
                    "/api/v1/servers", headers={"Authorization": "Bearer wrong-token"}
                )
        assert resp.status_code == 401
        rejected = next(line for line in logs if line["event"] == "auth.rejected")
        assert rejected["reason"] == "bearer_token_mismatch"
        assert "wrong-token" not in repr(logs)


class TestAuditTrailAccess:
    """Events and a server's history are admin/auditor only (docs/adr/0043); a viewer is 403."""

    _PATHS = ("/api/v1/events", "/api/v1/events/actors", "/api/v1/servers/srv_x/events")

    async def test_tokens_by_role(self) -> None:
        app = _auth_enabled_app(
            LoginResult.NO_PERMISSION,
            api_token_admin=SecretStr("admin-token"),
            api_token_viewer=SecretStr("viewer-token"),
            api_token_auditor=SecretStr("auditor-token"),
        )
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            for path in self._PATHS:
                viewer = await client.get(path, headers={"Authorization": "Bearer viewer-token"})
                assert viewer.status_code == 403, path
                assert viewer.json()["code"] == "FORBIDDEN"
                for token in ("admin-token", "auditor-token"):
                    resp = await client.get(path, headers={"Authorization": f"Bearer {token}"})
                    assert resp.status_code in (200, 404), (path, token, resp.status_code)
                assert (await client.get(path)).status_code == 401

    async def test_an_auditor_reads_everything_but_writes_nothing(self) -> None:
        app = _auth_enabled_app(
            LoginResult.NO_PERMISSION, api_token_auditor=SecretStr("auditor-token")
        )
        headers = {"Authorization": "Bearer auditor-token"}
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            assert (await client.get("/api/v1/servers", headers=headers)).status_code == 200
            assert (await client.get("/api/v1/events", headers=headers)).status_code == 200
            write = await client.put(
                "/api/v1/servers/srv_x/maintenance", json={"reason": "x"}, headers=headers
            )
            assert write.status_code == 403

    async def test_zone_and_conf_type_writes_are_admin_only(self) -> None:
        app = _auth_enabled_app(
            LoginResult.NO_PERMISSION,
            api_token_admin=SecretStr("admin-token"),
            api_token_viewer=SecretStr("viewer-token"),
            api_token_auditor=SecretStr("auditor-token"),
        )
        calls = (
            ("/api/v1/servers/srv_x/zone", {"zone": "az1"}),
            ("/api/v1/servers/srv_x/conf-type", {"conf_type": "c203"}),
        )
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            for path, body in calls:
                assert (await client.put(path, json=body)).status_code == 401
                for token in ("viewer-token", "auditor-token"):
                    resp = await client.put(
                        path, json=body, headers={"Authorization": f"Bearer {token}"}
                    )
                    assert resp.status_code == 403, (path, token)
                admin = await client.put(
                    path, json=body, headers={"Authorization": "Bearer admin-token"}
                )
                assert admin.status_code == 404, path

    async def test_switch_pair_zone_writes_are_admin_only_and_reads_need_a_login(self) -> None:
        app = _auth_enabled_app(
            LoginResult.NO_PERMISSION,
            api_token_admin=SecretStr("admin-token"),
            api_token_viewer=SecretStr("viewer-token"),
            api_token_auditor=SecretStr("auditor-token"),
        )
        url = "/api/v1/switch-pairs/zone"
        body = {"switches": ["leaf-1", "leaf-2"], "zone": "az1"}
        query_url = f"{url}?switch=leaf-1&switch=leaf-2"
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            assert (await client.get(query_url)).status_code == 401
            for token in ("viewer-token", "auditor-token"):
                headers = {"Authorization": f"Bearer {token}"}
                assert (await client.put(url, json=body, headers=headers)).status_code == 403
                assert (await client.delete(query_url, headers=headers)).status_code == 403
                assert (await client.get(query_url, headers=headers)).status_code in (
                    200,
                    404,
                )

    async def test_login_sessions_by_role(self) -> None:
        for role, expected in ((Role.VIEWER, 403), (Role.AUDITOR, 200), (Role.ADMIN, 200)):
            app = _auth_enabled_app(role)
            async with (
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
                app.router.lifespan_context(app),
            ):
                await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})
                resp = await client.get("/api/v1/events")
                assert resp.status_code == expected, role


class TestMaintenanceRoleGate:
    """`PUT`/`DELETE .../maintenance` require `Role.ADMIN` — a viewer session
    or token reads everything but can't toggle it.
    """

    async def test_viewer_session_gets_403_admin_session_gets_200(self) -> None:
        viewer_app = _auth_enabled_app(Role.VIEWER)
        admin_app = _auth_enabled_app(Role.ADMIN)
        async with (
            AsyncClient(transport=ASGITransport(app=viewer_app), base_url="http://test") as viewer,
            viewer_app.router.lifespan_context(viewer_app),
            AsyncClient(transport=ASGITransport(app=admin_app), base_url="http://test") as admin,
            admin_app.router.lifespan_context(admin_app),
        ):
            settings: Settings = get_settings()
            mongo: MongoClientHolder = viewer_app.state.mongo
            await mongo.db["servers"].delete_many({})
            repo = MongoServerRepository(mongo, cursor_secret=settings.cursor_secret)
            server = await repo.upsert(_make_server("srv-role-gate"))

            await viewer.post("/api/v1/auth/login", json={"username": "v", "password": "x"})
            viewer_resp = await viewer.put(
                f"/api/v1/servers/{server.id}/maintenance", json={"reason": "x"}
            )
            assert viewer_resp.status_code == 403

            await admin.post("/api/v1/auth/login", json={"username": "a", "password": "x"})
            admin_resp = await admin.put(
                f"/api/v1/servers/{server.id}/maintenance", json={"reason": "x"}
            )
            assert admin_resp.status_code == 200
            assert admin_resp.json()["maintenance"]["enabled"] is True

            await mongo.db["servers"].delete_many({})

    async def test_viewer_can_still_read_and_filter_by_maintenance(self) -> None:
        viewer_app = _auth_enabled_app(Role.VIEWER)
        async with (
            AsyncClient(transport=ASGITransport(app=viewer_app), base_url="http://test") as viewer,
            viewer_app.router.lifespan_context(viewer_app),
        ):
            await viewer.post("/api/v1/auth/login", json={"username": "v", "password": "x"})
            resp = await viewer.get("/api/v1/servers?maintenance=true")
            assert resp.status_code == 200


class TestApiTokens:
    async def test_admin_token_can_write_viewer_token_cannot(self) -> None:
        app = _auth_enabled_app(
            LoginResult.NO_PERMISSION,
            api_token_admin=SecretStr("admin-token"),
            api_token_viewer=SecretStr("viewer-token"),
        )
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            settings: Settings = get_settings()
            mongo: MongoClientHolder = app.state.mongo
            await mongo.db["servers"].delete_many({})
            repo = MongoServerRepository(mongo, cursor_secret=settings.cursor_secret)
            server = await repo.upsert(_make_server("srv-token-gate"))

            viewer_headers = {"Authorization": "Bearer viewer-token"}
            assert (await client.get("/api/v1/servers", headers=viewer_headers)).status_code == 200
            viewer_write = await client.put(
                f"/api/v1/servers/{server.id}/maintenance",
                json={"reason": "x"},
                headers=viewer_headers,
            )
            assert viewer_write.status_code == 403

            admin_headers = {"Authorization": "Bearer admin-token"}
            admin_write = await client.put(
                f"/api/v1/servers/{server.id}/maintenance",
                json={"reason": "x"},
                headers=admin_headers,
            )
            assert admin_write.status_code == 200

            await mongo.db["servers"].delete_many({})

    async def test_an_unrecognized_token_is_401(self) -> None:
        app = _auth_enabled_app(LoginResult.NO_PERMISSION, api_token_admin=SecretStr("admin-token"))
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.get(
                "/api/v1/servers", headers={"Authorization": "Bearer not-a-real-token"}
            )
            assert resp.status_code == 401


class TestLoginAuditEvents:
    """Every authenticated login is an audit event, with its role or `NO_PERMISSION` (ADR-0047)."""

    async def _login_and_events(
        self, login_result: object, username: str
    ) -> tuple[int, list[dict[str, Any]]]:
        app = _auth_enabled_app(login_result)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            mongo: MongoClientHolder = app.state.mongo
            await mongo.db["audit_events"].delete_many({"actor.id": username.strip().lower()})
            resp = await client.post(
                "/api/v1/auth/login", json={"username": username, "password": "x"}
            )
            docs = (
                await mongo.db["audit_events"]
                .find({"actor.id": username.strip().lower()})
                .to_list(10)
            )
            await mongo.db["audit_events"].delete_many({"actor.id": username.strip().lower()})
            return resp.status_code, docs

    @pytest.mark.parametrize("role", [Role.ADMIN, Role.VIEWER, Role.AUDITOR])
    async def test_a_successful_login_records_who_and_their_role(self, role: Role) -> None:
        status, docs = await self._login_and_events(role, "Audit.Login.Ok")

        assert status == 200
        assert len(docs) == 1
        event = docs[0]
        assert event["event_type"] == "LOGIN_SUCCEEDED"
        assert event["actor"]["id"] == "audit.login.ok"
        assert event["actor"]["type"] == "USER"
        assert event["actor"]["role"] == role.value
        assert event["data"] == {"user": "audit.login.ok", "role": role.value}

    async def test_a_login_without_permission_is_recorded_as_denied(self) -> None:
        status, docs = await self._login_and_events(LoginResult.NO_PERMISSION, "audit.login.nope")

        assert status == 403
        assert len(docs) == 1
        event = docs[0]
        assert event["event_type"] == "LOGIN_DENIED"
        assert event["actor"]["id"] == "audit.login.nope"
        assert event["actor"]["role"] is None
        assert event["data"] == {"user": "audit.login.nope", "role": "NO_PERMISSION"}

    async def test_a_wrong_password_writes_nothing(self) -> None:
        """An unauthenticated caller must not be able to grow the audit trail."""
        status, docs = await self._login_and_events(None, "audit.login.wrongpw")

        assert status == 401
        assert docs == []

    async def test_a_failing_audit_write_never_blocks_the_login(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("mongo is down")

        monkeypatch.setattr(auth_module.AuditService, "record", _boom)
        app = _auth_enabled_app(Role.ADMIN)
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            app.router.lifespan_context(app),
        ):
            resp = await client.post("/api/v1/auth/login", json={"username": "u", "password": "x"})

        assert resp.status_code == 200
