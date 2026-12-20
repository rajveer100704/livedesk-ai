"""The v0.2 benchmark harness records provenance honestly and never leaks secrets."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from livedesk.evaluation import suite
from livedesk.evaluation.provenance import provenance
from livedesk.evaluation.report import stats
from livedesk.evaluation.resources import ResourceSampler, tree_pss_bytes, tree_usage
from livedesk.evaluation.voice_eval import COMMANDS, intent_of


def test_provenance_names_variables_but_never_records_their_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LIVEDESK_METRICS_TOKEN", "tok-should-not-appear-0123456789")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-appear")
    p = provenance(seed=7)
    text = json.dumps(p)
    assert "should-not-appear" not in text
    assert "LIVEDESK_METRICS_TOKEN" in p["livedesk_env_set"] and p["anthropic_key_present"]
    assert p["seed"] == 7 and p["machine"]["logical_cpus"] == os.cpu_count()
    assert len(p["git"]["commit"] or "") in (0, 40)


def test_stats_reports_p99_by_nearest_rank() -> None:
    s = stats([float(x) for x in range(1, 201)])
    assert (s["p50"], s["p95"], s["p99"], s["n"]) == (100.0, 190.0, 198.0, 200)
    assert stats([5.0, 1.0])["p99"] == 5.0  # small n: p99 is the max


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="Linux /proc only")
def test_resource_sampling_sees_this_process() -> None:
    cpu, rss, n = tree_usage()
    assert cpu > 0 and rss > 10 * 2**20 and n >= 1
    assert (tree_pss_bytes() or 0) > 0
    with ResourceSampler(0.05) as r:
        sum(i * i for i in range(2_000_000))
    s = r.summary()
    assert s["available"] and s["samples"] >= 1 and s["cpu_s"] > 0


def test_every_voice_command_has_a_clear_reference_intent() -> None:
    for c in COMMANDS:
        intent, slot = intent_of(c.text)
        assert intent in ("open", "search") and slot, c.text
    assert intent_of("Search for Keep Flights to Lisbon.") == ("search", "keep flights to lisbon")
    assert intent_of("search for cheap flights to lisbon")[1] == "cheap flights to lisbon"
    assert intent_of("hello there") == ("none", "")


def test_suite_refuses_a_dirty_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(suite, "git_state", lambda: {"dirty": True, "commit": "x" * 40})
    with pytest.raises(SystemExit, match="uncommitted"):
        suite.run(tmp_path, quick=True, only=None, allow_dirty=False)
    assert not any(tmp_path.iterdir())


def test_suite_keeps_categories_apart_and_records_what_cannot_run() -> None:
    cats = {s["category"] for s in suite.steps(quick=True)}
    assert cats <= {"A", "B", "D"}
    assert set(suite.NOT_RUN) == {"C", "E", "F"}
    for s in suite.steps(quick=False):
        assert s["ablation"]
