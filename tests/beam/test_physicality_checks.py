"""Tests for the expert-round-2 physicality checks in src/beam/physicality.py.

compute_mech_checks(graph, state) needs only graph.g.graph["meta"] and
state["inventory"] (+ state["artifacts"] for the .cons-dependent lens flat
check) — a tiny stub graph suffices.
"""

from __future__ import annotations

import os

from beam.physicality import compute_mech_checks


class _G:
    def __init__(self, meta=None):
        class _Inner:
            pass

        self.g = _Inner()
        self.g.graph = {"meta": meta or {}}


def _comp(name, ctype="sersic", **kw):
    d = {"number": None, "name": name, "type": ctype, "x": 128.0, "y": 128.0,
         "mag": 17.0, "re": 5.0, "n": None, "q": 0.7, "pa": 0.0, "toggles": {}}
    d.update(kw)
    if d.get("re") is not None:
        d["re_effective"] = d["re"] * (1.68 if ctype == "expdisk" else 1.0)
    return d


def _checks(comps, meta=None, state_extra=None):
    st = {"inventory": comps, "artifacts": {}}
    st.update(state_extra or {})
    return {(c["check"], c["severity"]): c["detail"] for c in compute_mech_checks(_G(meta), st)}


def _has(checks, check, severity="hard", substr=""):
    for (ck, sev), detail in checks.items():
        if ck == check and sev == severity and substr in detail:
            return True
    return False


# ------------------------------------------------------------------- onion
def test_onion_nested_ok():
    comps = [
        _comp("disk", "expdisk", re=12.0, q=0.8, pa=10.0, mag=16.0),
        _comp("lens", q=0.8, pa=10.0, re=8.0, n=0.3, mag=17.0),
        _comp("bar", q=0.35, pa=40.0, re=4.0, n=0.5, mag=17.5),
        _comp("bulge", q=0.8, pa=0.0, re=1.5, n=2.0, mag=18.0),
    ]
    checks = _checks(comps)
    assert not any(ck == "onion" for ck, _ in checks)


def test_onion_crossing_detected():
    # lens nearly as large as the disk with a different PA -> ellipse crossing
    comps = [
        _comp("disk", "expdisk", re=6.0, q=0.85, pa=0.0, mag=16.0),
        _comp("lens", q=0.6, pa=90.0, re=9.5, n=0.3, mag=17.0),
        _comp("bar", q=0.35, pa=40.0, re=4.0, n=0.5, mag=17.5),
        _comp("bulge", q=0.8, re=1.5, n=2.0, mag=18.0),
    ]
    checks = _checks(comps)
    assert _has(checks, "onion", "hard", "lens")


def test_onion_skipped_for_oblique_disk():
    comps = [
        _comp("disk", "expdisk", re=10.0, q=0.25, pa=0.0, mag=16.0),
        _comp("lens", q=0.6, pa=90.0, re=9.5, n=0.3, mag=17.0),
    ]
    checks = _checks(comps)
    assert not any(ck == "onion" for ck, _ in checks)


def test_onion_bulge_mismatch_exempted():
    # a round bulge laterally wider than a needle bar: the normal configuration
    comps = [
        _comp("disk", "expdisk", re=12.0, q=0.9, pa=0.0, mag=16.0),
        _comp("bar", q=0.10, pa=0.0, re=6.0, n=0.5, mag=17.5),
        _comp("bulge", q=0.85, pa=0.0, re=2.0, n=2.0, mag=18.0),
    ]
    checks = _checks(comps)
    assert not any(ck == "onion" for ck, _ in checks)


def test_onion_bar_in_lens_identity_inversion_kept():
    # bar ROUNDER than lens is itself the pathology — must NOT be exempted
    comps = [
        _comp("disk", "expdisk", re=12.0, q=0.9, pa=0.0, mag=16.0),
        _comp("lens", q=0.27, pa=0.0, re=6.0, n=0.3, mag=17.0),
        _comp("bar", q=0.53, pa=0.0, re=5.5, n=0.5, mag=17.5),
    ]
    checks = _checks(comps)
    assert _has(checks, "onion", "hard", "bar")
    assert _has(checks, "shape_order", "hard", "q_bar")


# ------------------------------------------- area ordering (rule B, always on)
def test_onion_area_inversion_flat_disk():
    # KILOGAS_120 A.8 geometry: flat residual disk (7.7% flux) vs the round
    # lens carrying the main body — the area layer fires even though the
    # directional layer is skipped in the flat-disk regime
    comps = [
        _comp("disk", "expdisk", re=15.62, q=0.2575, pa=-49.7, mag=18.49),
        _comp("lens", q=0.846, pa=-35.6, re=23.84, n=0.36, mag=15.91),
    ]
    checks = _checks(comps)
    assert _has(checks, "onion", "hard", "area")
    assert not _has(checks, "onion", "hard", "pokes")  # directional still skipped


def test_onion_area_ok_nested():
    comps = [
        _comp("disk", "expdisk", re=12.0, q=0.8, pa=10.0, mag=16.0),
        _comp("lens", q=0.8, pa=10.0, re=8.0, n=0.3, mag=17.0),
    ]
    checks = _checks(comps)
    assert not _has(checks, "onion", "hard", "area")


def test_onion_area_bulge_exempt():
    # POLICY CHANGE 2026-10-10 (user override, KILOGAS_114 retrospective):
    # in the flat-disk regime the rounder-bulge exemption still voids the
    # two classic layers, but the new AREA CAPS (bulge <= 50% of the disk's
    # 2*Re area) are NOT exempt — this former "normal edge-on" fixture (82%
    # of the thin disk) now draws a hard cap flag. The exemption itself
    # still holds for the classic layers (no area-exceeds/pokes-out entries).
    comps = [
        _comp("disk", "expdisk", re=10.0, q=0.25, pa=0.0, mag=16.0),
        _comp("bulge", q=0.9, pa=0.0, re=8.0, n=2.0, mag=17.0),
    ]
    checks = _checks(comps)
    assert _has(checks, "onion", "hard", "flat disk's area")   # the cap fires
    assert not _has(checks, "onion", "hard", "area exceeds")   # exempt layer
    assert not _has(checks, "onion", "hard", "pokes out")


# --------------------------------------- anchored flat-disk skip (rule A)
def test_flat_disk_contradicted_by_q_iso_anchor():
    # fitted q=0.26 vs image anchor q_iso=0.79: the skip is lifted, the
    # inconsistency is flagged (note-level since jwst/1071 — q_iso is a
    # coarse anchor, no PASS veto) and the directional layer re-arms
    comps = [
        _comp("disk", "expdisk", re=15.62, q=0.2575, pa=-49.7, mag=18.49),
        _comp("lens", q=0.846, pa=-35.6, re=23.84, n=0.36, mag=15.91),
    ]
    checks = _checks(comps, meta={"q_iso_outer": 0.79})
    assert _has(checks, "disk_shape_inconsistency", "note")
    assert _has(checks, "onion", "hard", "pokes")


def test_flat_disk_corroborated_by_q_iso_anchor():
    # genuinely flat galaxy (anchor q_iso=0.28): skip stands, no flag; the
    # area layer stays armed but the small lens does not fire it
    comps = [
        _comp("disk", "expdisk", re=15.62, q=0.2575, pa=-49.7, mag=16.0),
        _comp("lens", q=0.6, pa=-35.6, re=5.0, n=0.3, mag=18.5),
    ]
    checks = _checks(comps, meta={"q_iso_outer": 0.28})
    assert not _has(checks, "disk_shape_inconsistency")
    assert not _has(checks, "onion", "hard", "pokes")
    assert not _has(checks, "onion", "hard", "area")


def test_flat_disk_corroborated_by_stage1_edge_on_text():
    # explicit Stage-1 edge-on classification corroborates even when the
    # anchor disagrees
    g = _G({"q_iso_outer": 0.79})
    g.g.graph["stage1"] = {"morphology": "edge-on disk with a dust lane"}
    st = {"inventory": [
        _comp("disk", "expdisk", re=15.62, q=0.2575, pa=-49.7, mag=16.0),
        _comp("lens", q=0.6, pa=0.0, re=5.0, n=0.3, mag=18.5),
    ], "artifacts": {}}
    checks = {(c["check"], c["severity"]) for c in compute_mech_checks(g, st)}
    assert all(c["check"] != "disk_shape_inconsistency" for c in compute_mech_checks(g, st))


def test_flat_disk_legacy_graph_without_anchor():
    # graphs initialised before q_iso existed: no anchor -> legacy skip
    comps = [
        _comp("disk", "expdisk", re=15.62, q=0.2575, pa=-49.7, mag=18.49),
        _comp("lens", q=0.846, pa=-35.6, re=23.84, n=0.36, mag=15.91),
    ]
    g = _G({})
    g.g.graph["stage1"] = {"morphology": "disk galaxy, face-on, spiral arms"}
    st = {"inventory": comps, "artifacts": {}}
    raw = compute_mech_checks(g, st)
    # no anchor: no inconsistency flag, directional stays skipped — but the
    # always-on area layer still catches the inversion (rule B backstop)
    assert not any(c["check"] == "disk_shape_inconsistency" for c in raw)
    assert not any("pokes out" in c["detail"] for c in raw if c["check"] == "onion")
    assert any("area exceeds" in c["detail"] for c in raw if c["check"] == "onion")


# ------------------------------------------------------------- q priors
def test_bulge_q_bands():
    # hard below 0.3 (was 0.4), note 0.3-0.4 (was 0.4-0.5)
    assert _has(_checks([_comp("bulge", q=0.25, re=2.0, n=2.0)]), "shape_prior", "hard", "bulge q")
    c35 = _checks([_comp("bulge", q=0.35, re=2.0, n=2.0)])
    assert _has(c35, "prior", "note", "bulge q") and not _has(c35, "shape_prior", "hard", "bulge q")
    for q_clean in (0.45, 0.55):
        c = _checks([_comp("bulge", q=q_clean, re=2.0, n=2.0)])
        assert not _has(c, "shape_prior", "hard", "bulge q")
        assert not _has(c, "prior", "note", "bulge q")


def test_lens_q_hard():
    assert _has(_checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                         _comp("lens", q=0.45, re=6.0, n=0.3)]),
                "shape_prior", "hard", "lens q")


def test_bar_q_note_band():
    c = _checks([_comp("bar", q=0.55, re=4.0, n=0.5)])
    assert _has(c, "shape_prior", "note", "round-bar") and not _has(c, "axis_ratio", "hard")
    # 0.5 < q <= 0.7 is the round-bar watch band (cap 0.8 -> 0.7, 2026-10-28
    # expert call: q>0.7 is not bar-like; KILOGAS_113/291/361 ruled non-bar)
    c65 = _checks([_comp("bar", q=0.65, re=4.0, n=0.5)])
    assert _has(c65, "shape_prior", "note", "round-bar") and not _has(c65, "axis_ratio", "hard")
    c75 = _checks([_comp("bar", q=0.75, re=4.0, n=0.5)])
    assert _has(c75, "axis_ratio", "hard")          # above the 0.7 cap now
    assert _has(_checks([_comp("bar", q=0.85, re=4.0, n=0.5)]), "axis_ratio", "hard")


def test_bar_q_needle_floor_fixed_no_psf_coupling():
    # fixed astronomer-mandated floor at 0.15: q < 0.15 hard, 0.15-0.2 note —
    # and NO PSF-coupled minor-axis check (2*Re*q >= FWHM_PSF was removed
    # 2026-10-09: for small-Re bars its implied q floor rose far above 0.15
    # and over-rejected legitimate bars)
    assert _has(_checks([_comp("bar", q=0.10, re=4.0, n=0.5)]),
                "shape_prior", "hard", "needle")
    assert _has(_checks([_comp("bar", q=0.18, re=4.0, n=0.5)]),
                "shape_prior", "note", "needle")
    # small-Re bar with q >= 0.15 but 2*Re*q < PSF FWHM: no hard entry
    c = _checks([_comp("bar", q=0.2, re=1.0, n=0.5)],
                meta={"psf_fwhm_px": 3.0})  # 2*Re*q = 0.4 < 3.0
    assert not any("unresolved" in d for d in c.values())
    assert not any(sev == "hard" and ck == "shape_prior" for ck, sev in c)


def test_q_bar_vs_q_lens():
    comps = [_comp("lens", q=0.7, re=6.0, n=0.3), _comp("bar", q=0.75, re=4.0, n=0.5)]
    # bar q=0.75 >= lens q=0.7 (also above the 0.7 cap since 2026-10-28);
    # shape_order must fire independently of the axis_ratio family
    assert _has(_checks(comps), "shape_order", "hard", "q_bar")
    assert not _has(_checks([_comp("lens", q=0.7, re=6.0, n=0.3),
                             _comp("bar", q=0.4, re=4.0, n=0.5)]), "shape_order", "hard")


# ------------------------------------------------------------- n priors
def test_lens_n_bands():
    disk = _comp("disk", "expdisk", re=12.0, mag=16.0)
    assert _has(_checks([disk, _comp("lens", re=6.0, n=0.7)]), "profile_prior", "hard", "lens n")
    c = _checks([disk, _comp("lens", re=6.0, n=0.55)])
    assert _has(c, "profile_prior", "note") and not _has(c, "profile_prior", "hard", "lens n")
    assert not _has(_checks([disk, _comp("lens", re=6.0, n=0.3)]), "profile_prior", "hard")


def test_outerdisk_n_hard():
    assert _has(_checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                         _comp("outerdisk", q=0.8, re=25.0, n=1.2)]),
                "profile_prior", "hard", "outerdisk n")


def test_lens_flat_degeneration_removed():
    # the lens flat-degeneration sub-check (n<=0.1 AND Re>=0.9*cap) was removed
    # together with candidate-declared bands — with the default bound set only,
    # self-imposed caps no longer exist to hit
    comps = [_comp("disk", "expdisk", re=12.0, mag=16.0),
             _comp("lens", number=1, re=5.5, n=0.1, q=0.7)]
    out = compute_mech_checks(_G({}), {"inventory": comps, "artifacts": {}})
    assert not any("flat degeneration" in c["detail"] for c in out)


# ------------------------------------------------------------- mu0 order
def test_bar_size_floor_buried_bar_fires():
    """User rule 2026-11-18: max(Re_bar·|sin dPA|/(Re_disk·q_disk),
    Re_bar·|cos dPA|/Re_disk) <= 0.15 -> hard mech-FAIL. A buried bar with
    no bulge in the model and q > 0.3 carries the bulge-identity hint."""
    comps = [
        _comp("disk", "sersic", re=26.3, q=0.844, pa=-30.5, mag=16.4, n=1.0),
        _comp("bar", q=0.39, pa=-25.9, re=1.86, n=0.5, mag=16.6),
    ]
    checks = _checks(comps)
    assert _has(checks, "bar_size_floor", "hard", "0.070 <= 0.15")
    assert _has(checks, "bar_size_floor", "hard", "possibly a BULGE")
    assert _has(checks, "bar_size_floor", "hard", "remove(bar)")


def test_bar_size_floor_extended_bar_clean():
    comps = [
        _comp("disk", "sersic", re=26.3, q=0.844, pa=-30.5, mag=16.4, n=1.0),
        _comp("bar", q=0.603, pa=-25.9, re=19.5, n=0.5, mag=16.6),
        _comp("bulge", q=0.306, pa=-4.2, re=9.4, n=4.5, mag=17.4),
    ]
    assert not any(ck == "bar_size_floor" for ck, _ in _checks(comps))


def test_bar_size_floor_orthogonal_clears_minor_axis():
    # Re=3.5 orthogonal to the disk major axis: 3.5/(26.3*0.844)=0.158 > 0.15
    comps = [
        _comp("disk", "sersic", re=26.3, q=0.844, pa=0.0, mag=16.4, n=1.0),
        _comp("bar", q=0.4, pa=90.0, re=3.5, n=0.5, mag=17.0),
    ]
    assert not any(ck == "bar_size_floor" for ck, _ in _checks(comps))


def test_bar_size_floor_no_bulge_hint_when_bulge_present_or_flat_bar():
    # bulge present -> the reclassify hint is suppressed
    comps = [
        _comp("disk", "sersic", re=26.3, q=0.844, pa=-30.5, mag=16.4, n=1.0),
        _comp("bar", q=0.20, pa=60.0, re=2.0, n=0.5, mag=17.0),
        _comp("bulge", q=0.306, pa=-4.2, re=9.4, n=4.5, mag=17.4),
    ]
    checks = _checks(comps)
    assert _has(checks, "bar_size_floor", "hard")
    assert not _has(checks, "bar_size_floor", "hard", "possibly a BULGE")
    # thin bar (q <= 0.3) without a bulge: fires, no bulge hint either
    comps2 = [
        _comp("disk", "sersic", re=26.3, q=0.844, pa=-30.5, mag=16.4, n=1.0),
        _comp("bar", q=0.25, pa=-25.9, re=1.86, n=0.5, mag=16.6),
    ]
    checks2 = _checks(comps2)
    assert _has(checks2, "bar_size_floor", "hard")
    assert not _has(checks2, "bar_size_floor", "hard", "possibly a BULGE")


def test_mu0_bulge_disk_inversion():
    # a faint, low-n bulge is DIMMER at the centre than a compact bright disk
    comps = [
        _comp("disk", "expdisk", re=2.0, mag=14.0, q=0.8),   # compact, bright
        _comp("bulge", q=0.8, re=2.5, n=1.0, mag=20.0),      # faint, extended
    ]
    assert _has(_checks(comps), "mu0_order", "hard", "mu0_bulge")


def test_mu0_bar_check_retired():
    """The mu0_bar > mu0_disk/0.90 check was RETIRED (2026-10-29, user call):
    bar dimness is judged by the < 5% flux existence floor alone — even a far
    fainter bar must not trigger mu0_order here."""
    comps_far_fainter = [
        _comp("disk", "expdisk", re=4.0, mag=16.0, q=0.8),
        _comp("bar", q=0.35, re=15.0, n=0.5, mag=18.0),
        _comp("bulge", q=0.8, re=1.0, n=2.0, mag=19.0),
    ]
    assert not _has(_checks(comps_far_fainter), "mu0_order", "hard", "mu0_bar")


def test_mu0_agn_proxy():
    comps = [
        _comp("disk", "expdisk", re=12.0, mag=16.0, q=0.8),
        _comp("bulge", q=0.8, re=1.5, n=2.0, mag=16.5),
        _comp("agn", "psf", mag=20.0),                        # very faint AGN
    ]
    checks = _checks(comps, meta={"a_psf_px2": 4.25})
    assert _has(checks, "mu0_order", "hard", "mu0_agn")


# ------------------------------------------------------------- flux share
def test_flux_windows_and_lens_bar_order():
    # bar ~17% share (in window); lens brighter than bar -> hard
    comps = [
        _comp("disk", "expdisk", re=12.0, mag=16.0, q=0.8),
        _comp("lens", q=0.7, re=7.0, n=0.3, mag=16.8),
        _comp("bar", q=0.35, re=4.0, n=0.5, mag=17.3),
        _comp("bulge", q=0.8, re=1.5, n=2.0, mag=18.0),
    ]
    checks = _checks(comps)
    assert _has(checks, "flux_share", "hard", "lens flux fraction")
    assert not _has(checks, "flux_share", "note", "bar flux fraction")


def test_flux_duplicate_companion_names_counted():
    # companion + companion2: the total must include BOTH (dict overwrite bug)
    comps = [
        _comp("disk", "expdisk", re=12.0, mag=16.0, q=0.8),
        _comp("bar", q=0.35, re=4.0, n=0.5, mag=17.0),
        {"name": "companion", "type": "psf", "x": 90, "y": 90, "mag": 17.0,
         "re": None, "re_effective": None, "n": None, "q": None, "pa": None, "toggles": {}},
        {"name": "companion2", "type": "psf", "x": 95, "y": 95, "mag": 17.0,
         "re": None, "re_effective": None, "n": None, "q": None, "pa": None, "toggles": {}},
    ]
    # bar mag 17 + two companions mag 17 + disk 16: f_bar = 1/(2*1+2*1)= 0.25? ->
    # disk L=2.512, others 1 each: tot=5.512, f_bar=0.181 (inside window, no note)
    checks = _checks(comps)
    assert not _has(checks, "flux_share", "note", "bar flux fraction")


# --------------------------------------------- administrative disable switch
def test_disable_mech_checks_env(monkeypatch):
    # NOTE: the _checks dict helper collapses same-(check,severity) entries and
    # this fixture fires TWO mu0_order/hard entries (bulge + bar) — assert on
    # the raw list instead.
    def _raw(comps):
        st = {"inventory": comps, "artifacts": {}}
        return [(c["check"], c["severity"], c["detail"])
                for c in compute_mech_checks(_G({}), st)]

    def _present(raw, check, severity="hard", substr=""):
        return any(ck == check and sev == severity and substr in d
                   for ck, sev, d in raw)

    # inventory that fires mu0_order(hard, twice), flux_share hard + note,
    # re_chain(hard)
    inv = [
        _comp("disk", "expdisk", re=2.0, mag=14.0, q=0.8),   # compact bright disk
        _comp("bulge", q=0.8, re=2.5, n=1.0, mag=20.0),      # mu0_bulge >= mu0_disk
        _comp("lens", q=0.7, re=7.0, n=0.3, mag=16.8),       # re >= disk Re_eff, bright
        _comp("bar", q=0.35, re=4.0, n=0.5, mag=21.0),       # faint: f_bar ~0.15%, fl >= fb
    ]
    monkeypatch.delenv("GALMCP_DISABLE_MECH_CHECKS", raising=False)
    base = _raw(inv)
    assert _present(base, "mu0_order", "hard", "mu0_bulge")
    assert _present(base, "flux_share", "hard", "lens flux fraction")
    # bar at ~0.15% share: the HARD existence floor (2026-10-28), not a note
    assert _present(base, "flux_share", "hard", "existence floor")
    assert _present(base, "re_chain", "hard", "re inversion")

    # production setting: whole mu0_order family + flux_share hard severity only
    monkeypatch.setenv("GALMCP_DISABLE_MECH_CHECKS", "mu0_order,flux_share:hard")
    disabled = _raw(inv)
    assert not any(ck == "mu0_order" for ck, _, _ in disabled)
    assert not _present(disabled, "flux_share", "hard")
    # the starved bar's entry WAS the hard floor -> fully disabled with :hard
    assert _present(disabled, "re_chain", "hard", "re inversion")         # others intact

    # bare family name disables both severities
    monkeypatch.setenv("GALMCP_DISABLE_MECH_CHECKS", "flux_share")
    gone = _raw(inv)
    assert not any(ck == "flux_share" for ck, _, _ in gone)

    # unknown family names are ignored (warned once), nothing disabled
    monkeypatch.setenv("GALMCP_DISABLE_MECH_CHECKS", "bogus_family")
    assert _present(_raw(inv), "mu0_order", "hard", "mu0_bulge")


# ------------------- flat-disk regime area caps (KILOGAS_114 A.1)
def test_flat_disk_bulge_area_cap_kilogas114():
    # KILOGAS_114 A.1 geometry: disk Re_eff=45.8, q=0.126 (area 264);
    # bulge Re=34.4, q=0.406 (area 480 = 182% of the disk) — round-bulge
    # exemption (dq=0.28>0.25) voided the area layer and the flat-disk
    # regime skipped directional; the cap must fire (NOT exempt).
    comps = [
        _comp("disk", "expdisk", re=27.25, q=0.126, pa=29.3, mag=15.97),
        _comp("bulge", q=0.406, re=34.40, n=3.76, mag=14.82),
    ]
    checks = _checks(comps)
    assert _has(checks, "onion", "hard", "flat disk's area")
    assert _has(checks, "onion", "hard", "182%")


def test_flat_disk_caps_thresholds():
    # bulge within the 50% cap -> no fire
    ok = _checks([
        _comp("disk", "expdisk", re=27.25, q=0.126, pa=29.3, mag=15.97),
        _comp("bulge", q=0.8, re=8.0, n=2.0, mag=17.0),      # 51/264 = 19%
    ])
    assert not _has(ok, "onion", "hard", "flat disk's area")
    # bar above the 70% cap -> fires (bar q round-ish keeps the area high)
    bad = _checks([
        _comp("disk", "expdisk", re=27.25, q=0.126, pa=29.3, mag=15.97),
        _comp("bar", q=0.5, re=30.0, n=0.5, mag=15.5),       # 450/264 = 170%
    ])
    assert _has(bad, "onion", "hard", "flat disk's area")
    # bar within cap -> silent
    okb = _checks([
        _comp("disk", "expdisk", re=27.25, q=0.126, pa=29.3, mag=15.97),
        _comp("bar", q=0.4, re=12.0, n=0.5, mag=15.5),       # 58/264 = 22%
    ])
    assert not _has(okb, "onion", "hard", "flat disk's area")


def test_round_disk_no_flat_caps():
    # a round disk (q=0.6): the caps are flat-disk-regime-only; a big round
    # bulge there is handled by the ordinary layers (exempted here by the
    # round-bulge rule) — the cap block must stay silent
    checks = _checks([
        _comp("disk", "expdisk", re=27.25, q=0.6, pa=29.3, mag=15.97),
        _comp("bulge", q=0.9, re=34.40, n=3.76, mag=14.82),  # dq=0.3>0.25
    ])
    assert not _has(checks, "onion", "hard", "flat disk's area")


def test_flux_existence_floors():
    """Expert floors 2026-10-28 (HARD): bulge <3% / bar <5% of total model
    light -> the component should not exist or its flux was over-absorbed —
    mech-FAIL; distinct from the 10-40% band note."""
    # disk 16.0 dominates; bulge mag 22 (~1% of disk+bulge light) -> below floor
    c = _checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                 _comp("bulge", q=0.9, re=1.5, n=2.0, mag=22.0)])
    assert _has(c, "flux_share", "hard", "existence floor") and \
        _has(c, "flux_share", "hard", "bulge flux fraction")
    # a healthy bulge share (mag 18 vs disk 16 -> ~9%) -> no existence note
    ok = _checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                  _comp("bulge", q=0.9, re=1.5, n=2.0, mag=18.0)])
    assert not any("existence floor" in str(v) for v in ok.values())
    # bar at mag 23 (~1.6%) -> below the 5% floor (existence note, not band note)
    cb = _checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                  _comp("bar", q=0.3, re=4.0, n=0.5, mag=23.0)])
    assert _has(cb, "flux_share", "hard", "existence floor") and \
        _has(cb, "flux_share", "hard", "bar flux fraction")
    # bar at mag 18.8 (~7.6% of total: above the 5% floor, below the 10%
    # band edge -> band-note wording, no existence floor)
    cband = _checks([_comp("disk", "expdisk", re=12.0, mag=16.0),
                     _comp("bar", q=0.3, re=4.0, n=0.5, mag=18.8)])
    notes = [str(v) for v in cband.values() if "bar flux" in str(v)]
    assert notes and not any("existence floor" in n for n in notes)


def test_bulge_re_at_most_half_disk():
    """re_ratio (hard, expert call 2026-10-29): with both bulge and disk,
    re_bulge must not exceed 0.5 * re_disk — compared in EFFECTIVE radii
    (expdisk re_effective = 1.68 * Rs, the record path's stored field)."""
    # bulge 5.5 vs 0.5*10.08=5.04 -> hard (Rs conversion exercised)
    inv = [_comp("disk", "expdisk", re=6.0),   # Rs=6 -> re_eff=10.08
           _comp("bulge", q=0.9, re=5.5, n=2.0)]
    assert _has(_checks(inv), "re_ratio", "hard", "re_bulge")
    # bulge 4.9 vs 5.04 -> clean
    ok = _checks([_comp("disk", "expdisk", re=6.0),
                  _comp("bulge", q=0.9, re=4.9, n=2.0)])
    assert not _has(ok, "re_ratio")
    # no disk -> never fires
    assert not _has(_checks([_comp("singlesersic", re=5.0)]), "re_ratio")
    # bar-identity repair hint (user rule 2026-11-19): a flat oversized bulge
    # (q <= 0.7) with no AGN -> reclassify(bulge->bar) + add compact bulge;
    # with an AGN already present -> reclassify alone; round bulge (q > 0.7)
    # -> no bar-identity hint
    no_agn = _checks([_comp("disk", "expdisk", re=6.0),
                      _comp("bulge", q=0.35, re=5.5, n=2.0)])
    assert _has(no_agn, "re_ratio", "hard", "reclassify(bulge->bar)")
    assert _has(no_agn, "re_ratio", "hard", "add(bulge, compact round core")
    with_agn = _checks([_comp("disk", "expdisk", re=6.0),
                        _comp("bulge", q=0.35, re=5.5, n=2.0),
                        _comp("agn", "psf")])
    assert _has(with_agn, "re_ratio", "hard", "reclassify stands alone") \
        or _has(with_agn, "re_ratio", "hard", "the reclassify stands alone")
    assert "add(bulge, compact round core" not in with_agn[("re_ratio", "hard")]
    round_bulge = _checks([_comp("disk", "expdisk", re=6.0),
                           _comp("bulge", q=0.9, re=5.5, n=2.0)])
    assert "bar-identity repair" not in round_bulge[("re_ratio", "hard")]


# ------------------------------------------------------- companion_embedding
_OUTER_ONLY_TC = {"issued": "2026-12-09", "text": "outer-only", "active": True,
                  "forbid_structures": [],
                  "restrict_structures": {"companion": "outer-only"}}


def _checks_tc(comps, tcs, meta=None):
    g = _G(meta)
    g.g.graph["temporary_constraints"] = tcs
    st = {"inventory": comps, "artifacts": {}}
    return {(c["check"], c["severity"]): c["detail"]
            for c in compute_mech_checks(g, st)}


def test_companion_embedding_fires_inside_ellipse():
    # disk Re=20, q=0.7, PA=0 -> 1*Re ellipse semi-minor 14 toward +x
    # (2026-12-10 boundary, was 2*Re); companion centre at dx=+12 (fitted):
    # inside
    comps = [_comp("disk", "sersic", re=20.0, q=0.7, pa=0.0, mag=16.0, n=1.0),
             _comp("companion", re=3.0, x=140.0, y=128.0, mag=19.0)]
    checks = _checks_tc(comps, [_OUTER_ONLY_TC])
    assert _has(checks, "companion_embedding", "hard", "companion centre")
    assert _has(checks, "companion_embedding", "hard", "EMBEDDED")


def test_companion_embedding_annulus_clean():
    # 2026-12-10 boundary: 1*Re < dx=+16 < 2*Re (the adjacent-companion
    # annulus, KILOGAS_48-class) — clean now, was a hard fail at 2*Re
    comps = [_comp("disk", "sersic", re=20.0, q=0.7, pa=0.0, mag=16.0, n=1.0),
             _comp("companion", re=3.0, x=144.0, y=128.0, mag=19.0)]  # dx=+16
    checks = _checks_tc(comps, [_OUTER_ONLY_TC])
    assert not any(ck == "companion_embedding" for ck, _ in checks)


def test_companion_embedding_clear_outside():
    comps = [_comp("disk", "sersic", re=20.0, q=0.7, pa=0.0, mag=16.0, n=1.0),
             _comp("companion", re=3.0, x=200.0, y=128.0, mag=19.0)]  # dx=+72
    checks = _checks_tc(comps, [_OUTER_ONLY_TC])
    assert not any(ck == "companion_embedding" for ck, _ in checks)


def test_companion_embedding_inactive_without_restriction():
    # same embedded geometry, no constraint registered (expert/legacy run):
    # the check family stays silent — old graphs replay unchanged
    comps = [_comp("disk", "sersic", re=20.0, q=0.7, pa=0.0, mag=16.0, n=1.0),
             _comp("companion", re=3.0, x=140.0, y=128.0, mag=19.0)]
    assert not any(ck == "companion_embedding"
                   for ck, _ in _checks_tc(comps, []))
    plain_forbid = [dict(_OUTER_ONLY_TC, forbid_structures=["companion"],
                         restrict_structures={})]
    assert not any(ck == "companion_embedding"
                   for ck, _ in _checks_tc(comps, plain_forbid))
    inactive = [dict(_OUTER_ONLY_TC, active=False)]
    assert not any(ck == "companion_embedding"
                   for ck, _ in _checks_tc(comps, inactive))


def test_companion_embedding_singlesersic_anchor_and_drift():
    # single-Sérsic regime: the singlesersic anchors (Re=15, q=0.9 ->
    # 1*Re ellipse semi-minor 13.5 toward +x, 2026-12-10 boundary);
    # a companion ADDED outside but DRIFTING to dx=+12 after the
    # free-centre fit is caught by the record-time fitted-centre test
    comps = [_comp("singlesersic", re=15.0, q=0.9, pa=0.0, mag=15.5, n=3.0),
             _comp("companion", re=3.0, x=140.0, y=128.0, mag=19.0)]  # dx=+12
    checks = _checks_tc(comps, [_OUTER_ONLY_TC])
    assert _has(checks, "companion_embedding", "hard", "singlesersic 1*Re ellipse")
