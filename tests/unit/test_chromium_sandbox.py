"""Chromium's sandbox is on by default; switching it off is explicit (v0.2 hardening)."""

from __future__ import annotations

import pytest

from livedesk.adapters.browser import chromium_sandbox, sandbox_hint


def test_on_by_default_and_off_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIVEDESK_CHROMIUM_SANDBOX", raising=False)
    assert chromium_sandbox()
    for off in ("0", "false", "OFF", " no "):
        monkeypatch.setenv("LIVEDESK_CHROMIUM_SANDBOX", off)
        assert not chromium_sandbox()
    monkeypatch.setenv("LIVEDESK_CHROMIUM_SANDBOX", "1")
    assert chromium_sandbox()


def test_a_failed_sandboxed_launch_names_the_explicit_opt_out() -> None:
    hint = sandbox_hint(RuntimeError("No usable sandbox!\ndetails"), sandbox=True)
    assert hint.startswith("No usable sandbox!") and "LIVEDESK_CHROMIUM_SANDBOX=0" in hint
    assert "details" not in hint
    assert sandbox_hint(RuntimeError("boom"), sandbox=False) == "boom"


def test_egress_lockdown_flags_are_on_by_default_and_opt_out_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from livedesk.adapters.browser import browser_egress_args

    monkeypatch.delenv("LIVEDESK_BROWSER_EGRESS_LOCKDOWN", raising=False)
    args = browser_egress_args()
    assert "--proxy-server=socks5://127.0.0.1:1" in args  # a port no unprivileged process can bind
    assert "--proxy-bypass-list=<-loopback>" in args  # loopback is proxied too
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--host-resolver-rules=MAP * ~NOTFOUND" in args
    monkeypatch.setenv("LIVEDESK_BROWSER_EGRESS_LOCKDOWN", "0")
    assert browser_egress_args() == []
