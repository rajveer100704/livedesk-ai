"""Persistence: schema and an async store (SQLAlchemy Core; PostgreSQL or SQLite).

PostgreSQL (``postgresql+asyncpg://``) is the production database. SQLite
(``sqlite+aiosqlite://``) is for local use and tests. The schema is created by
Alembic migrations (``server/migrations``); ``create_all`` exists only for tests.

What is stored, and what is not (see docs/PRIVACY.md):

* users: username and a scrypt password hash, never the password;
* auth sessions: a SHA-256 *hash* of the session token, never the token;
* agent sessions: owner, surface, model, start and end, and why it ended;
* audit events: the hash-chained audit records of each agent session (actions,
  approvals, safety events).

No audio, screenshots or website credentials are stored.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", String(36), primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("disabled", Boolean, nullable=False, default=False),
)  # fmt: skip

auth_sessions = Table(
    "auth_sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Index("ix_auth_sessions_user", "user_id"),
)  # fmt: skip

agent_sessions = Table(
    "agent_sessions", metadata,
    Column("id", String(36), primary_key=True),
    Column("user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("surface", String(16), nullable=False),
    Column("model", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True)),
    Column("end_reason", String(200)),
    Index("ix_agent_sessions_user", "user_id", "created_at"),
)  # fmt: skip

audit_events = Table(
    "audit_events", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True,
           autoincrement=True),
    Column("agent_session_id", String(36),
           ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("event", String(64), nullable=False),
    Column("record", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("agent_session_id", "seq", name="uq_audit_session_seq"),
)  # fmt: skip


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _aware(t: dt.datetime) -> dt.datetime:
    return t if t.tzinfo is not None else t.replace(tzinfo=dt.UTC)  # SQLite drops tzinfo


@dataclass(frozen=True, slots=True)
class User:
    id: str
    username: str
    password_hash: str
    disabled: bool


@dataclass(frozen=True, slots=True)
class AgentSessionRow:
    id: str
    user_id: str
    surface: str
    model: str
    created_at: dt.datetime
    ended_at: dt.datetime | None
    end_reason: str | None


class Store:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    @classmethod
    def from_url(cls, url: str) -> Store:
        return cls(create_async_engine(url, pool_pre_ping=True))

    async def create_all(self) -> None:
        """Tests only; deployments use the Alembic migrations."""
        async with self.engine.begin() as conn:
            await conn.run_sync(metadata.create_all)

    async def ping(self) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(select(1))

    async def close(self) -> None:
        await self.engine.dispose()

    # -- users ---------------------------------------------------------------------------

    async def create_user(self, username: str, password_hash: str) -> str:
        uid = str(uuid.uuid4())
        async with self.engine.begin() as conn:
            await conn.execute(insert(users).values(
                id=uid, username=username, password_hash=password_hash,
                created_at=utcnow(), disabled=False))  # fmt: skip
        return uid

    async def user_by_name(self, username: str) -> User | None:
        async with self.engine.connect() as conn:
            row = (await conn.execute(
                select(users).where(users.c.username == username))).first()  # fmt: skip
        return User(row.id, row.username, row.password_hash, row.disabled) if row else None

    async def set_password(self, username: str, password_hash: str) -> bool:
        async with self.engine.begin() as conn:
            res = await conn.execute(update(users).where(users.c.username == username)
                                     .values(password_hash=password_hash))  # fmt: skip
            await conn.execute(delete(auth_sessions).where(auth_sessions.c.user_id.in_(
                select(users.c.id).where(users.c.username == username))))  # fmt: skip
        return bool(res.rowcount)

    # -- auth sessions -------------------------------------------------------------------

    async def create_auth_session(self, token_hash: str, user_id: str, ttl_s: int) -> None:
        now = utcnow()
        async with self.engine.begin() as conn:
            await conn.execute(insert(auth_sessions).values(
                token_hash=token_hash, user_id=user_id, created_at=now,
                expires_at=now + dt.timedelta(seconds=ttl_s), last_seen_at=now))  # fmt: skip

    async def resolve_auth_session(self, token_hash: str, idle_s: int) -> User | None:
        """The user for a live session, refreshing its last-seen time; None otherwise."""
        now = utcnow()
        async with self.engine.begin() as conn:
            row = (await conn.execute(
                select(auth_sessions, users.c.username, users.c.password_hash, users.c.disabled)
                .join(users, users.c.id == auth_sessions.c.user_id)
                .where(auth_sessions.c.token_hash == token_hash))).first()  # fmt: skip
            if row is None:
                return None
            if (row.disabled or _aware(row.expires_at) <= now
                    or (now - _aware(row.last_seen_at)).total_seconds() > idle_s):  # fmt: skip
                await conn.execute(delete(auth_sessions)
                                   .where(auth_sessions.c.token_hash == token_hash))  # fmt: skip
                return None
            await conn.execute(update(auth_sessions)
                               .where(auth_sessions.c.token_hash == token_hash)
                               .values(last_seen_at=now))  # fmt: skip
        return User(row.user_id, row.username, row.password_hash, row.disabled)

    async def delete_auth_session(self, token_hash: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                delete(auth_sessions).where(auth_sessions.c.token_hash == token_hash)
            )

    async def purge_expired_auth_sessions(self) -> int:
        async with self.engine.begin() as conn:
            res = await conn.execute(
                delete(auth_sessions).where(auth_sessions.c.expires_at <= utcnow())
            )
        return int(res.rowcount or 0)

    async def purge_ended_before(self, cutoff: dt.datetime) -> tuple[int, int]:
        """Delete agent sessions that ended before ``cutoff``, with their audit trail.

        Live sessions are never touched. Returns (sessions, audit events) deleted.
        Explicit deletes rather than ON DELETE CASCADE, which SQLite skips unless
        foreign keys are enabled."""
        ended = select(agent_sessions.c.id).where(
            agent_sessions.c.ended_at.is_not(None), agent_sessions.c.ended_at < cutoff
        )
        async with self.engine.begin() as conn:
            ev = await conn.execute(
                delete(audit_events).where(audit_events.c.agent_session_id.in_(ended))
            )
            ss = await conn.execute(delete(agent_sessions).where(agent_sessions.c.id.in_(ended)))
        return int(ss.rowcount or 0), int(ev.rowcount or 0)

    # -- agent sessions and audit ----------------------------------------------------------

    async def create_agent_session(self, sid: str, user_id: str, surface: str, model: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(insert(agent_sessions).values(
                id=sid, user_id=user_id, surface=surface, model=model,
                created_at=utcnow()))  # fmt: skip

    async def end_agent_session(self, sid: str, reason: str) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(agent_sessions)
                               .where(agent_sessions.c.id == sid,
                                      agent_sessions.c.ended_at.is_(None))
                               .values(ended_at=utcnow(), end_reason=reason[:200]))  # fmt: skip

    async def end_orphaned_agent_sessions(self) -> int:
        """At startup: sessions left open by a crash or restart can no longer run."""
        async with self.engine.begin() as conn:
            res = await conn.execute(update(agent_sessions)
                                     .where(agent_sessions.c.ended_at.is_(None))
                                     .values(ended_at=utcnow(),
                                             end_reason="server restarted"))  # fmt: skip
        return int(res.rowcount or 0)

    async def agent_sessions_for(self, user_id: str, limit: int = 50) -> list[AgentSessionRow]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(
                select(agent_sessions).where(agent_sessions.c.user_id == user_id)
                .order_by(agent_sessions.c.created_at.desc()).limit(limit))).all()  # fmt: skip
        return [AgentSessionRow(r.id, r.user_id, r.surface, r.model, _aware(r.created_at),
                                _aware(r.ended_at) if r.ended_at else None, r.end_reason)
                for r in rows]  # fmt: skip

    async def owns_agent_session(self, sid: str, user_id: str) -> bool:
        async with self.engine.connect() as conn:
            query = select(agent_sessions.c.id).where(
                agent_sessions.c.id == sid, agent_sessions.c.user_id == user_id
            )
            row = (await conn.execute(query)).first()
        return row is not None

    async def append_audit(self, sid: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        now = utcnow()
        async with self.engine.begin() as conn:
            await conn.execute(insert(audit_events), [
                {"agent_session_id": sid, "seq": int(r["seq"]), "event": str(r["event"])[:64],
                 "record": r, "created_at": now} for r in records])  # fmt: skip

    async def audit_for(self, sid: str, user_id: str, limit: int = 500) -> list[dict[str, Any]]:
        """Audit records of one agent session, only if ``user_id`` owns it."""
        async with self.engine.connect() as conn:
            rows = (await conn.execute(
                select(audit_events.c.record)
                .join(agent_sessions, agent_sessions.c.id == audit_events.c.agent_session_id)
                .where(audit_events.c.agent_session_id == sid,
                       agent_sessions.c.user_id == user_id)
                .order_by(audit_events.c.seq).limit(limit))).all()  # fmt: skip
        return [dict(r.record) for r in rows]
