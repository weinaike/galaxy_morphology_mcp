"""Tests for the mcts candidate generator (beam/mcts.py): the galfit and mb
scripted enumerators (legality against the SAME rule engine, conversion
bundling, depth caps, stage-1 prior, opening skeletons without an image),
the reward shaping, the PUCT selection rule, the crash-penalty seeding, and
the end-to-end round loop with the generator guards."""

import json
import shutil

import pytest

from beam.graph import BeamGraph

from tests.beam.test_cells_dual import cand as _vlm_cand  # Candidate factory

BM = {"decam_g": {"pixscale": 0.262, "fwhm_px": 4.58, "region": [1, 746, 1, 746]},
      "decam_r": {"pixscale": 0.262, "fwhm_px": 4.62, "region": [1, 746, 1, 746]},
      "decam_z": {"pixscale": 0.262, "fwhm_px": 3.93, "region": [1, 746, 1, 746]}}


# ------------------------------------------------------------------ fixtures
def _single_galfit_graph(tmp_path, test_data_dir, generator="mcts",
                         stage1_bar=False):
    """A fitted single-sersic galfit graph (the mcts generator's canonical
    starting point after the first fit)."""
    gdir = tmp_path / "MCTS_SINGLE"
    gdir.mkdir(parents=True)
    shutil.copy(test_data_dir / "NGC1097.feedme", gdir / "root.feedme")
    stage1 = {"morphology": "lenticular"}
    if stage1_bar:
        stage1["detect_bar_lopsidedness"] = {
            "bar": {"detected": True, "pa_deg": 42.0}}
    g = BeamGraph.init(str(gdir), str(gdir / "root.feedme"),
                       stage1=stage1, candidate_generator=generator)
    g.add_pending({"action_id": "first", "pred_bic": 0.0,
                   "expected_behavior_tag": "first_fit",
                   "primitives": []}, "s", "A.0")
    label = g.record_fit({
        "input_param_file": str(gdir / "root.feedme"),
        "output_param_file": str(gdir / "root.feedme"),
        "image_file": "", "summary_file": "", "round_status_file": "",
        "fit_statistics": {"bic_eff": 46031.4, "chisq1d_nu": 26.8,
                           "convergence": {"flag": "ok"}},
    }, action_id="first")
    return g, label, str(gdir)


def _mb_mcts_graph(tmp_path, test_data_dir, recorded=True):
    gdir = tmp_path / "MCTS_MB"
    gdir.mkdir()
    # copy the mb fixtures INTO the tmp galaxy dir so the mcts audit archive
    # (written next to the state's artifacts) never pollutes tests/test_data
    mb = test_data_dir / "mb"
    shutil.copy(mb / "mb_root.lyric", gdir / "obj.lyric")
    for name in ("mb_iter3.lyric", "mb_iter3.gssummary",
                 "mb_iter3_component_attributes.txt"):
        shutil.copy(mb / name, gdir / name)
    graph = BeamGraph.init(str(gdir), str(gdir / "obj.lyric"),
                           stage1={"morphology": "edge-on disk"},
                           candidate_generator="mcts", mode="galfits")
    graph.g.graph["meta"]["bands"] = BM
    if recorded:
        graph.record_fit({
            "input_param_file": str(gdir / "mb_iter3.lyric"),
            "output_param_file": str(gdir / "mb_iter3.gssummary"),
            "image_file": str(gdir / "mb_iter3_component_attributes.txt"),
            "fit_statistics": {"bic": 546297.625, "reduced_chisq": 0.5885},
        })
    return graph, str(gdir)


# --------------------------------------------------- galfit enumerator
def test_galfit_enumerator_singlesersic_bundles_conversion(tmp_path,
                                                           test_data_dir):
    """A singlesersic parent: every central decompose direction bundles the
    convert primitive; the psf add rides WITHOUT conversion; the batch is
    legal per-candidate. (The depth-1 cap keeps 2 candidates: with the
    Stage-1 bar hint the bar direction out-ranks the agn variant.)"""
    from beam.mcts import enumerate_candidates
    from beam.candidate_schema import validate_survey, SurveyResponse

    g, label, _ = _single_galfit_graph(tmp_path, test_data_dir,
                                       stage1_bar=True)
    g.g.nodes[label]["inventory"] = [
        {"name": "singlesersic", "type": "sersic", "x": 148.0, "y": 148.0,
         "mag": 12.0, "re": 20.0, "re_effective": 20.0, "n": 2.0,
         "q": 0.8, "pa": 30.0, "toggles": {}}]
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag: c for c in cands}
    assert "mcts_decompose_disk_bulge" in tags and "mcts_decompose_disk_bar" in tags
    for tag in ("mcts_decompose_disk_bulge", "mcts_decompose_disk_bar"):
        ops = [p.op for p in tags[tag].primitives]
        assert ops == ["convert", "add"], tags[tag]
    # the bar add is n=0.5 FIXED; the bulge add carries NO fixed-n toggle
    bar_add = tags["mcts_decompose_disk_bar"].primitives[1].add
    assert bar_add.n == 0.5 and (bar_add.toggles or {}).get("n") == 0
    bulge_add = tags["mcts_decompose_disk_bulge"].primitives[1].add
    assert int((bulge_add.toggles or {}).get("n", 1)) == 1  # free from creation
    # the whole batch passes the survey-level rule engine
    report = validate_survey(SurveyResponse(candidates=cands), g, label)
    assert report.ok, [f"{i.code}: {i.message}" for i in report.errors]

    # without the hint the agn variant takes the second depth-1 slot and
    # rides WITHOUT any conversion ({singlesersic, agn} is legal)
    g2, label2, _ = _single_galfit_graph(tmp_path / "nohint", test_data_dir)
    g2.g.nodes[label2]["inventory"] = [
        {"name": "singlesersic", "type": "sersic", "x": 148.0, "y": 148.0,
         "mag": 12.0, "re": 20.0, "re_effective": 20.0, "n": 2.0,
         "q": 0.8, "pa": 30.0, "toggles": {}}]
    cands2 = enumerate_candidates(g2, label2, is_opening=False)
    tags2 = {c.expected_behavior_tag: c for c in cands2}
    assert "mcts_add_agn" in tags2
    assert [p.op for p in tags2["mcts_add_agn"].primitives] == ["add"]


def test_galfit_enumerator_opening_skeletons_without_image(tmp_path,
                                                           test_data_dir):
    """Round-0 on the unfitted root: the perception-free regime ladder
    (singlesersic baseline / disk+bulge / disk+bulge+bar — no direction
    missed), disk mandate (n=1 FIXED), bulge n free, no image is ever read.
    The disk+bar (bulge-less) jump is deliberately absent (KILOGAS_73)."""
    from beam.mcts import enumerate_candidates

    gdir = tmp_path / "MCTS_OPEN"
    gdir.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme", gdir / "root.feedme")
    g = BeamGraph.init(str(gdir), str(gdir / "root.feedme"),
                       stage1={"morphology": "m"}, candidate_generator="mcts")
    cands = enumerate_candidates(g, "A.0", is_opening=True)
    tags = {c.expected_behavior_tag for c in cands}
    assert tags == {"mcts_skel_singlesersic", "mcts_skel_disk_bulge",
                    "mcts_skel_disk_bulge_bar"}
    for c in cands:
        assert len(c.primitives) == 1 and c.primitives[0].op == "skeleton"
        comps = c.primitives[0].skeleton.components
        for comp in comps:
            assert comp.get("mag") is not None and comp.get("re_px") is not None
            if comp["structure_name"] == "disk":
                assert comp["n"] == 1 and comp.get("toggles", {}).get("n") == 0
            if comp["structure_name"] == "bulge":
                assert int(comp.get("toggles", {}).get("n", 1)) == 1
            if comp["structure_name"] == "bar":
                assert comp["n"] == 0.5 and comp.get("toggles", {}).get("n") == 0
        # every candidate carries its PUCT prior explicitly (decoupled from
        # pred_bic, which the skeleton-batch normalisation overwrites)
        assert c.prior is not None and 0.0 < c.prior <= 1.0
    # ranked by prior: array order = confidence (pred_bic ascending)
    preds = [c.pred_bic for c in cands]
    assert preds == sorted(preds) and all(p < 0 for p in preds)


def test_galfit_enumerator_disk_bearing_directions(mini_graph):
    """A disk-bearing parent with bulge/bar/agn slots taken: no re-adds, the
    removal Occam variants appear (depth-1 cap keeps 2 — the equal-prior
    removals tie-break alphabetically), and the batch stays legal."""
    from beam.mcts import enumerate_candidates

    g, label = mini_graph
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag for c in cands}
    assert not any(t.startswith("mcts_add_") for t in tags)  # slots taken
    assert len(cands) == 2                      # DEPTH_COUNTS[1] hi = 2
    assert {"mcts_remove_agn", "mcts_remove_bar"} <= tags


def test_galfit_enumerator_respects_stage1_bar_hint(tmp_path, test_data_dir):
    """A Stage-1 bar direction hint raises the bar direction's prior: under
    the hint the bar decompose survives the depth-1 cap (sigma 0.7 beats the
    agn variant's 0.5); without it the equal-prior tie loses alphabetically."""
    from beam.mcts import enumerate_candidates

    g_plain, label_plain, _ = _single_galfit_graph(tmp_path / "a", test_data_dir)
    g_hint, label_hint, _ = _single_galfit_graph(tmp_path / "b", test_data_dir,
                                                 stage1_bar=True)
    for g, label in ((g_plain, label_plain), (g_hint, label_hint)):
        g.g.nodes[label]["inventory"] = [
            {"name": "singlesersic", "type": "sersic", "x": 148.0, "y": 148.0,
             "mag": 12.0, "re": 20.0, "re_effective": 20.0, "n": 2.0,
             "q": 0.8, "pa": 30.0, "toggles": {}}]
    plain = {c.expected_behavior_tag for c in
             enumerate_candidates(g_plain, label_plain, is_opening=False)}
    hint = {c.expected_behavior_tag: c for c in
            enumerate_candidates(g_hint, label_hint, is_opening=False)}
    assert "mcts_decompose_disk_bar" not in plain      # out-ranked at the cap
    assert "mcts_decompose_disk_bar" in hint           # prior lifts it in
    assert hint["mcts_decompose_disk_bar"].pred_bic == pytest.approx(-0.7)


# ------------------------------------------------------------------- reward
def test_edge_reward_shaping(mini_graph):
    from beam.mcts import edge_reward

    g, _ = mini_graph
    parent = {"bic_eff": 1000.0, "convergence": {"flag": "ok"}}
    # PASS + full improvement -> 0.4 + 0.6
    r = edge_reward(g, {"bic_eff": 500.0, "convergence": {"flag": "ok"}},
                    parent, {"verdict": "PASS"})
    assert r == pytest.approx(0.4 + 0.6 * 0.5)
    # FAIL discounts below the PASS floor
    r_fail = edge_reward(g, {"bic_eff": 0.0, "convergence": {"flag": "ok"}},
                         parent, {"verdict": "FAIL", "mech_veto": True})
    assert r_fail == pytest.approx(max(0.0, 0.3 * 1.0 - 0.1)) == pytest.approx(0.2)
    # sub-converged evidence is invalid -> no statistic update
    assert edge_reward(g, {"bic_eff": 100.0,
                           "convergence": {"flag": "sub-converged"}},
                       parent, {"verdict": "PASS"}) is None
    # mb metric convention: the gssummary "bic" key feeds the same shape
    r_mb = edge_reward(g, {"bic": 460297.6, "convergence": {"flag": "ok"}},
                       {"bic": 546297.6, "convergence": {"flag": "ok"}},
                       {"verdict": "PASS"})
    assert 0.4 < r_mb <= 0.4 + 0.6 * (86000.0 / 1000.0) / 100.0 + 1e-9 or r_mb == 1.0


# --------------------------------------------------------------------- PUCT
def test_puct_ordering_tried_vs_untried(mini_graph):
    """A tried mediocre direction loses to an untried high-prior one (the
    exploration term arms the unvisited direction)."""
    from beam.mcts import ucb_reorder

    g, label = mini_graph
    from beam.enqueue import ingest

    ingest(g, [
        _vlm_cand([{"op": "tune", "tune": {"structure_name": "disk",
                                           "param": "pa_deg", "value": 10.0}}],
                  pred_bic=-0.9, tag="untried_high_prior"),
        _vlm_cand([{"op": "tune", "tune": {"structure_name": "disk",
                                           "param": "re_px", "value": 40.0}}],
                  pred_bic=-0.5, tag="tried_mediocre"),
    ], session_id="s", parent_label=label)
    g.mcts_update_stats(
        label, "x|tune:disk.re_px", 0.0)   # one visit, zero reward
    scored = ucb_reorder(g)
    order = [d["action_id"] for d in scored]
    recs = g.g.graph["pending"]
    untried = next(a for a in order
                   if recs[a]["expected_behavior_tag"] == "untried_high_prior")
    assert order.index(untried) == 0


def test_puct_exploration_grows_with_parent_visits(mini_graph):
    """As the parent accumulates executed children (N(s) grows), an
    under-visited direction's exploration term grows — the UCT balance."""
    from beam.mcts import ucb_score

    g, label = mini_graph
    rec = {"parent": label, "pred_bic": -0.6, "combo_key": "k",
           "primitives": [{"op": "tune", "structure_name": "disk",
                           "param": "re_px"}]}
    # one sibling executed -> N(s)=2; three more -> N(s)=5
    g.g.add_node("A.50", label="A.50", global_iter_id=50, parent=label,
                 inventory=[], metrics={}, combo_key="k", depth=1,
                 artifacts={})
    g.g.add_edge(label, "A.50", action_id="e50")
    s2 = ucb_score(g, rec)
    for i in (51, 52, 53):
        g.g.add_node(f"A.{i}", label=f"A.{i}", global_iter_id=i, parent=label,
                     inventory=[], metrics={}, combo_key="k", depth=1,
                     artifacts={})
        g.g.add_edge(label, f"A.{i}", action_id=f"e{i}")
    s5 = ucb_score(g, rec)
    assert s5 > s2


# ------------------------------------------------------ crash-penalty seeding
def test_crash_penalty_seeding_is_combo_wide(mini_graph):
    from beam.mcts import _seed_crash_penalties

    g, label = mini_graph
    prims = [{"op": "tune", "structure_name": "disk",
              "param": "re_px"}]
    # a crashed record (no state node exists — beam_mark_failure's shape)
    crashed = g.add_pending({"action_id": "crashed", "pred_bic": -0.5,
                             "expected_behavior_tag": "crashy",
                             "combo_key": "k", "primitives": prims},
                            "s", label)
    g.mark_failed(crashed, "GALFIT crash: singular matrix")
    # a PENDING sibling on the same combo must be seeded combo-wide
    pending = g.add_pending({"action_id": "pending_twin", "pred_bic": -0.5,
                             "expected_behavior_tag": "twin",
                             "combo_key": "k", "primitives": prims},
                            "s", label)
    seeded = _seed_crash_penalties(g)
    assert seeded, "a pending candidate on a crashed combo must be seeded"
    st = g.mcts_stats()[seeded[0]]
    assert st["visits"] == 1 and st["total_reward"] == pytest.approx(0.02)
    # idempotent
    assert _seed_crash_penalties(g) == []
    assert g.g.graph["pending"][pending]["status"] == "pending"  # not consumed


# ----------------------------------------------------- end-to-end + guards
def test_mcts_round_galfit_end_to_end(tmp_path, test_data_dir, monkeypatch):
    """The full mcts loop on a galfit graph: beam_init(generator=mcts) ->
    mcts_round(A.0) authors skeletons WITHOUT an image -> apply/record ->
    mcts_round drives backprop + expansion + PUCT; survey_round refuses."""
    from beam.mcts import mcts_round
    from beam.survey import survey_round
    from beam.tools import apply_candidate, beam_init, beam_record_fit

    gdir = tmp_path / "MCTS_E2E"
    gdir.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme", gdir / "root.feedme")
    (gdir / "orig.png").write_bytes(b"\x89PNG\r\n\x1a\n stub")

    r = beam_init(str(gdir), str(gdir / "root.feedme"),
                  candidate_generator="mcts")
    assert r["status"] == "success", r.get("error")
    assert r["config"]["candidate_generator"] == "mcts"

    # generator guard: survey_round is refused (the token-saving contract)
    out = survey_round(str(gdir))
    assert out["status"] == "failure" and "E_GENERATOR" in out["error"]

    # round-0 opening WITHOUT any image
    open_round = mcts_round(str(gdir), state_label="A.0")
    assert open_round["status"] == "success", open_round.get("error")
    assert open_round["opening"] is True
    assert len(open_round["enqueued"]) == 3, open_round.get("discarded")
    # the skeleton batch got the mechanical array-order pred_bic encoding
    assert [e["pred_bic"] for e in open_round["enqueued"]] == [-2.0, -1.0, 0.0]
    # the PUCT priors SURVIVED the normalisation (KILOGAS_4 rerun bug: the
    # -sigma values used to be overwritten, clamping priors to 1.0/0.0)
    assert sorted(d["prior"] for d in open_round["queue"]) == [0.6, 0.6, 0.7]
    assert open_round["candidates_file"].endswith(".md")

    # apply the top skeleton -> first fit -> record
    ap = apply_candidate(str(gdir), open_round["next_candidate"])
    assert ap["status"] == "success", ap.get("error")
    (gdir / "archives" / "open").mkdir(parents=True, exist_ok=True)
    (gdir / "archives" / "open" / "round_status.json").write_text("{}")
    rec = beam_record_fit(str(gdir), json.dumps({
        "input_param_file": ap["feedme"], "output_param_file": ap["feedme"],
        "image_file": str(gdir / "orig.png"),
        "summary_file": str(gdir / "orig.png"),
        "round_status_file": str(gdir / "archives" / "open" / "round_status.json"),
        "fit_statistics": {"bic_eff": 13844.0, "chisq1d_nu": 86.0,
                           "convergence": {"flag": "ok"}},
    }), action_id=open_round["next_candidate"])
    assert rec["status"] == "success", rec.get("error")

    # a normal mcts round: the first fit IS the executed skeleton action
    # (its pending record exists), so the edge backprops — parent A.0 is
    # unmeasured -> neutral dbic -> the reward rides the verdict alone;
    # expansion enqueues, the frontier is PUCT-ordered
    nxt = mcts_round(str(gdir))
    assert nxt["status"] == "success", nxt.get("error")
    assert nxt["opening"] is False
    assert nxt["backprop"]["updated"] is True
    assert 0.0 <= nxt["backprop"]["reward"] <= 1.0
    assert nxt["enqueued"], nxt.get("discarded")
    assert nxt["queue"], "the PUCT frontier snapshot must be returned"
    assert nxt["next_candidate"] == nxt["queue"][0]["action_id"]
    assert all(d["prior"] >= 0 for d in nxt["queue"])

    # stagnation stop does not apply under the mcts generator
    g = BeamGraph.load(str(gdir))
    g.counters()["stagnation"] = 99
    g.commit()
    term = BeamGraph.load(str(gdir)).termination_check()
    assert "stagnation" not in term["conditions"]


def test_mcts_round_requires_the_generator(tmp_path, test_data_dir):
    """mcts_round on a vlm-generator graph refuses (E_GENERATOR)."""
    from beam.mcts import mcts_round
    from beam.tools import beam_init, beam_record_fit

    gdir = tmp_path / "MCTS_VLM"
    gdir.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme", gdir / "root.feedme")
    r = beam_init(str(gdir), str(gdir / "root.feedme"),
                  candidate_generator="vlm")
    assert r["config"]["candidate_generator"] == "vlm"
    out = mcts_round(str(gdir), state_label="A.0")
    assert out["status"] == "failure" and "E_GENERATOR" in out["error"]
    assert "survey_round" in out["error"]


def test_beam_init_default_generator_is_mcts(tmp_path, test_data_dir):
    """2026-12-01: the engine default generator is mcts (token-free)."""
    from beam.tools import beam_init

    gdir = tmp_path / "MCTS_DEF"
    gdir.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme", gdir / "root.feedme")
    r = beam_init(str(gdir), str(gdir / "root.feedme"))
    assert r["config"]["candidate_generator"] == "mcts"
    # empty string resolves to the same default
    gdir2 = tmp_path / "MCTS_DEF_EMPTY"
    gdir2.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme",
                gdir2 / "root.feedme")
    r2 = beam_init(str(gdir2), str(gdir2 / "root.feedme"),
                   candidate_generator="")
    assert r2["config"]["candidate_generator"] == "mcts"


def test_beam_init_rejects_unknown_generator(tmp_path, test_data_dir):
    from beam.tools import beam_init

    gdir = tmp_path / "MCTS_BAD"
    gdir.mkdir()
    shutil.copy(test_data_dir / "NGC1097_sersic.feedme", gdir / "root.feedme")
    r = beam_init(str(gdir), str(gdir / "root.feedme"),
                  candidate_generator="random")
    assert r["status"] == "failure" and "candidate_generator" in r["error"]


# ----------------------------------------------------------------- mb arm
def test_mb_enumerator_px_and_band_contract(tmp_path, test_data_dir):
    """The mb enumerator declares px of the reference band (arcsec / pixscale)
    with panel_band tags; the opening covers the full regime ladder
    (singlesersic / disk+bulge / disk+bulge+bar — the mb opening cap is 3)."""
    from beam.mcts import enumerate_candidates

    g, _ = _mb_mcts_graph(tmp_path, test_data_dir, recorded=False)
    # root A.0: obj0 renamed singlesersic, Re=3.0" -> 3.0/0.262 = 11.45 px
    cands = enumerate_candidates(g, "A.0", is_opening=True)
    tags = {c.expected_behavior_tag for c in cands}
    assert tags == {"mcts_skel_singlesersic", "mcts_skel_disk_bulge",
                    "mcts_skel_disk_bulge_bar"}
    for c in cands:
        assert c.prior is not None and 0.0 < c.prior <= 1.0
        for p in c.primitives:
            assert p.op == "skeleton"
            for comp in p.components:
                assert comp.panel_band == "decam_g"
    disk = next(comp for c in cands for comp in c.primitives[0].components
                if comp.structure_name == "disk")
    assert disk.re_px == pytest.approx(round(3.0 / 0.262, 3))
    # the mb survey-level engine accepts the 3-skeleton opening batch
    from beam_mb.candidate_schema_mb import (MbSurveyResponse,
                                             validate_mb_survey)
    report = validate_mb_survey(MbSurveyResponse(candidates=cands), g, "A.0")
    assert report.ok, [f"{i.code}: {i.message}" for i in report.errors]


def test_mcts_round_mb_normal_round(tmp_path, test_data_dir):
    """A normal mb mcts round on the recorded iter3 state: mech verdict read
    from the graph (settled at record time), backprop over the gssummary
    'bic' metric, expansion through the shared gates, PUCT frontier."""
    from beam.mcts import mcts_round

    g, gdir = _mb_mcts_graph(tmp_path, test_data_dir, recorded=True)
    label = g.latest_state()
    assert label == "A.1"
    out = mcts_round(gdir, state_label=label)
    assert out["status"] == "success", out.get("error")
    # the first fit has no pending edge -> no backprop, but the verdict is
    # the record-time mech verdict of the state
    assert out["backprop"]["updated"] is False
    assert out["verdict"] is None or out["verdict"].get("verdict") in {"PASS", "FAIL"}
    assert out["enqueued"], out.get("discarded")
    # every enqueued candidate is mb-legal: px values carry panel_band
    g = BeamGraph.load(gdir)   # mcts_round committed on its own instance
    for e in out["enqueued"]:
        rec = g.g.graph["pending"][e["action_id"]]
        for p in rec["primitives"]:
            params = p.get("params") or {}
            if p.get("op") == "tune" and (params.get("re_px") is not None
                                          or params.get("dx_px") is not None):
                assert params.get("panel_band") in BM
    assert out["next_candidate"] == out["queue"][0]["action_id"]


def test_mcts_round_mb_backprop_after_executed_fit(tmp_path, test_data_dir):
    """After a SECOND executed fit, the edge reward backprops onto the
    (parent, direction) statistic with the mb 'bic' metric."""
    from beam.mcts import mcts_round
    from beam.enqueue import ingest

    g, gdir = _mb_mcts_graph(tmp_path, test_data_dir, recorded=True)
    label = g.latest_state()
    # queue + execute a scripted direction: skeleton-tune disk Re (mb shape)
    aid = g.add_pending(
        {"action_id": "mbdir", "pred_bic": -0.6,
         "expected_behavior_tag": "mb_disk_re",
         "combo_key": "disk+bar",
         "primitives": [{"op": "tune", "target": "disk",
                         "params": {"re_px": 30.0, "panel_band": "decam_g"}}]},
        "s", label)
    g.g.graph["queue"] = [aid]
    g.commit()
    child = g.record_fit({
        "input_param_file": str(test_data_dir / "mb" / "mb_iter3.lyric"),
        "output_param_file": str(test_data_dir / "mb" / "mb_iter3.gssummary"),
        "image_file": "",
        "fit_statistics": {"bic": 546197.625, "reduced_chisq": 0.5885},
    }, action_id=aid)
    out = mcts_round(gdir, state_label=child)
    assert out["status"] == "success", out.get("error")
    assert out["backprop"]["updated"] is True
    assert out["backprop"]["direction"].startswith("disk+bar|tune:disk.re_px")
    # the child lands on the iter3 inventory whose flux-floor mech check is
    # HARD-FAIL -> the mech verdict discounts the reward to ~0 despite the
    # BIC improvement (verdict shaping in action)
    assert out["backprop"]["reward"] == pytest.approx(0.0)


def test_mcts_opening_band_executes_before_puct_frontier(tmp_path,
                                                         test_data_dir):
    """PUCT may not bury the untried opening skeletons: the band stays at
    the queue head in mechanical rank order until it drains, then PUCT
    rules again (KILOGAS_4 rerun: -prior normal candidates interleaved
    with the 0.0-encoded alternate and jumped ahead of it)."""
    from beam.mcts import ucb_reorder

    g, label, _ = _single_galfit_graph(tmp_path, test_data_dir)
    prims = [{"op": "tune", "tune": {"structure_name": "disk",
                                     "param": "pa_deg", "value": 10.0}}]
    g.add_pending({"action_id": "alt2", "pred_bic": 0.0, "prior": 0.6,
                   "code_flags": {"opening_alternate": True},
                   "expected_behavior_tag": "alt2", "primitives": prims},
                  "s", label)
    g.add_pending({"action_id": "alt1", "pred_bic": -1.0, "prior": 0.6,
                   "code_flags": {"opening_alternate": True},
                   "expected_behavior_tag": "alt1", "primitives": prims},
                  "s", label)
    # a high-prior NORMAL candidate whose -prior pred_bic (-0.9) would
    # numerically interleave with the band (before alt2's 0.0)
    g.add_pending({"action_id": "normal", "pred_bic": -0.9, "prior": 0.9,
                   "expected_behavior_tag": "normal", "primitives": prims},
                  "s", label)
    scored = ucb_reorder(g)
    assert [d["action_id"] for d in scored] == ["alt1", "alt2", "normal"]
    assert scored[0].get("pinned") and scored[1].get("pinned")
    assert not scored[2].get("pinned")

    # the band drains -> PUCT rules the frontier again
    for aid in ("alt1", "alt2"):
        g.g.graph["pending"][aid]["status"] = "discarded"
    g.g.graph["queue"] = ["normal"]
    scored2 = ucb_reorder(g)
    assert scored2[0]["action_id"] == "normal"
    assert not scored2[0].get("pinned")


def _set_inv(g, label, comps):
    g.g.nodes[label]["inventory"] = comps
    g.g.nodes[label]["mech_checks"] = []


def _comp(name, re, n, q, mag=13.0, pa=20.0):
    return {"name": name, "type": "sersic", "x": 148.0, "y": 148.0,
            "mag": mag, "re": re, "re_effective": re, "n": n, "q": q,
            "pa": pa, "toggles": ({"n": 0} if name in ("disk", "bar") else {})}


# ------------------------- Re-inversion repair + singlesersic revert (galfit)
def test_galfit_rechain_reclassify_on_inversion(tmp_path, test_data_dir):
    """KILOGAS_4 rerun A.1: an inverted {disk,bulge} (re_bulge >> re_disk,
    mech re_chain HARD) must yield the rank-based reclassify repair —
    largest Re -> disk, name multiset unchanged (swap_hint is retired; the
    mech entry itself is the trigger)."""
    from beam.mcts import enumerate_candidates

    g, label, _ = _single_galfit_graph(tmp_path, test_data_dir)
    _set_inv(g, label, [_comp("disk", 3.2, 1.0, 0.59, mag=14.4),
                        _comp("bulge", 16.5, 0.76, 0.33, mag=12.0)])
    g.g.nodes[label]["mech_checks"] = [
        {"severity": "hard", "check": "re_chain",
         "detail": "re inversion: re_bulge(16.5px) exceeds re_disk(3.2px)"}]
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag: c for c in cands}
    assert "mcts_reclassify_rechain" in tags
    mapping = {e["from"]: e["to"]
               for e in tags["mcts_reclassify_rechain"].primitives[0].reclassify.map}
    # rank-based swap: the 16.5px component becomes the disk
    assert mapping == {"bulge": "disk", "disk": "bulge"}
    assert tags["mcts_reclassify_rechain"].prior == pytest.approx(0.85)
    # the batch stays legal
    from beam.candidate_schema import SurveyResponse, validate_survey

    report = validate_survey(SurveyResponse(candidates=cands), g, label)
    assert report.ok, [f"{i.code}: {i.message}" for i in report.errors]


def test_galfit_three_way_rechain_map(tmp_path, test_data_dir):
    """A three-component inversion reassigns by Re rank over the PRESENT
    slots (largest -> disk, middle -> bar, smallest -> bulge)."""
    from beam.mcts import enumerate_candidates

    g, label, _ = _single_galfit_graph(tmp_path, test_data_dir)
    _set_inv(g, label, [_comp("disk", 4.1, 1.0, 0.45, mag=14.4),
                        _comp("bulge", 16.4, 0.76, 0.31, mag=12.0),
                        _comp("bar", 2.7, 0.5, 0.23, mag=13.5)])
    g.g.nodes[label]["mech_checks"] = [
        {"severity": "hard", "check": "re_chain", "detail": "re inversion"}]
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag: c for c in cands}
    mapping = {e["from"]: e["to"]
               for e in tags["mcts_reclassify_rechain"].primitives[0].reclassify.map}
    assert mapping == {"bulge": "disk", "disk": "bar", "bar": "bulge"}


def test_galfit_lone_disk_removal_reverts_to_singlesersic(tmp_path,
                                                          test_data_dir):
    """KILOGAS_4 rerun A.3: removing the companion of a 2-component parent
    lands on the SINGLESERSIC slot (n free), never on a lone n=1-FIXED
    disk."""
    from beam.mcts import enumerate_candidates
    from beam.candidate_schema import SurveyResponse, validate_survey

    g, label, _ = _single_galfit_graph(tmp_path, test_data_dir)
    _set_inv(g, label, [_comp("disk", 16.0, 1.0, 0.59, mag=12.4),
                        _comp("bulge", 3.0, 2.0, 0.85, mag=14.0)])
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag: c for c in cands}
    assert "mcts_remove_bulge_to_singlesersic" in tags
    assert "mcts_remove_bulge" not in tags   # the bare lone-disk form is gone
    revert = tags["mcts_remove_bulge_to_singlesersic"]
    assert [p.op for p in revert.primitives] == ["remove", "reclassify"]
    assert revert.expected_C_prime == "{singlesersic}"
    report = validate_survey(SurveyResponse(candidates=cands), g, label)
    assert report.ok, [f"{i.code}: {i.message}" for i in report.errors]


# --------------------- Re-inversion repair + revert (mb, arcsec inventory)
def test_mb_rechain_reclassify_and_revert(tmp_path, test_data_dir):
    """The mb enumerator mirrors both identity channels: rank-based
    reclassify on a mech re_chain inversion, and the remove-to-lone-disk
    terminal revert to singlesersic (n released by op_reclassify)."""
    from beam.mcts import enumerate_candidates
    from beam_mb.candidate_schema_mb import (MbSurveyResponse,
                                             validate_mb_survey)

    g, gdir = _mb_mcts_graph(tmp_path, test_data_dir)
    label = g.latest_state()
    # inverted {disk, bulge} arcsec inventory + mech re_chain hard
    g.g.nodes[label]["inventory"] = [
        {"name": "disk", "type": "sersic", "re": 0.8, "re_effective": 0.8,
         "n": 1.0, "q": 0.6, "pa": -54.0, "x": 0.0, "y": 0.0, "mags": {},
         "toggles": {}},
        {"name": "bulge", "type": "sersic", "re": 6.2, "re_effective": 6.2,
         "n": 0.8, "q": 0.85, "pa": -54.0, "x": 0.0, "y": 0.0, "mags": {},
         "toggles": {}}]
    g.g.nodes[label]["mech_checks"] = [
        {"severity": "hard", "check": "re_chain", "detail": "re inversion"}]
    cands = enumerate_candidates(g, label, is_opening=False)
    tags = {c.expected_behavior_tag: c for c in cands}
    assert "mcts_reclassify_rechain" in tags
    mapping = {e.src: e.dst
               for e in tags["mcts_reclassify_rechain"].primitives[0].reclassify.map}
    assert mapping == {"bulge": "disk", "disk": "bulge"}
    # depth<=1 cap is 3: the revert direction rides alongside
    assert "mcts_remove_bulge_to_singlesersic" in tags
    revert = tags["mcts_remove_bulge_to_singlesersic"]
    assert [p.op for p in revert.primitives] == ["remove", "reclassify"]
    report = validate_mb_survey(MbSurveyResponse(candidates=cands), g, label)
    assert report.ok, [f"{i.code}: {i.message}" for i in report.errors]
