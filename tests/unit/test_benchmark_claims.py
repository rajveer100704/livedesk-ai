"""Every committed v0.2 benchmark claim matches its raw data (release gate)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from livedesk.evaluation.metrics import TrialMetrics
from livedesk.evaluation.report import stats, summarize
from livedesk.evaluation.summary import Q, get

RUNS = sorted(p.parent for p in Path("benchmarks/results/v0.2/runs").glob("*/SUMMARY.json"))
pytestmark = pytest.mark.skipif(not RUNS, reason="no committed v0.2 benchmark run")


@pytest.fixture(params=RUNS, ids=[r.name for r in RUNS])
def run(request: pytest.FixtureRequest) -> Path:
    return Path(request.param)


def test_files_match_the_manifest(run: Path) -> None:
    manifest = json.loads((run / "MANIFEST.json").read_text())
    assert manifest, "empty manifest"
    for rel, digest in manifest.items():
        assert hashlib.sha256((run / rel).read_bytes()).hexdigest() == digest, rel


def test_run_names_clean_code_and_no_secret(run: Path) -> None:
    prov = json.loads((run / "provenance.json").read_text())
    assert re.fullmatch(r"[0-9a-f]{40}", prov["git"]["commit"])
    assert prov["git"]["dirty"] is False and not prov["quick"]
    assert prov["commit" if "commit" in prov else "git"]  # present
    assert prov["anthropic_key_present"] is False  # no paid model could have been used
    for path in run.rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            assert not re.search(r"sk-ant-[A-Za-z0-9_-]{8,}", text), path


def test_every_headline_is_its_raw_value(run: Path) -> None:
    summary = json.loads((run / "SUMMARY.json").read_text())
    assert summary["headlines"]
    for h in summary["headlines"]:
        src = h["source"]
        if "[*]" in src:  # a statistic computed from a per-item list
            file, _, path = src.partition("#")
            listkey, _, field = path.partition("[*].")
            raw = [row[field] for row in get(run, f"{file}#{listkey}")]
            expect = {k: v for k, v in stats(raw).items() if k in Q}
        else:
            expect = get(run, src)
            if isinstance(expect, dict):
                expect = {k: expect[k] for k in Q if k in expect}
        assert h["value"] == expect, src


def test_end_to_end_summaries_recompute_from_raw_trials(run: Path) -> None:
    files = sorted(run.glob("A-e2e-*/*/trials.jsonl"))
    assert files, "no raw end-to-end trials"
    for f in files:
        trials = [TrialMetrics(**json.loads(line)) for line in f.read_text().splitlines()]
        comp = json.loads((f.parent / "comparison.json").read_text())
        for sc, d in comp["scenarios"].items():
            for arch in ("sequential", "concurrent"):
                mine = [t for t in trials if t.scenario == sc and t.architecture == arch]
                assert summarize(mine) == d[arch], (f, sc, arch)
