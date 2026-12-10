"""Tests for src/beam/candidate_schema.py (schema + rule engine, incident regressions)."""

import pytest
from pydantic import ValidationError

from beam.candidate_schema import (
    Candidate,
    Issue,
    SurveyResponse,
    parse_survey_response,
    validate_candidate,
    validate_survey,
)


def comp(name, ctype="sersic", **kw):
    d = {"name": name, "type": ctype, "x": 100.0, "y": 100.0, "mag": 17.0,
         "re": 6.0, "n": 2.0, "ba": 0.8, "pa": 30.0,
         "toggles": {"x": 1, "y": 1, "mag": 1, "re": 1, "n": 1, "ba": 1, "pa": 1}}
    d.update(kw)
    if ctype == "expdisk":
        d["re_effective"] = 1.68 * d["re"]
    else:
        d["re_effective"] = d["re"]
    return d


PARENT = [comp("disk", "sersic", re=23.0, mag=16.2, n=1.0,
               toggles={"x": 1, "y": 1, "mag": 1, "re": 1, "n": 0, "ba": 1, "pa": 1}),
          # sersic disk, n=1 FIXED (2026-11-17 expert alignment); Re_eff = 23.0
          comp("bulge", re=1.2, n=4.0, ba=0.9, mag=18.7, toggles={"n": 0})]


def make_cand(prims, **kw):
    payload = {
        "primitives": prims,
        "physical_motivation": "test",
        "expected_C_prime": "{disk,bulge,bar}",
        "expected_behavior_tag": "t1",
        "pred_bic": 900.0,
        "novelty_claim": "new structure {disk,bulge,bar}",
    }
    payload.update(kw)
    return Candidate(**payload)


def codes(issues):
    return [i.code for i in issues]


def _validate(cand, parent=PARENT, combo_counts=None, **kw):
    return validate_candidate(
        cand, parent, combo_counts or {}, 4, 3, [], [], kw.get("ledger", []),
        central_spike_evidence=kw.get("central_spike_evidence", False))


# ------------------------------------------------------------------- schema
def test_parse_survey_response_valid():
    payload = {
        "candidates": [{
            "primitives": [{"op": "tune", "tune": {"structure_name": "bulge",
                                                   "param": "n", "toggle": 1, "value": 4.0}}],
            "physical_motivation": "m", "expected_C_prime": "{disk,bulge}",
            "novelty_claim": "n free untested", "expected_behavior_tag": "bulge_n_free",
            "pred_bic": 850.0,
        }],
    }
    resp, err = parse_survey_response(payload)
    assert err == "" and resp is not None
    assert resp.candidates[0].primitives[0].tune.param == "n"
    assert resp.candidates[0].pred_bic == 850.0


def test_parse_survey_response_invalid():
    # no candidates key -> rejected; a verdict-only object no longer parses
    resp, err = parse_survey_response({"physicality_verdict": {"verdict": "MAYBE"}})
    assert resp is None and err


def test_parse_survey_response_without_verdict():
    """The candidates-only shell parses; no physicality_verdict field exists."""
    payload = {"candidates": [{
        "primitives": [{"op": "remove", "remove": "bulge"}],
        "physical_motivation": "m", "expected_C_prime": "c",
        "expected_behavior_tag": "t", "pred_bic": 900.0}]}
    resp, err = parse_survey_response(payload)
    assert resp is not None and err == ""
    assert not hasattr(resp, "physicality_verdict")


def test_candidate_primitive_bounds():
    with pytest.raises(ValidationError):
        Candidate(primitives=[], physical_motivation="m", expected_C_prime="c",
                  expected_behavior_tag="t", pred_bic=100.0)
    with pytest.raises(ValidationError):
        make_cand([{"op": "remove", "remove": "bar"}] * 3)
    # pred_bic is an unbounded float (negative values are legal: the
    # round-0 opening encoding uses i-(K-1))
    make_cand([{"op": "remove", "remove": "bar"}], pred_bic=-1500.5)


# ------------------------------------------------------------------ alphabet
def test_alphabet_violations():
    c = make_cand([{"op": "add", "add": {"structure_name": "ring",
                                         "component_type": "sersic", "re_px": 5.0}}])
    assert "E_ALPHABET" in codes(_validate(c))

    c = make_cand([{"op": "add", "add": {"structure_name": "disk2",
                                         "component_type": "sersic", "re_px": 5.0}}])
    assert "E_ALPHABET" in codes(_validate(c))

    # a lens declared as psf violates the name->type mapping
    # (restrict-disk-bulge-bar-agn branch: additionally E_RESTRICTED_SPACE)
    c = make_cand([{"op": "add", "add": {"structure_name": "lens",
                                         "component_type": "psf"}}])
    assert codes(_validate(c))  # E_ALPHABET or E_RESTRICTED_SPACE


def test_param_type_violations():
    # tune releasing the disk n — forbidden by the n=1-fixed disk mandate
    c = make_cand([{"op": "tune", "tune": {"structure_name": "disk", "param": "n",
                                           "toggle": 1, "value": 1.5}}])
    assert "E_DISK_N_FIXED" in codes(_validate(c))

    # add(disk) without the n=1-fixed mandate declaration
    c = make_cand([{"op": "add", "add": {"structure_name": "disk",
                                         "component_type": "sersic",
                                         "re_px": 20.0, "n": 2.0}}])
    assert "E_DISK_N_FIXED" in codes(_validate(c))

    # psf with invented shape params
    c = make_cand([{"op": "add", "add": {"structure_name": "agn", "component_type": "psf",
                                         "re_px": 2.0, "q": 0.9}}])
    assert "E_PARAM_TYPE" in codes(_validate(c))

    # tune on a target absent from the parent inventory
    c = make_cand([{"op": "tune", "tune": {"structure_name": "lens", "param": "q",
                                           "value": 0.8}}])
    assert "E_PARAM_TYPE" in codes(_validate(c))


def test_sky_touch_forbidden():
    c = make_cand([{"op": "tune", "tune": {"structure_name": "sky", "param": "mag",
                                           "value": 0.001}}])
    assert "E_SKY_TOUCH" in codes(_validate(c))
    c = make_cand([{"op": "remove", "remove": "sky"}])
    assert "E_SKY_TOUCH" in codes(_validate(c))


# -------------------------------------------------------------- multiplicity
def test_multiplicity():
    c = make_cand([{"op": "add", "add": {"structure_name": "bulge",
                                         "component_type": "sersic", "re_px": 5.0}}])
    assert "E_MULTIPLICITY" in codes(_validate(c))  # second bulge

    c = make_cand([{"op": "add", "add": {"structure_name": "edgedisk",
                                         "component_type": "edgedisk", "re_px": 30.0}}])
    assert "E_MULTIPLICITY" in codes(_validate(c))  # disk + edgedisk


# ------------------------------------------------- SingleSersic conversion
def test_single_conversion_bundling():
    single = [comp("singlesersic", re=12.0, n=2.5)]
    c = make_cand([{"op": "add", "add": {"structure_name": "bulge",
                                         "component_type": "sersic", "re_px": 2.0}}])
    assert "E_SINGLE_CONVERSION" in codes(_validate(c, parent=single))

    c = make_cand([
        {"op": "convert", "convert": {"from_name": "singlesersic", "to_name": "disk",
                                       "to_type": "expdisk"}},
        {"op": "add", "add": {"structure_name": "bulge", "component_type": "sersic",
                              "re_px": 2.0, "cons_bounds": {"re": [1.5, 3.0]}}},
    ])
    issues = _validate(c, parent=single)
    assert "E_SINGLE_CONVERSION" not in codes(issues)
    assert "E_RE_CHAIN" not in codes(issues)


# ----------------------------------------------------------------- Re chain
def test_re_chain_triplet_adjacency_incident():
    """Real incident: bulge Re=3.5, disk Re=23, bar triplet [2,4,8] invades the
    bulge; the correct triplet is [4.5,6,10]."""
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=3.5)]
    bad = make_cand([{"op": "add", "add": {
        "structure_name": "bar", "component_type": "sersic", "re_px": 4.0,
        "cons_bounds": {"re": [2.0, 8.0]}}}])
    assert "E_RE_CHAIN" in codes(_validate(bad, parent=parent))

    good = make_cand([{"op": "add", "add": {
        "structure_name": "bar", "component_type": "sersic", "re_px": 6.0,
        "cons_bounds": {"re": [4.5, 10.0]}}}])
    assert "E_RE_CHAIN" not in codes(_validate(good, parent=parent))


def test_re_chain_init_only():
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=3.5)]
    c = make_cand([{"op": "add", "add": {"structure_name": "lens",
                                         "component_type": "sersic", "re_px": 30.0}}])
    issues = _validate(c, parent=parent)
    assert any(i.code == "E_RE_CHAIN" and "outer" in i.message for i in issues)


def test_re_chain_3pct_tolerance():
    """Relaxed total order: an inner Re may exceed the adjacent outer Re by at
    most 3% without firing E_RE_CHAIN; beyond 3% still fires. Applies to both
    the hypo-pair check (tune) and the add-time initial-value adjacency.
    (comp(disk, expdisk, re=8.0) -> Re_effective = 13.44 px.)"""
    parent = [comp("disk", "expdisk", re=8.0), comp("bulge", re=3.5)]
    # hypo pair: bulge 13.7 vs disk 13.44 = +1.9% -> within tolerance
    within = make_cand([{"op": "tune", "tune": {"structure_name": "bulge",
                                                "param": "re_px", "value": 13.7}}])
    assert "E_RE_CHAIN" not in codes(_validate(within, parent=parent))
    # bulge 14.2 vs disk 13.44 = +5.7% -> beyond tolerance
    beyond = make_cand([{"op": "tune", "tune": {"structure_name": "bulge",
                                                "param": "re_px", "value": 14.2}}])
    assert "E_RE_CHAIN" in codes(_validate(beyond, parent=parent))
    # add-time adjacency: lens re_init 13.7 vs disk 13.44 = +1.9% -> passes
    add_within = make_cand([{"op": "add", "add": {"structure_name": "lens",
                                                  "component_type": "sersic",
                                                  "re_px": 13.7}}])
    assert "E_RE_CHAIN" not in codes(_validate(add_within, parent=parent))
    # lens re_init 15.0 vs disk 13.44 = +11.6% -> fires
    add_beyond = make_cand([{"op": "add", "add": {"structure_name": "lens",
                                                  "component_type": "sersic",
                                                  "re_px": 15.0}}])
    assert "E_RE_CHAIN" in codes(_validate(add_beyond, parent=parent))


# ----------------------------------------------------------------- combo cap
def test_combo_exhausted():
    # class caps: a {disk,bulge,bar} parent (class c, cap 5) with 5 prior
    # attempts on the same combination -> E_CLASS_CAP
    counts = {"bar+bulge+disk": 5}
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=1.2), comp("bar", re=5.0)]
    c = make_cand([{"op": "tune", "tune": {"structure_name": "bar", "param": "pa_deg",
                                           "value": 90.0}}])
    assert "E_CLASS_CAP" in codes(_validate(c, parent=parent, combo_counts=counts))


# ------------------------------------------------------------------- ledgers
def test_r1_ledger_equivalence_requires_novelty():
    from beam.signature import canonical_signature

    same = canonical_signature(PARENT)  # the tune below lands exactly on it
    c = make_cand([{"op": "tune", "tune": {"structure_name": "bulge", "param": "mag",
                                           "value": 18.7}}], novelty_claim="")
    assert "E_R1_LEDGER" in codes(_validate(c, ledger=[same]))
    c2 = make_cand([{"op": "tune", "tune": {"structure_name": "bulge", "param": "mag",
                                            "value": 18.7}}],
                   novelty_claim="≡A.3 but n free axis untested")
    assert "E_R1_LEDGER" not in codes(_validate(c2, ledger=[same]))


def test_r2_closed_form_warns():
    c = make_cand([{"op": "remove", "remove": "bulge"}])
    issues = _validate(c)
    assert any(i.code == "E_R2_EXACT" and i.severity == "warn" for i in issues)


# ------------------------------------------------------------ AGN admission
def test_agn_admission_rule():
    c = make_cand([{"op": "add", "add": {"structure_name": "agn",
                                         "component_type": "psf"}}])
    # healthy parent bulge (Re=2.0), no machine-verified spike evidence:
    # WARN, not a hard error — a healthy bulge does not close the door
    # (KILOGAS_76 fix, 2026-11-20; the declared evidence rides
    # physical_motivation, retention is arbitrated downstream)
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=2.0)]
    issues = _validate(c, parent=parent)
    assert any(i.code == "E_AGN_ADMISSION" and i.severity == "warn"
               for i in issues)
    assert not any(i.code == "E_AGN_ADMISSION" and i.severity == "error"
                   for i in issues)

    # healthy bulge WITH verified central-spike evidence: clean pass
    assert "E_AGN_ADMISSION" not in codes(
        _validate(c, parent=parent, central_spike_evidence=True))

    # border zone 0.2-0.5px: competing variant, allowed
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=0.3)]
    assert "E_AGN_ADMISSION" not in codes(_validate(c, parent=parent))

    # collapsed bulge (<0.2px): mandatory replacement channel, allowed
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=0.1)]
    assert "E_AGN_ADMISSION" not in codes(_validate(c, parent=parent))


# ------------------------------------------------------- companion timing
def test_embedded_companion_timing():
    # companion well inside 2*Re_disk (=46px) with no bulge/bar
    parent = [comp("disk", "expdisk", re=13.7)]
    c = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                         "component_type": "sersic", "re_px": 2.0,
                                         "x_px": 110.0, "y_px": 100.0}}])
    assert "E_COMPANION_TIMING" in codes(_validate(c, parent=parent))
    # with a bulge established: allowed
    parent = [comp("disk", "expdisk", re=13.7), comp("bulge", re=1.2)]
    assert "E_COMPANION_TIMING" not in codes(_validate(c, parent=parent))
    # outer companion (r ~ 60px > 2*Re): allowed even without bulge
    c2 = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                          "component_type": "sersic", "re_px": 2.0,
                                          "x_px": 160.0, "y_px": 100.0}}])
    assert "E_COMPANION_TIMING" not in codes(_validate(c2, parent=parent))


# ---------------------------------------------------- temporary constraints
def test_temporary_constraint_companion_exclusion():
    tc = [{"issued": "2026-09-04", "text": "companion exclusion", "active": True,
           "forbid_structures": ["companion"]}]
    c = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                         "component_type": "sersic", "re_px": 2.0,
                                         "x_px": 160.0, "y_px": 100.0}}])
    assert "E_TEMP_CONSTRAINT" in codes(validate_candidate(
        c, PARENT, {}, 4, 3, [], tc, []))


# ---------------------------------------------- outer-only companion guard
_OUTER_ONLY_TC = [{"issued": "2026-12-09", "text": "outer-only", "active": True,
                   "forbid_structures": [],
                   "restrict_structures": {"companion": "outer-only"}}]


def test_outer_only_companion_embedding():
    # PARENT disk Re=23 (q=0.8, PA=30) -> 1*Re ellipse radius ~19 px in the
    # +x direction (2026-12-10 boundary, was 2*Re); companion at dx=+10 is
    # inside -> fires
    c = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                         "component_type": "sersic", "re_px": 2.0,
                                         "x_px": 110.0, "y_px": 100.0}}])
    assert "E_COMPANION_EMBEDDED" in codes(validate_candidate(
        c, PARENT, {}, 4, 3, [], _OUTER_ONLY_TC, []))
    # annulus companion (1*Re < dx=+30 < 2*Re — the 2026-12-10 admitted
    # adjacent-companion zone, illegal under the old 2*Re line): clean
    c_ann = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                             "component_type": "sersic", "re_px": 2.0,
                                             "x_px": 130.0, "y_px": 100.0}}])
    assert "E_COMPANION_EMBEDDED" not in codes(validate_candidate(
        c_ann, PARENT, {}, 4, 3, [], _OUTER_ONLY_TC, []))
    # outer companion (dx=+60): clean
    c2 = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                          "component_type": "sersic", "re_px": 2.0,
                                          "x_px": 160.0, "y_px": 100.0}}])
    assert "E_COMPANION_EMBEDDED" not in codes(validate_candidate(
        c2, PARENT, {}, 4, 3, [], _OUTER_ONLY_TC, []))
    # no restriction registered (expert/legacy run): the guard stays silent
    # (PARENT carries a bulge, so E_COMPANION_TIMING is silent too)
    assert "E_COMPANION_EMBEDDED" not in codes(validate_candidate(
        c, PARENT, {}, 4, 3, [], [], []))
    # a deactivated restriction is ignored
    tc_off = [dict(_OUTER_ONLY_TC[0], active=False)]
    assert "E_COMPANION_EMBEDDED" not in codes(validate_candidate(
        c, PARENT, {}, 4, 3, [], tc_off, []))


def test_outer_only_companion_singlesersic_anchor():
    # single-Sersic regime: the singlesersic is the anchor (Re=25, q=0.8,
    # PA=30 -> 1*Re ellipse radius ~20 px toward +x); dx=+15 is inside
    parent = [comp("singlesersic", re=25.0, n=3.0, mag=15.5)]
    c = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                         "component_type": "sersic", "re_px": 2.0,
                                         "x_px": 115.0, "y_px": 100.0}}])  # dx=+15
    issues = validate_candidate(c, parent, {}, 4, 3, [], _OUTER_ONLY_TC, [])
    emb = [i for i in issues if i.code == "E_COMPANION_EMBEDDED"]
    assert emb and "singlesersic" in emb[0].message


def test_outer_only_companion_flat_disk_chirality():
    # flat disk q=0.3, PA=+45 (major axis toward UPPER-LEFT, Up=0/Left=90):
    # a point up-LEFT at r~18.4 is INSIDE the 1*Re ellipse (major
    # semi-axis = 20), the mirrored point up-RIGHT at r~28.3 is OUTSIDE
    # (thin direction, semi-axis = 6) — a circle test or a mirrored PA
    # convention would confuse the two.
    parent = [comp("disk", re=20.0, q=0.3, pa=45.0, mag=16.0),
              comp("bulge", re=1.2, n=4.0, ba=0.9, mag=18.7)]
    inside = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                              "component_type": "sersic", "re_px": 2.0,
                                              "x_px": 87.0, "y_px": 113.0}}])   # dx=-13, dy=+13
    outside = make_cand([{"op": "add", "add": {"structure_name": "companion",
                                               "component_type": "sersic", "re_px": 2.0,
                                               "x_px": 120.0, "y_px": 120.0}}])  # dx=+20, dy=+20
    assert "E_COMPANION_EMBEDDED" in codes(validate_candidate(
        inside, parent, {}, 4, 3, [], _OUTER_ONLY_TC, []))
    assert "E_COMPANION_EMBEDDED" not in codes(validate_candidate(
        outside, parent, {}, 4, 3, [], _OUTER_ONLY_TC, []))


# ------------------------------------------------------------- survey level
_GOOD_PAYLOAD = {
    "candidates": [
        {"primitives": [{"op": "tune", "tune": {"structure_name": "bulge",
                                                "param": "n", "toggle": 1, "value": 4.0}}],
         "physical_motivation": "m", "expected_C_prime": "{disk,bulge}",
         "novelty_claim": "n axis", "expected_behavior_tag": "a",
         "pred_bic": 900.0},
        {"primitives": [{"op": "tune", "tune": {"structure_name": "agn",
                                                "param": "mag", "value": 12.5}}],
         "physical_motivation": "m", "expected_C_prime": "{disk,bulge,agn}",
         "novelty_claim": "mag axis", "expected_behavior_tag": "b",
         "pred_bic": 950.0},
    ],
}


def test_validate_survey_counts_and_tags(mini_graph):
    import copy

    graph, label = mini_graph
    good = SurveyResponse(**copy.deepcopy(_GOOD_PAYLOAD))
    report = validate_survey(good, graph, label)
    assert report.ok, [i.message for i in report.errors]

    payload = copy.deepcopy(_GOOD_PAYLOAD)
    payload["candidates"][1]["expected_behavior_tag"] = "a"
    dup_tags = SurveyResponse(**payload)
    assert any(i.code == "E_TAG_DUP" for i in validate_survey(dup_tags, graph, label).errors)


# --------------------------------------- opening companion scene fixture
_SK_DISK = {"structure_name": "disk", "component_type": "sersic", "mag": 16.0,
            "re_px": 23.0, "n": 1, "q": 0.8, "pa_deg": 30.0,
            "x_px": 100.0, "y_px": 100.0, "toggles": {"n": 0}}
_SK_BULGE = {"structure_name": "bulge", "component_type": "sersic", "mag": 18.0,
             "re_px": 1.5, "n": 4.0, "q": 0.9, "pa_deg": 0.0}
_SK_BAR = {"structure_name": "bar", "component_type": "sersic", "mag": 17.5,
           "re_px": 6.0, "n": 0.5, "q": 0.4, "pa_deg": 60.0,
           "toggles": {"n": 0}}
_SK_SS = {"structure_name": "singlesersic", "component_type": "sersic",
          "mag": 15.5, "re_px": 25.0, "q": 0.9, "pa_deg": 0.0}
_FX_OUTER = {"structure_name": "companion", "component_type": "sersic",
             "mag": 19.0, "re_px": 2.5, "x_px": 160.0, "y_px": 100.0}
_FX_EMBED = {"structure_name": "companion", "component_type": "sersic",
             "mag": 19.0, "re_px": 2.5, "x_px": 110.0, "y_px": 100.0}


def _skel(comps, **kw):
    return make_cand([{"op": "skeleton", "skeleton": {"components": comps}}], **kw)


def _validate_opening(cand, parent=None):
    return validate_candidate(cand, parent or [], {}, 4, 3, [], [], [],
                              is_root_opening=True)


def test_opening_fixture_outer_passes():
    # disk Re=23 -> fixture at dx=+60 clears the 1*Re ellipse (~19 px in
    # that direction)
    issues = _validate_opening(_skel([dict(_SK_DISK), dict(_SK_BULGE),
                                      dict(_FX_OUTER)]))
    assert not [i for i in issues if i.code in ("E_OPENING",
                                                "E_COMPANION_EMBEDDED")]


def test_opening_fixture_annulus_passes():
    # 2026-12-10 boundary: a fixture at 1*Re < dx=+30 < 2*Re (the
    # adjacent-companion annulus, KILOGAS_48-class blob) is admitted —
    # it was rejected under the old 2*Re line
    annulus = {"structure_name": "companion", "component_type": "sersic",
               "mag": 19.0, "re_px": 2.5, "x_px": 130.0, "y_px": 100.0}
    issues = _validate_opening(_skel([dict(_SK_DISK), dict(_SK_BULGE),
                                      dict(annulus)]))
    assert not [i for i in issues if i.code in ("E_OPENING",
                                                "E_COMPANION_EMBEDDED")]


def test_opening_fixture_full_ladder_len4():
    # disk+bulge+bar+companion = 4 components (max_length raised for the fixture)
    issues = _validate_opening(_skel([dict(_SK_DISK), dict(_SK_BULGE),
                                      dict(_SK_BAR), dict(_FX_OUTER)]))
    assert not [i for i in issues if i.code in ("E_OPENING",
                                                "E_COMPANION_EMBEDDED")]


def test_opening_fixture_singlesersic_legal():
    # {singlesersic, companion} is the legal single-regime co-tenancy
    issues = _validate_opening(_skel([dict(_SK_SS), dict(_FX_OUTER)]))
    assert not [i for i in issues if i.code in ("E_OPENING",
                                                "E_COMPANION_EMBEDDED",
                                                "E_MULTIPLICITY")]


def test_opening_fixture_embedded_rejected():
    # fixture centre at dx=+10, inside the skeleton disk's 1*Re ellipse
    issues = _validate_opening(_skel([dict(_SK_DISK), dict(_SK_BULGE),
                                      dict(_FX_EMBED)]))
    emb = [i for i in issues if i.code == "E_COMPANION_EMBEDDED"]
    assert emb and "skeleton" in emb[0].message


def test_opening_fixture_anchor_falls_back_to_parent_centre():
    # disk WITHOUT x/y (transcription defaults it to the root centre) — the
    # gate falls back to the parent A.0 inventory centre (100, 100)
    disk_noc = {k: v for k, v in _SK_DISK.items() if k not in ("x_px", "y_px")}
    parent = [{"name": "singlesersic", "type": "sersic", "x": 100.0, "y": 100.0,
               "mag": 15.5, "re": 25.0, "re_effective": 25.0, "q": 0.9,
               "pa": 0.0, "toggles": {}}]
    issues = _validate_opening(_skel([disk_noc, dict(_FX_EMBED)]), parent=parent)
    assert any(i.code == "E_COMPANION_EMBEDDED" for i in issues)


# ------------------------------------- main-galaxy identity (KILOGAS_17)
# target/root centre (282.5, 282.5) — the cutout is built on the target
_ROOT17 = [{"name": "singlesersic", "type": "sersic", "x": 282.5, "y": 282.5,
            "mag": 14.0, "re": 20.0, "re_effective": 20.0, "q": 0.9,
            "pa": 0.0, "toggles": {}}]


def test_opening_identity_swap_rejected():
    # the KILOGAS_17 failure: main anchored on the brighter neighbour at
    # (236,266) while the companion fixture sits on the TARGET (281,286) —
    # the fixture is closer to the root centre than the main anchor
    disk_nb = {"structure_name": "disk", "component_type": "sersic",
               "mag": 14.5, "re_px": 22.0, "n": 1, "q": 0.6, "pa_deg": 30.0,
               "x_px": 236.0, "y_px": 266.0, "toggles": {"n": 0}}
    fx_target = {"structure_name": "companion", "component_type": "sersic",
                 "mag": 15.8, "re_px": 6.0, "x_px": 281.0, "y_px": 286.0}
    issues = _validate_opening(_skel([disk_nb, fx_target]), parent=_ROOT17)
    emb = [i for i in issues if i.code == "E_MAIN_IDENTITY"]
    # both signatures fire: the drift (49.3 px off-target) AND the swap
    assert any("swap" in i.message for i in emb)
    assert any("re-anchor" in i.message for i in emb)


def test_opening_identity_drift_rejected():
    # main anchored >15 px off the target centre with NO fixture there
    # either — the skeleton models a neighbour
    disk_nb = {"structure_name": "singlesersic", "component_type": "sersic",
               "mag": 14.0, "re_px": 18.0, "n": 2.5, "q": 0.65, "pa_deg": 30.0,
               "x_px": 236.0, "y_px": 266.0, "toggles": {"n": 1}}
    issues = _validate_opening(_skel([disk_nb]), parent=_ROOT17)
    assert any(i.code == "E_MAIN_IDENTITY" and "re-anchor" in i.message
               for i in issues)


def test_opening_identity_clean_centre_passes():
    # main anchored ON the target (within a few px) with an outer fixture:
    # no identity issue
    disk_t = {"structure_name": "disk", "component_type": "sersic",
              "mag": 14.0, "re_px": 20.0, "n": 1, "q": 0.9, "pa_deg": 0.0,
              "x_px": 283.0, "y_px": 282.0, "toggles": {"n": 0}}
    fx_nb = {"structure_name": "companion", "component_type": "sersic",
             "mag": 14.5, "re_px": 22.0, "x_px": 236.0, "y_px": 266.0}
    issues = _validate_opening(_skel([disk_t, fx_nb]), parent=_ROOT17)
    assert not [i for i in issues if i.code == "E_MAIN_IDENTITY"]


def test_opening_fixture_two_companions_rejected():
    issues = _validate_opening(_skel([
        dict(_SK_DISK), dict(_FX_OUTER),
        {"structure_name": "companion2", "component_type": "psf",
         "mag": 19.5, "x_px": 200.0, "y_px": 100.0}]))
    assert any(i.code == "E_OPENING" and "ONE companion" in i.message
               for i in issues)


def test_opening_fixture_missing_xy_rejected():
    fx = {k: v for k, v in _FX_OUTER.items() if k not in ("x_px", "y_px")}
    issues = _validate_opening(_skel([dict(_SK_DISK), fx]))
    assert any(i.code == "E_OPENING" and "x_px/y_px" in i.message
               for i in issues)


def test_opening_fixture_bad_type_rejected():
    issues = _validate_opening(_skel([dict(_SK_DISK),
                                      {"structure_name": "companion",
                                       "component_type": "devauc",
                                       "mag": 19.0, "x_px": 160.0,
                                       "y_px": 100.0}]))
    assert any(i.code == "E_OPENING" and "psf' or 'sersic'" in i.message
               for i in issues)
