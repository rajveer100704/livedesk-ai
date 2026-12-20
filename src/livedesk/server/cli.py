"""CLI for the control plane: ``livedesk serve``, ``livedesk db``, ``livedesk admin``.

Passwords are never taken from the command line (shell history, process list):
they are prompted for, or read from stdin with ``--password-stdin``.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import sys
from typing import TYPE_CHECKING

log = logging.getLogger("livedesk.server")

if TYPE_CHECKING:
    from livedesk.server.settings import ServerSettings


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    s = sub.add_parser("serve", help="run the multi-user control plane (extra 'server')")
    s.add_argument("--host", default="127.0.0.1",
                   help="interface to bind (default: localhost only)")  # fmt: skip
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--migrate", action="store_true",
                   help="apply database migrations before starting")  # fmt: skip
    s.add_argument("--check", action="store_true",
                   help="check config and database, print both (redacted), exit")  # fmt: skip

    d = sub.add_parser("db", help="database schema migrations")
    d.add_argument("action", choices=["upgrade", "current"])

    a = sub.add_parser("admin", help="manage user accounts")
    asub = a.add_subparsers(dest="admin_cmd", required=True)
    for name, text in (("create-user", "create an account"), ("set-password", "reset a password")):
        c = asub.add_parser(name, help=text)
        c.add_argument("username")
        c.add_argument("--password-stdin", action="store_true",
                       help="read the password from stdin instead of prompting")  # fmt: skip
    p = asub.add_parser("purge", help="delete ended sessions' audit trails older than N days")
    p.add_argument("--older-than-days", type=float, required=True)


def _require_extra() -> None:
    try:
        import fastapi  # noqa: F401
        import sqlalchemy  # noqa: F401
    except ImportError:
        print("the server needs the optional extra: uv sync --extra server", file=sys.stderr)
        raise SystemExit(2) from None


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("password: ")
    if getpass.getpass("again: ") != first:
        raise SystemExit("passwords do not match")
    return first


def _valid_username(name: str) -> str:
    if not (1 <= len(name) <= 64) or not all(c.isalnum() or c in "._-" for c in name):
        raise SystemExit("username: 1-64 characters, letters, digits, '.', '_' or '-'")
    return name


def run(args: argparse.Namespace) -> int:
    _require_extra()
    from sqlalchemy.exc import DBAPIError, OperationalError

    try:
        return _run(args)
    except (DBAPIError, OperationalError, OSError) as exc:
        # one line, no traceback; driver messages carry no password (redact anyway)
        from livedesk.server.settings import ServerSettings, redact_url

        detail = str(getattr(exc, "orig", None) or exc).splitlines()[0][:300]
        url = ServerSettings().database_url
        print(f"database error ({type(exc).__name__}): {detail}\n"
              f"database: {redact_url(url)}", file=sys.stderr)  # fmt: skip
        return 1


def _run(args: argparse.Namespace) -> int:
    from livedesk.server.settings import ServerSettings

    st = ServerSettings()
    if args.cmd == "serve":
        from livedesk.server.observability import install_log_context

        install_log_context()
        problems = st.problems()
        log.info("configuration %s", json.dumps(st.summary(), sort_keys=True))
        if problems:
            for p in problems:
                print(f"configuration error: {p}", file=sys.stderr)
            return 2
    if args.cmd == "db":
        from alembic import command

        from livedesk.server.migrate import alembic_config, upgrade

        if args.action == "upgrade":
            upgrade(st.database_url)
        else:
            command.current(alembic_config(st.database_url))
        return 0
    if args.cmd == "admin":
        return asyncio.run(_admin(args, st))
    if args.cmd == "serve":
        import uvicorn

        from livedesk.server.app import create_app
        from livedesk.server.migrate import upgrade

        if args.check:
            return asyncio.run(_check(st))
        if args.migrate:
            upgrade(st.database_url)
        if st.insecure_cookies and args.host not in ("127.0.0.1", "localhost", "::1"):
            print("warning: insecure cookies on a non-local interface; use TLS in front",
                  file=sys.stderr)  # fmt: skip
        if st.model == "anthropic":
            print("warning: the server model is 'anthropic': every session makes billed calls",
                  file=sys.stderr)  # fmt: skip
        uvicorn.run(
            create_app(st), host=args.host, port=args.port, proxy_headers=True,
            forwarded_allow_ips=st.forwarded_allow_ips, server_header=False, log_level="info",
            timeout_graceful_shutdown=20,  # live sessions stop and flush their audit
            log_config=None,  # uvicorn logs through our redacting handler, with request ids
        )  # fmt: skip
        return 0
    return 2


async def _check(st: ServerSettings) -> int:
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from livedesk.server.db import Store
    from livedesk.server.migrate import alembic_config

    print(json.dumps(st.summary(), indent=1, sort_keys=True))
    store = Store.from_url(st.database_url)
    try:
        async with store.engine.connect() as conn:
            current = await conn.run_sync(
                lambda c: MigrationContext.configure(c).get_current_revision()
            )
    except Exception as exc:
        print(f"database: unreachable ({type(exc).__name__})", file=sys.stderr)
        return 1
    finally:
        await store.close()
    head = ScriptDirectory.from_config(alembic_config(st.database_url)).get_current_head()
    print(f"database: reachable, schema {current or 'empty'} (code expects {head})")
    return 0 if current == head else 1


async def _purge(days: float, st: ServerSettings) -> int:
    import datetime as dt

    from livedesk.server.db import Store

    if days < 0:
        raise SystemExit("--older-than-days must not be negative")
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    store = Store.from_url(st.database_url)
    try:
        sessions, events = await store.purge_ended_before(cutoff)
        tokens = await store.purge_expired_auth_sessions()
    finally:
        await store.close()
    print(f"deleted {sessions} ended agent sessions and {events} audit events ended before "
          f"{cutoff.isoformat(timespec='seconds')}, and {tokens} expired sign-ins")  # fmt: skip
    return 0


async def _admin(args: argparse.Namespace, st: ServerSettings) -> int:
    from livedesk.server.auth import check_password_policy, hash_password
    from livedesk.server.db import Store

    if args.admin_cmd == "purge":
        return await _purge(args.older_than_days, st)

    name = _valid_username(args.username)
    password = _read_password(args.password_stdin)
    try:
        check_password_policy(password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    hashed = await asyncio.to_thread(hash_password, password)
    store = Store.from_url(st.database_url)
    try:
        if args.admin_cmd == "create-user":
            if await store.user_by_name(name) is not None:
                raise SystemExit(f"user {name!r} already exists")
            await store.create_user(name, hashed)
            print(f"created user {name!r}")
        else:
            if not await store.set_password(name, hashed):
                raise SystemExit(f"no user {name!r}")
            print(f"password changed for {name!r}; their sign-ins were ended")
    finally:
        await store.close()
    return 0
