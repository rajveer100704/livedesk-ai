"""CLI for the control plane: ``livedesk serve``, ``livedesk db``, ``livedesk admin``.

Passwords are never taken from the command line (shell history, process list):
they are prompted for, or read from stdin with ``--password-stdin``.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from livedesk.server.settings import ServerSettings


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    s = sub.add_parser("serve", help="run the multi-user control plane (extra 'server')")
    s.add_argument("--host", default="127.0.0.1",
                   help="interface to bind (default: localhost only)")  # fmt: skip
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--migrate", action="store_true",
                   help="apply database migrations before starting")  # fmt: skip

    d = sub.add_parser("db", help="database schema migrations")
    d.add_argument("action", choices=["upgrade", "current"])

    a = sub.add_parser("admin", help="manage user accounts")
    asub = a.add_subparsers(dest="admin_cmd", required=True)
    for name, text in (("create-user", "create an account"), ("set-password", "reset a password")):
        c = asub.add_parser(name, help=text)
        c.add_argument("username")
        c.add_argument("--password-stdin", action="store_true",
                       help="read the password from stdin instead of prompting")  # fmt: skip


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
    from livedesk.server.settings import ServerSettings

    st = ServerSettings()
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
        )  # fmt: skip
        return 0
    return 2


async def _admin(args: argparse.Namespace, st: ServerSettings) -> int:
    from livedesk.server.auth import check_password_policy, hash_password
    from livedesk.server.db import Store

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
