"""Server configuration: provider URLs, redaction, refusing unsafe setups (P10)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
from fastapi.testclient import TestClient

from livedesk.server.app import create_app
from livedesk.server.settings import ServerSettings, normalize_database_url, redact_url


def test_provider_database_urls_are_normalised_for_asyncpg() -> None:
    assert (normalize_database_url("postgres://u:p@db.internal:5432/app?sslmode=disable")
            == "postgresql+asyncpg://u:p@db.internal:5432/app?ssl=disable")  # fmt: skip
    assert normalize_database_url("postgresql://u@h/d") == "postgresql+asyncpg://u@h/d"
    sqlite = "sqlite+aiosqlite:///./x.db"
    assert normalize_database_url(sqlite) == sqlite


def test_database_url_comes_from_either_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIVEDESK_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h/d")
    assert ServerSettings().database_url == "postgresql+asyncpg://u:p@h/d"
    monkeypatch.setenv("LIVEDESK_DATABASE_URL", "sqlite+aiosqlite:///./a.db")
    assert ServerSettings().database_url == "sqlite+aiosqlite:///./a.db"  # explicit wins


def test_the_password_never_appears_in_the_logged_summary() -> None:
    url = "postgresql+asyncpg://livedesk:s3cr3t-pa55@db:5432/app"
    assert redact_url(url) == "postgresql+asyncpg://livedesk:***@db:5432/app"
    summary = ServerSettings(database_url=url).summary()
    assert "s3cr3t-pa55" not in repr(summary)


def ok(**kw: object) -> ServerSettings:
    return ServerSettings(**{"allowed_origins": ("https://desk.example.com",),  # type: ignore[arg-type]
                             "insecure_cookies": False, "model": "mock", **kw})  # fmt: skip


def test_a_safe_production_configuration_has_no_problems() -> None:
    assert ok().problems() == []
    assert ok(allowed_origins=("http://localhost:8000",), insecure_cookies=True).problems() == []


@pytest.mark.parametrize(("kw", "needle"), [
    ({"allowed_origins": ()}, "empty"),
    ({"allowed_origins": ("desk.example.com",)}, "must look like"),
    ({"allowed_origins": ("https://desk.example.com/app",)}, "must look like"),
    ({"allowed_origins": ("http://desk.example.com",)}, "plain http"),
    ({"insecure_cookies": True}, "local http only"),
    ({"model": "anthropic"}, "LIVEDESK_BUDGET_USD"),
    ({"max_sessions_per_user": 0}, "at least 1"),
    ({"client_ip_header": "x-ip: evil"}, "header name"),
])  # fmt: skip
def test_unsafe_configurations_are_refused(
    kw: dict[str, object], needle: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LIVEDESK_BUDGET_USD", raising=False)
    problems = ok(**kw).problems()
    assert any(needle in p for p in problems), problems


def test_the_throttle_keys_on_the_trusted_client_ip_header(tmp_path: object) -> None:
    """Behind an edge proxy every request comes from the proxy: without the header,
    one attacker would lock everyone out (or nobody, with a spoofed XFF)."""
    import asyncio

    from livedesk.server.db import Store

    url = f"sqlite+aiosqlite:///{tmp_path}/t.db"

    async def setup() -> None:
        s = Store.from_url(url)
        await s.create_all()
        await s.close()

    asyncio.run(setup())
    st = ok(database_url=url, client_ip_header="fly-client-ip")
    origin = {"origin": "https://desk.example.com"}
    with TestClient(create_app(st), base_url="https://testserver") as c:

        def attempt(ip: str, user: str) -> int:
            body = {"username": user, "password": "wrong password!!"}
            return c.post("/api/v1/auth/login", json=body,
                          headers={**origin, "fly-client-ip": ip}).status_code  # fmt: skip

        for i in range(5):
            assert attempt("203.0.113.9", f"user{i}") == 401  # different users, same client
        assert attempt("203.0.113.9", "someone-else") == 429  # that client is throttled
        assert attempt("198.51.100.7", "someone-else") == 401  # another client is not
