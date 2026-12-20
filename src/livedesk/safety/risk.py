"""Permissions and risk classification (ARCHITECTURE §7, D-012).

Risk is computed from the **live** target, never from the model's description:

* for a click, the element the surface itself reports at the point (a real hit test);
* for typing, the element that actually has focus;
* for navigation, the URL against the origin allowlist.

Classes:

* ``SAFE``: reversible and local. May run without approval in
  ``CONTROLLED_AUTONOMOUS``.
* ``SENSITIVE``: consequential (delete, send, pay, submit a non-search form,
  secret-looking text). Always needs explicit approval, in every mode.
* ``FORBIDDEN``: never executed (typing into password or payment fields, leaving the
  allowlist, ``javascript:`` or ``file:`` URLs, a link off the allowlist).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from livedesk.actions.schemas import Click, ModelAction, Navigate, PressKey, TypeText
from livedesk.adapters.computer import ElementInfo


class RiskClass(StrEnum):
    SAFE = "safe"
    SENSITIVE = "sensitive"
    FORBIDDEN = "forbidden"


_SENSITIVE_WORDS = re.compile(
    r"\b(delete|remove|erase|destroy|send|submit|pay|payment|buy|purchase|order|checkout|"
    r"transfer|confirm|publish|post|share|sign ?out|log ?out|unsubscribe|cancel|reset|"
    r"password|install|download|upload|accept terms)\b",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|\b(?:\d[ -]?){13,19}\b|-----BEGIN|password\s*[:=])",
    re.IGNORECASE,
)


class PermissionManager:
    """Origin allowlist. Default: the local sandbox only."""

    def __init__(self, allowed_origins: tuple[str, ...] = ("sandbox://",)) -> None:
        # "scheme://" allows a whole scheme (the synthetic sandbox); otherwise an
        # origin such as "http://127.0.0.1:8765" (a prefix must end at "/" so that
        # ":87650" or ".evil.com" cannot match).
        self.allowed_origins = tuple(
            o if o.endswith("://") else o.rstrip("/") for o in allowed_origins
        )

    def url_allowed(self, url: str) -> bool:
        if urlsplit(url).scheme in ("javascript", "file", "data", "chrome", "about", "blob"):
            return False
        for o in self.allowed_origins:
            if o.endswith("://"):
                if url.startswith(o):
                    return True
            elif url == o or url.startswith(o + "/") or url.startswith(o + "?"):
                return True
        return False


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    risk: RiskClass
    reasons: tuple[str, ...] = ()

    @property
    def forbidden(self) -> bool:
        return self.risk is RiskClass.FORBIDDEN


def assess(
    action: ModelAction,
    *,
    target: ElementInfo | None,
    focused: ElementInfo | None,
    current_url: str,
    perms: PermissionManager,
) -> RiskAssessment:
    reasons: list[str] = []
    risk = RiskClass.SAFE

    def escalate(to: RiskClass, why: str) -> None:
        nonlocal risk
        order = list(RiskClass)
        if order.index(to) > order.index(risk):
            risk = to
        reasons.append(why)

    match action:
        case Click():
            if target is not None:
                if target.href is not None and not perms.url_allowed(target.href):
                    escalate(RiskClass.FORBIDDEN, f"link leaves the allowlist: {target.href}")
                # Focusing an input is harmless (typing into it is assessed separately);
                # label keywords escalate controls that *do* something when clicked.
                if not target.editable and _SENSITIVE_WORDS.search(target.label):
                    escalate(RiskClass.SENSITIVE, f"control labelled {target.label!r}")
                if (
                    target.in_form
                    and target.role == "button"
                    and target.form_action not in (None, "search")
                ):
                    escalate(RiskClass.SENSITIVE, f"submits form {target.form_action!r}")
        case TypeText(text=text):
            if focused is not None and focused.sensitive_input:
                escalate(RiskClass.FORBIDDEN, "typing into a password/payment field")
            if _SECRET_TEXT.search(text):
                escalate(RiskClass.SENSITIVE, "text looks like a secret or card number")
        case PressKey(key="Enter"):
            if (
                focused is not None
                and focused.in_form
                and focused.form_action
                not in (
                    None,
                    "search",
                )
            ):
                escalate(RiskClass.SENSITIVE, f"Enter submits form {focused.form_action!r}")
        case Navigate(url=url):
            if not perms.url_allowed(url):
                escalate(RiskClass.FORBIDDEN, f"URL not on the allowlist: {url}")
        case _:
            pass
    if not perms.url_allowed(current_url):
        escalate(RiskClass.FORBIDDEN, f"surface is off the allowlist: {current_url}")
    return RiskAssessment(risk, tuple(reasons))
