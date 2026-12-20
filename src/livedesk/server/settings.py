"""Server configuration, from the environment only (never from files in the repo)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


def _origins() -> tuple[str, ...]:
    raw = os.environ.get("LIVEDESK_ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000")
    return tuple(o.strip().rstrip("/") for o in raw.split(",") if o.strip())


def normalize_database_url(url: str) -> str:
    """Accept the URL forms that hosting providers hand out, for SQLAlchemy and asyncpg.

    ``postgres://`` and ``postgresql://`` (Fly, Heroku-style) become
    ``postgresql+asyncpg://``, and libpq's ``sslmode`` becomes asyncpg's ``ssl``.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql", "postgresql+asyncpg"):
        return url
    query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        query.append(("ssl", v) if k == "sslmode" else (k, v))
    return urlunsplit(parts._replace(scheme="postgresql+asyncpg", query=urlencode(query)))


def redact_url(url: str) -> str:
    """The URL with any password replaced, for logs and diagnostics."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return urlunsplit(parts._replace(netloc=netloc))


def _database_url() -> str:
    raw = (os.environ.get("LIVEDESK_DATABASE_URL") or os.environ.get("DATABASE_URL")
           or "sqlite+aiosqlite:///./livedesk-server.db")  # fmt: skip
    return normalize_database_url(raw)


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


@dataclass(frozen=True)
class ServerSettings:
    # LIVEDESK_DATABASE_URL, else DATABASE_URL (set by e.g. `fly postgres attach`)
    database_url: str = field(default_factory=_database_url)
    # Browser origins allowed to make state-changing requests and open WebSockets.
    allowed_origins: tuple[str, ...] = field(default_factory=_origins)
    # Cookies are Secure unless this is set (plain-http local development only).
    insecure_cookies: bool = field(
        default_factory=lambda: _bool("LIVEDESK_INSECURE_COOKIES", False)
    )
    session_ttl_s: int = field(
        default_factory=lambda: int(os.environ.get("LIVEDESK_SESSION_TTL_S", 12 * 3600))
    )
    session_idle_s: int = field(
        default_factory=lambda: int(os.environ.get("LIVEDESK_SESSION_IDLE_S", 2 * 3600))
    )
    surface: Literal["synthetic", "browser"] = field(
        default_factory=lambda: (
            "browser" if os.environ.get("LIVEDESK_SURFACE") == "browser" else "synthetic"
        )
    )
    # "mock" is a rule-based planner, labelled as such everywhere; "anthropic" is billed.
    model: Literal["mock", "anthropic"] = field(
        default_factory=lambda: (
            "anthropic" if os.environ.get("LIVEDESK_SERVER_MODEL") == "anthropic" else "mock"
        )
    )
    # typed instructions per agent session per minute (a burst of the same size); each
    # one can start model inference, which a real model bills
    instructions_per_minute: int = field(
        default_factory=lambda: int(os.environ.get("LIVEDESK_INSTRUCTIONS_PER_MINUTE", 20))
    )
    max_agent_sessions: int = field(
        default_factory=lambda: int(os.environ.get("LIVEDESK_MAX_AGENT_SESSIONS", 4))
    )
    max_sessions_per_user: int = field(
        default_factory=lambda: int(os.environ.get("LIVEDESK_MAX_SESSIONS_PER_USER", 1))
    )
    agent_max_duration_s: float = field(
        default_factory=lambda: float(os.environ.get("LIVEDESK_AGENT_MAX_DURATION_S", 1800))
    )
    # Proxies whose X-Forwarded-For is trusted for the client address (the login
    # throttle keys on it). Only list your own reverse proxy / load balancer.
    forwarded_allow_ips: str = field(
        default_factory=lambda: os.environ.get("LIVEDESK_FORWARDED_ALLOW_IPS", "127.0.0.1")
    )
    # A header set by your edge proxy with the real client address (on Fly.io:
    # "fly-client-ip"). The login throttle keys on it. Never set this unless the
    # proxy always overwrites it, or clients could choose their own address.
    client_ip_header: str = field(
        default_factory=lambda: os.environ.get("LIVEDESK_CLIENT_IP_HEADER", "").strip().lower()
    )
    # Browser sessions: "context" (one shared Chromium, a context each, D-037) or
    # "process" (a Chromium each). Neither is a container boundary (docs/SECURITY.md).
    browser_isolation: Literal["context", "process"] = field(
        default_factory=lambda: (
            "process" if os.environ.get("LIVEDESK_BROWSER_ISOLATION") == "process" else "context"
        )
    )
    # Bearer token for GET /metrics (monitoring). Unset: /metrics answers 404.
    metrics_token: str = field(default_factory=lambda: os.environ.get("LIVEDESK_METRICS_TOKEN", ""))
    login_max_failures: int = 5
    login_window_s: int = 900

    def problems(self) -> list[str]:
        """Configuration that must not run. ``livedesk serve`` refuses to start on any."""
        out: list[str] = []
        if not self.allowed_origins:
            out.append("LIVEDESK_ALLOWED_ORIGINS is empty: no browser could use the server")
        for origin in self.allowed_origins:
            parts = urlsplit(origin)
            if parts.scheme not in ("http", "https") or not parts.netloc or parts.path:
                out.append(f"allowed origin {origin!r} must look like https://host[:port]")
            elif (parts.scheme == "http" and not self.insecure_cookies
                  and parts.hostname not in _LOCAL_HOSTS):  # fmt: skip
                out.append(f"allowed origin {origin!r} is plain http: browsers will not send "
                           "the Secure cookie; serve it over https")  # fmt: skip
        if self.insecure_cookies and any(
            urlsplit(o).hostname not in _LOCAL_HOSTS for o in self.allowed_origins
        ):
            out.append("LIVEDESK_INSECURE_COOKIES is for local http only, but a non-local "
                       "origin is allowed")  # fmt: skip
        if self.model == "anthropic" and not os.environ.get("LIVEDESK_BUDGET_USD"):
            out.append("LIVEDESK_SERVER_MODEL=anthropic makes billed calls: set "
                       "LIVEDESK_BUDGET_USD explicitly")  # fmt: skip
        if self.metrics_token and len(self.metrics_token) < 24:
            out.append("LIVEDESK_METRICS_TOKEN must be at least 24 characters")
        if self.max_sessions_per_user < 1 or self.max_agent_sessions < 1:
            out.append("session limits must be at least 1")
        if self.instructions_per_minute < 1:
            out.append("LIVEDESK_INSTRUCTIONS_PER_MINUTE must be at least 1")
        if self.client_ip_header and not all(
            c.isalnum() or c == "-" for c in self.client_ip_header
        ):
            out.append("LIVEDESK_CLIENT_IP_HEADER must be a header name")
        return out

    def summary(self) -> dict[str, object]:
        """The effective configuration, safe to log (the database password is masked)."""
        return {
            "database_url": redact_url(self.database_url),
            "allowed_origins": list(self.allowed_origins),
            "insecure_cookies": self.insecure_cookies,
            "surface": self.surface, "browser_isolation": self.browser_isolation,
            "model": self.model, "max_agent_sessions": self.max_agent_sessions,
            "max_sessions_per_user": self.max_sessions_per_user,
            "instructions_per_minute": self.instructions_per_minute,
            "agent_max_duration_s": self.agent_max_duration_s,
            "session_ttl_s": self.session_ttl_s, "session_idle_s": self.session_idle_s,
            "forwarded_allow_ips": self.forwarded_allow_ips,
            "client_ip_header": self.client_ip_header or None,
            "metrics_endpoint": bool(self.metrics_token),
        }  # fmt: skip
