"""Server configuration, from the environment only (never from files in the repo)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


def _origins() -> tuple[str, ...]:
    raw = os.environ.get("LIVEDESK_ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000")
    return tuple(o.strip().rstrip("/") for o in raw.split(",") if o.strip())


@dataclass(frozen=True)
class ServerSettings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "LIVEDESK_DATABASE_URL", "sqlite+aiosqlite:///./livedesk-server.db"
        )
    )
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
    login_max_failures: int = 5
    login_window_s: int = 900
