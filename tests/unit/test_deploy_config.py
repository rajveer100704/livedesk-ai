"""Deployment files keep their security properties (P10). Static: no Docker needed."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\b")


def test_dockerfile_is_pinned_non_root_and_supervised() -> None:
    text = (ROOT / "Dockerfile").read_text()
    froms = re.findall(r"^FROM\s+(\S+)", text, re.M)
    assert froms and all(DIGEST.search(f) for f in froms), froms
    users = re.findall(r"^USER\s+(\S+)", text, re.M)
    assert users and users[-1].split(":")[0] not in ("0", "root")
    assert re.search(r"^HEALTHCHECK\b", text, re.M)
    assert re.search(r'^ENTRYPOINT \["tini", "--"\]', text, re.M)  # reaps Chromium children
    assert "--locked" in text and "--no-dev" in text
    assert not re.search(r"^ADD\s", text, re.M)
    assert re.search(r"apt-get install[^;]*tini=\S+", text)  # apt packages pinned


def test_dockerignore_is_an_allowlist_that_cannot_ship_secrets() -> None:
    lines = [ln.strip() for ln in (ROOT / ".dockerignore").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]  # fmt: skip
    assert lines[0] == "*"
    allowed = {ln[1:] for ln in lines if ln.startswith("!")}
    assert allowed <= {"pyproject.toml", "uv.lock", "README.md", "LICENSE", "NOTICE", "src/"}


def test_compose_is_hardened_and_keeps_the_database_private() -> None:
    yaml = pytest.importorskip("yaml")
    text = (ROOT / "compose.yaml").read_text()
    doc = yaml.safe_load(text)
    svc = doc["services"]
    assert DIGEST.search(svc["db"]["image"])
    assert "${POSTGRES_PASSWORD:?" in text  # required, never defaulted
    for value in re.findall(r"^\s+POSTGRES_PASSWORD:\s*(\S+)", text, re.M):  # YAML keys
        assert value.startswith("${"), value  # interpolated, never a literal password
    for name in ("app", "migrate"):
        s = svc[name]
        assert s["read_only"] is True and s["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in s["security_opt"]
    assert all(p.startswith("127.0.0.1:") for p in svc["app"]["ports"])
    assert "ports" not in svc["db"] and doc["networks"]["backend"]["internal"] is True
    assert svc["app"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"


def test_fly_config_passes_the_servers_own_startup_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi", reason="optional 'server' extra not installed")
    from livedesk.server.settings import ServerSettings

    fly = tomllib.loads((ROOT / "fly.toml").read_text())
    assert fly["deploy"]["release_command"] == "livedesk db upgrade"
    assert fly["http_service"]["force_https"] is True
    assert fly["kill_signal"] == "SIGTERM" and fly["kill_timeout"] >= 25
    for key in list(__import__("os").environ):
        if key.startswith("LIVEDESK_"):
            monkeypatch.delenv(key)
    for key, value in fly["env"].items():
        monkeypatch.setenv(key, value)
    st = ServerSettings()
    assert st.problems() == []
    assert not st.insecure_cookies and st.client_ip_header == "fly-client-ip"
    assert all(o.startswith("https://") for o in st.allowed_origins)


def test_env_example_documents_every_variable_and_holds_no_secret() -> None:
    example = (ROOT / ".env.example").read_text()
    used: set[str] = set()
    for path in [*(ROOT / "src/livedesk/server").rglob("*.py"), ROOT / "src/livedesk/cli.py",
                 ROOT / "src/livedesk/adapters/browser.py",
                 ROOT / "src/livedesk/inference/usage.py"]:  # fmt: skip
        used |= set(re.findall(r'"(LIVEDESK_[A-Z_]+)"', path.read_text()))
    missing = {v for v in used if v not in example and v != "LIVEDESK_BROWSER_LIBS"}
    assert not missing, f".env.example lacks {sorted(missing)}"
    assert re.search(r"^POSTGRES_PASSWORD=$", example, re.M)
    for secret in ("ANTHROPIC_API_KEY", "LIVEDESK_METRICS_TOKEN"):
        assert not re.search(rf"^{secret}=\S", example, re.M), secret
