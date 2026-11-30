"""Tests for working_note export and the workflow prompt registration."""

import asyncio
import importlib
import json
import sys
from unittest.mock import patch

import pytest

from beam.note_export import build_working_note, export_working_note
from beam.tools import beam_export_note


@pytest.fixture
def seeded_graph(mini_graph):
    """A mini graph with a survey round, a FAIL state and a discard."""
    graph, label = mini_graph
    from beam.candidate_schema import Candidate
    from beam.enqueue import ingest

    ingest(graph, [
        Candidate(primitives=[{"op": "tune", "tune": {"structure_name": "bulge",
                                                      "param": "n", "toggle": 1,
                                                      "value": 2.0}}],
                  physical_motivation="m", expected_C_prime="c", novelty_claim="n axis",
                  expected_behavior_tag="n_free", pred_bic=100.0),
        Candidate(primitives=[{"op": "remove", "remove": "agn"}],
                  physical_motivation="m", expected_C_prime="c", novelty_claim="new",
                  expected_behavior_tag="rm_agn", pred_bic=120.0),
    ], session_id="sess-1", parent_label=label)
    graph.commit()
    return graph


def test_working_note_template_sections(seeded_graph, tmp_path):
    gdir = tmp_path / "NOTE"
    gdir.mkdir()
    path = export_working_note(seeded_graph, str(gdir))
    assert path == str(gdir / "working_note.md")
    text = open(path, encoding="utf-8").read()
    for section in ("## Basic information", "## Beam-state snapshot",
                    "### Current best s*", "### Current priority queue Q",
                    "### Global fit counters", "## State ledgers",
                    "### Input ledger", "### Result ledger", "### Rollback edges",
                    "## Branch A", "### A.1", "## Branch: failure archive",
                    "## Cross-branch decision log"):
        assert section in text, f"missing {section}"
    # queue table lists the enqueued candidate with its floor flag
    assert "n_free" in text and "floor_n_release" in text
    # stage-1: detection retired (2026-10-09); the header states the retirement
    # (legacy graphs with a detect block would render the zero-evidence wording)
    assert "detection retired" in text
    # mech-only verdict: settled at record time (PASS)
    assert "Mech verdict: PASS" in text
    # the queue table carries the pred_bic column (ordering key)
    assert "pred_bic" in text


def test_working_note_mech_fail_verdict_marked(mini_graph, tmp_path):
    """A mech-FAIL state renders the mech-veto wording; no VLM narrative."""
    graph, label = mini_graph
    graph.g.nodes[label]["verdict"] = {
        "verdict": "FAIL", "mech_veto": True,
        "failed_checks": ["[mech-hard] bar q=0.9"], "swap_hint": "none"}
    gdir = tmp_path / "NOTE2"
    gdir.mkdir()
    text = build_working_note(graph, str(gdir))
    assert "Mech verdict: FAIL" in text and "mechanical veto" in text
    assert "[mech-hard] bar q=0.9" in text


def test_beam_export_note_tool(seeded_graph, tmp_path):
    gdir = tmp_path / "NOTE3"
    gdir.mkdir()
    seeded_graph.g.graph["meta"]["galaxy_dir"] = str(gdir)
    # tool loads from disk: commit into the mini graph's own dir first
    seeded_graph.commit()
    real_dir = tmp_path / "MINI"  # mini_graph fixture location
    r = beam_export_note(str(real_dir))
    assert r["status"] == "success"
    assert "working_note.md" in r["working_note"]


def test_registration_includes_export_note_and_prompts():
    with patch.dict(sys.modules, {}), patch.dict(
        "os.environ", {"GALFIT_BIN": "/usr/bin/true"}
    ):
        sys.path.insert(0, "src")
        try:
            import mcp_server

            mcp_server = importlib.reload(mcp_server)
            tools = asyncio.run(mcp_server.app.list_tools())
            names = {t.name for t in tools}
            assert "beam_export_note" in names
            prompts_list = asyncio.run(mcp_server.app.list_prompts())
            pnames = {p.name for p in prompts_list}
            assert "workflow_galfit" in pnames
            assert "workflow_galfit_s1" in pnames
            assert "workflow_galfit_v2" not in pnames  # retired (merged into v1)
            # the workflow prompts expose the run-configuration knobs as
            # structured arguments (generator / budget / early-stop)
            for pname in ("workflow_galfit", "workflow_galfits"):
                wf = next(p for p in prompts_list if p.name == pname)
                anames = {a.name for a in (wf.arguments or [])}
                assert {"argument", "candidate_generator", "n_max",
                        "stagnation_max"} <= anames, (pname, anames)
        finally:
            if "src" in sys.path:
                sys.path.remove("src")


def test_workflow_prompt_renders_run_configuration():
    """Both workflow templates carry the {argument} placeholder (the mb one
    historically lacked it — the galaxy path was silently dropped) and the
    run-configuration block renders the generator/budget knobs."""
    from prompts import prompts as P

    for md, gal in (("workflow_galfit.md", "GALFIT_DIR"),
                    ("workflow_galfits.md", "MB_DIR")):
        assert "{argument}" in P._read_prompt(md), md
        text = P._read_prompt_and_render(
            md, argument=gal, candidate_generator="mcts",
            n_max=30, stagnation_max=30)
        assert gal in text
        assert "candidate_generator: `mcts`" in text or \
            "candidate_generator：`mcts`" in text
        assert "`30`" in text
        assert "{argument}" not in text and "{candidate_generator}" not in text
