"""MCTS candidate generator (token-free): PUCT selection over the shared
beam machinery — no perception, no VLM, no tokens.

Selected per run at ``beam_init(candidate_generator="mcts")`` (both format
modes); ``survey_round`` hard-refuses under it (E_GENERATOR) and
``mcts_round`` refuses under the vlm generator, so the choice cannot drift
mid-run.

Comparison contract (what this generator isolates):

* Legality is IDENTICAL to the surveyor's: enumerated candidates are
  authored in the same SurveyResponse JSON contract and validated by the
  same rule engine (``validate_candidate`` / ``validate_mb_candidate`` per
  mode, then the survey-level ``validate_survey`` / ``validate_mb_survey``)
  and enqueued through the same ``ingest`` gates (floors, class caps, cells,
  R1/R2 dedup, temporary constraints). Illegal moves are impossible twice
  over: the templates only generate legal moves, and the validators would
  reject anything else — the same gates a VLM candidate must pass.
* The generator differs in exactly two things:
    1. who performs candidate generation — a DETERMINISTIC scripted
       enumerator over a fixed library of macro-actions (1-2 semantically
       cohesive primitives, the same action granularity the workflow
       defines), parameterised from the parent state's converged values +
       fixed priors (flux split ~4:6, Re fractions). No image is ever read:
       companions (visual placement), the F1 Fourier mode (lopsidedness
       perception) and the edgedisk slot are deliberately outside the
       action space; lens/outerdisk are outside the branch solution space.
    2. the selection rule — PUCT over per-direction visit/reward statistics
       instead of the surveyor's pred_bic ranking:
           score(s,a) = Q(s,a) + c * P(s,a) * sqrt(ln(N(s)+1) / (1+n(s,a)))
       with P(s,a) the scripted prior (the enumerator emits
       ``pred_bic = -sigma`` so the shared queue machinery — ascending
       pred_bic, truncation shields — behaves identically in both arms),
       N(s) = 1 + executed children of s, and Q the mean shaped reward.
* Evaluation is EXACT: each expansion is one real GALFIT/GalfitS fit, so
  there are no random rollouts (meaningless when the simulator is an
  expensive exact fitter). The reward shapes the BIC improvement with the
  code-settled mech verdict:
      convergence != ok  -> invalid evidence, no statistic update
      mech verdict FAIL  -> r = max(0, 0.3*r_bic - 0.1)
      mech verdict PASS  -> r = 0.4 + 0.6*r_bic,  r_bic = clip(dBIC/1000, 0, 1)
  Backprop updates only the executed edge's (parent, direction) statistic:
  selection runs over the whole frontier, not a root walk, so deeper
  backprop carries no information the frontier already has.

Loop position (mechanised path, mirrors survey_round — both modes):
    round-0: mcts_round(A.0) authors the ranked opening skeletons (no image)
    then:    apply_candidate -> run_galfit -> beam_record_fit -> mcts_round(state)
"""

from __future__ import annotations

import json
import math
import os
import uuid
from typing import Any

# PUCT exploration constant (sqrt(2), the canonical UCT value)
UCB_C = 1.4142135623730951
# BIC improvement mapped to [0, 1]: >= this counts as a full reward
REWARD_BIC_SCALE = 1000.0

_RE_EQUIV_FLOOR = 0.2   # AGN admission: bulge Re below this is a collapse hint
_RE_EQUIV_BORDER = 0.5  # AGN admission border zone (0.2-0.5 px)


# --------------------------------------------------------------------- reward
def edge_reward(graph, child_metrics: dict, parent_metrics: dict,
                verdict: dict | None) -> float | None:
    """Shaped reward of one executed edge; None = invalid evidence (skip).

    The metric key is the graph's own (mb: gssummary ``bic`` first; galfit:
    ``bic_eff`` first) — both modes share one reward definition.
    """
    from beam.graph import _metric_key

    conv = ((child_metrics or {}).get("convergence") or {}).get("flag", "ok")
    if conv != "ok":
        return None  # sub-converged: the optimiser never explored (no stat)
    new = _metric_key(child_metrics or {})
    if new is None:
        return None
    old = _metric_key(parent_metrics or {})
    dbic = (old - new) if old is not None else 0.0  # positive = improvement
    r_bic = max(0.0, min(dbic, REWARD_BIC_SCALE)) / REWARD_BIC_SCALE
    if (verdict or {}).get("verdict") == "FAIL":
        return max(0.0, 0.3 * r_bic - 0.1)
    return 0.4 + 0.6 * r_bic


# ------------------------------------------------------------ shared helpers
def _companion(name: str) -> bool:
    import re

    return bool(re.match(r"^(companion|comp|secondary|satellite)",
                         name or "", re.I))


def _re_eff(c: dict | None) -> float | None:
    """Effective radius of a raw inventory component (galfit: px — Rs of
    expdisk/edgedisk converted; mb: arcsec, no conversion)."""
    if not c:
        return None
    re_eff = c.get("re_effective")
    if re_eff is None and c.get("re") is not None:
        try:
            re_eff = float(c["re"]) * (
                1.68 if (c.get("type") or "").lower()
                in ("expdisk", "edgedisk") else 1.0)
        except (TypeError, ValueError):
            return None
    try:
        return float(re_eff)
    except (TypeError, ValueError):
        return None


def _q_of(c: dict | None) -> float | None:
    if not c:
        return None
    try:
        return float(c.get("q", c.get("ba")))
    except (TypeError, ValueError):
        return None


def _pa_trusted(c: dict | None, sky: bool = False) -> float | None:
    """A parent PA is a trustworthy anchor only when the component is not
    near-round (q <= 0.9) — a round component's PA is optimiser noise
    (E_WEAK_PA_ANCHOR would fire on a copy). mb inventories key the sky-PA
    under ``pa`` too (arcsec backend fills it from the lyric)."""
    if not c:
        return None
    q = _q_of(c)
    if q is None or q > 0.9 or c.get("pa") is None:
        return None
    try:
        return float(c["pa"])
    except (TypeError, ValueError):
        return None


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(v, hi))


def _stage1_bar_pa(graph) -> float | None:
    try:
        bar = ((graph.g.graph.get("stage1", {})
                .get("detect_bar_lopsidedness") or {}).get("bar") or {})
    except AttributeError:
        return None
    if bar.get("detected") and bar.get("pa_deg") is not None:
        try:
            return float(bar["pa_deg"])
        except (TypeError, ValueError):
            return None
    return None


def _project(graph, parent_inv: list[dict], plain_prims: list[dict]):
    """Mode-aware structural projection (the legality pre-check substrate).
    Returns ``(inventory | None, err)`` in both modes."""
    if graph.mode == "galfits":
        from beam_mb.candidate_schema_mb import project_mb_inventory

        hypo = project_mb_inventory(
            parent_inv, plain_prims,
            graph.g.graph.get("meta", {}).get("bands") or {})
        return (hypo, "" if hypo is not None else "projection failed")
    from beam.signature import apply_primitives_to_inventory

    return apply_primitives_to_inventory(parent_inv, plain_prims)


def _to_plain_galfit(prims: list[dict]) -> list[dict]:
    """Pydantic-input shape -> plain-primitive shape (galfit): ``remove``
    (schema field) -> ``target``; ``tune`` nests under a ``tune`` key in the
    JSON contract while the plain form is flat."""
    out = []
    for p in prims:
        if p.get("op") == "remove" and "target" not in p:
            out.append({"op": "remove", "target": p.get("remove")})
        elif p.get("op") == "tune" and isinstance(p.get("tune"), dict):
            d = dict(p["tune"])
            d["op"] = "tune"
            out.append(d)
        else:
            out.append(p)
    return out


# --------------------------------------------------- galfit enumerator (px)
def _skel_galfit(name: str, m0: float, re_s: float, q: float, pa, cx, cy):
    """One galfit opening-skeleton component (AddParams-shaped, px)."""
    entry = {"structure_name": name, "component_type": "sersic",
             "mag": round(m0, 3), "re_px": round(re_s, 3), "q": q}
    if pa is not None:
        entry["pa_deg"] = round(float(pa), 3)
    if cx is not None:
        entry["x_px"] = round(float(cx), 3)
        entry["y_px"] = round(float(cy), 3)
    if name == "disk":
        # the 2026-11-17 expert-aligned disk mandate: sersic with n=1 FIXED
        entry["n"] = 1
        entry["toggles"] = {"n": 0}
    elif name == "bar":
        entry["n"] = 0.5
        entry["toggles"] = {"n": 0}
    elif name == "bulge":
        entry["n"] = 4          # free from creation (no fixed toggle)
    return entry


def _enumerate_galfit(graph, state_label: str, is_opening: bool) -> list:
    """Deterministic galfit macro-action enumeration (px, N=+Y PA)."""
    from beam.candidate_schema import Candidate
    from beam.digest import build_local_state_description

    state = graph.state(state_label)
    inv = state.get("inventory", [])
    depth = int(state.get("depth", 1))
    names = [str(c.get("name") or "").lower() for c in inv]
    parent_is_single = names == ["singlesersic"]

    def find(name: str):
        return next((c for c in inv if str(c.get("name") or "").lower() == name),
                    None)

    anchor = find("singlesersic") or find("disk")
    mags = [float(c["mag"]) for c in inv if c.get("mag") is not None]
    m0 = min(mags) if mags else 20.0
    re_s = _re_eff(anchor) or 20.0
    cx = anchor.get("x") if anchor else None
    cy = anchor.get("y") if anchor else None
    pa_a = _pa_trusted(anchor)
    bar_pa_hint = _stage1_bar_pa(graph)

    def re_floor() -> float:
        fwhm = graph.g.graph.get("meta", {}).get("psf_fwhm_px")
        return max(0.1, 0.1 * float(fwhm)) if fwhm else 0.1

    raw: list[tuple[str, float, list[dict], str]] = []   # (tag, sigma, prims, motivation)

    if is_opening:
        # round-0: whole-luminous-model skeletons (root A.0 unfitted) — the
        # perception-free regime ladder: singlesersic baseline (elliptical /
        # concentrated-single hypothesis — the root itself when the input is
        # a lone sersic, so the first fit IS the baseline measurement),
        # the standard two-component split, and the full disk+bulge+bar
        # ladder. The disk+bar (bulge-less) jump is deliberately absent
        # (KILOGAS_73: the skip-a-rung decomposition burned its fit).
        disk_c = _skel_galfit("disk", m0 + 0.4, re_s, _q_of(anchor) or 0.6,
                              pa_a, cx, cy)
        bulge_c = _skel_galfit("bulge", m0 + 1.0, max(1.0, re_s / 4.0),
                               0.85, pa_a, cx, cy)
        bar_c = _skel_galfit("bar", m0 + 1.4,
                             _clamp(re_s * 0.35, re_floor() + 0.1, re_s * 0.9),
                             0.35, bar_pa_hint if bar_pa_hint is not None else pa_a,
                             cx, cy)
        single_c = _skel_galfit("singlesersic", m0, re_s,
                                _q_of(anchor) or 0.6, pa_a, cx, cy)
        raw.append(("mcts_skel_disk_bulge", 0.7,
                    [{"op": "skeleton", "skeleton": {"components": [disk_c, bulge_c]}}],
                    "Scripted opening: disk + compact bulge (flux split ~4:6, "
                    "bulge Re = Re_ref/4)."))
        raw.append(("mcts_skel_disk_bulge_bar", 0.6,
                    [{"op": "skeleton", "skeleton": {"components": [disk_c, bulge_c, bar_c]}}],
                    "Scripted opening: disk + bulge + bar (bar Re between "
                    "bulge and disk, PA from the Stage-1 hint when present)."))
        raw.append(("mcts_skel_singlesersic", 0.6,
                    [{"op": "skeleton", "skeleton": {"components": [single_c]}}],
                    "Scripted opening baseline: the single-Sersic model "
                    "(elliptical / concentrated-single hypothesis; the "
                    "cheapest regime check)."))
    elif parent_is_single:
        convert = {"op": "convert", "convert": {"from_name": "singlesersic",
                                                "to_name": "disk",
                                                "to_type": "sersic"}}
        re_anchor = _re_eff(anchor) or 20.0
        raw.append(("mcts_decompose_disk_bulge", 0.9,
                    [convert, {"op": "add", "add": {
                        "structure_name": "bulge", "component_type": "sersic",
                        "mag": round(m0 + 1.0, 3),
                        "re_px": round(max(1.0, re_anchor / 4.0), 3),
                        "n": 4, "q": 0.85, "pa_deg": pa_a,
                        "x_px": cx, "y_px": cy}}],
                    "Scripted decomposition: convert the single Sersic to the "
                    "n=1-fixed disk and add a compact bulge (flux ~4:6)."))
        bar_re = _clamp(re_anchor * 0.35, re_floor() + 0.1, re_anchor * 0.9)
        raw.append(("mcts_decompose_disk_bar",
                    0.7 if bar_pa_hint is not None else 0.5,
                    [convert, {"op": "add", "add": {
                        "structure_name": "bar", "component_type": "sersic",
                        "mag": round(m0 + 1.5, 3), "re_px": round(bar_re, 3),
                        "n": 0.5, "q": 0.35,
                        "pa_deg": bar_pa_hint if bar_pa_hint is not None else pa_a,
                        "x_px": cx, "y_px": cy, "toggles": {"n": 0}}}],
                    "Scripted decomposition: disk + bar (n=0.5 fixed); PA "
                    "anchored on the Stage-1 bar direction when available."))
        raw.append(("mcts_add_agn", 0.5,
                    [{"op": "add", "add": {
                        "structure_name": "agn", "component_type": "psf",
                        "mag": round(m0 + 2.5, 3),
                        "x_px": cx, "y_px": cy}}],
                    "Scripted competing variant: single Sersic + psf point "
                    "core (central positive residual hypothesis)."))
    else:
        disk = find("disk")
        bulge = find("bulge")
        bar = find("bar")
        agn = find("agn")
        disk_re = _re_eff(disk)
        bulge_re = _re_eff(bulge)
        disk_pa = _pa_trusted(disk)

        _desc, triggers = build_local_state_description(graph, state_label, {})

        if disk is not None and bulge is None:
            raw.append(("mcts_add_bulge", 0.9,
                        [{"op": "add", "add": {
                            "structure_name": "bulge", "component_type": "sersic",
                            "mag": round(m0 + 1.0, 3),
                            "re_px": round(max(1.0, (disk_re or 20.0) / 4.0), 3),
                            "n": 4, "q": 0.85, "pa_deg": disk_pa,
                            "x_px": cx, "y_px": cy}}],
                        "Scripted central skeleton completion: compact bulge "
                        "inside the disk (Re = Re_disk/4, n free init 4)."))
        if disk is not None and bar is None:
            bar_re_init = (disk_re or 20.0) * 0.35
            if bulge_re is not None and bar_re_init <= bulge_re * 1.05:
                bar_re_init = bulge_re * 1.3   # keep the Re chain ordered
            bar_re_init = _clamp(bar_re_init, re_floor() + 0.1,
                                 (disk_re or 20.0) * 0.9)
            pa = bar_pa_hint
            if pa is None and bulge is not None and (_q_of(bulge) or 1.0) < 0.5:
                pa = _pa_trusted(bulge)   # a flat bulge's PA marks the bar axis
            if pa is None:
                pa = disk_pa
            raw.append(("mcts_add_bar", 0.7 if bar_pa_hint is not None else 0.5,
                        [{"op": "add", "add": {
                            "structure_name": "bar", "component_type": "sersic",
                            "mag": round(m0 + 1.5, 3),
                            "re_px": round(bar_re_init, 3),
                            "n": 0.5, "q": 0.35, "pa_deg": pa,
                            "x_px": cx, "y_px": cy, "toggles": {"n": 0}}}],
                        "Scripted bar hypothesis: high-ellipticity n=0.5 "
                        "sersic between bulge and disk radii."))
        if agn is None:
            # numeric admission rules only (no perception): collapsed bulge
            # -> mandatory psf replacement; border zone -> competing variant;
            # no bulge at all -> the missing-bulge compensation channel
            bulge_ok = bulge is None or bulge_re is None
            border_ok = bulge_re is not None and bulge_re <= _RE_EQUIV_BORDER
            if bulge_ok or border_ok:
                sigma = 0.7 if border_ok else 0.5
                if bulge_re is not None and bulge_re <= _RE_EQUIV_FLOOR:
                    sigma = 0.85   # collapsed bulge: mandatory psf replacement
                raw.append(("mcts_add_agn", sigma,
                            [{"op": "add", "add": {
                                "structure_name": "agn", "component_type": "psf",
                                "mag": round(m0 + 2.5, 3),
                                "x_px": cx, "y_px": cy}}],
                            "Scripted AGN point core (Bulge-Re-collapse / "
                            "border-zone competing variant; numeric rule only)."))
        if triggers.get("disk_re_bottleneck") and disk is not None \
                and disk_re is not None:
            raw.append(("mcts_tune_disk_re_growth", 0.85,
                        [{"op": "tune", "tune": {
                            "structure_name": disk.get("name") or "disk",
                            "param": "re_px", "value": round(disk_re * 1.3, 3)}}],
                        "Scripted disk-Re growth (bottleneck signal: an "
                        "extended component pinned at its cap while "
                        "degenerate with the disk)."))
        if triggers.get("flat_bulge_bar") and bulge is not None and bar is None:
            # the identity-reassignment channel (a tune to n=0.5 fixed is
            # rejected — the bulge n stays free by mandate)
            raw.append(("mcts_reclassify_bulge_to_bar", 0.8,
                        [{"op": "reclassify", "reclassify": {
                            "map": [{"from": "bulge", "to": "bar"}]}}],
                        "Scripted flat-bulge identity repair (trigger values "
                        "hold): reclassify the elongated bulge to the bar "
                        "slot; fitted light carried verbatim, the code "
                        "applies the bar n=0.5 mandate."))
        # Re-chain inversion (KILOGAS_296): a HARD re_chain entry means the
        # identities are swapped, not the parameters — rank-based identity
        # reassignment over the PRESENT slot names (name multiset unchanged,
        # chain re-sorted by Re under the new labels): largest Re -> disk,
        # next -> bar, smallest -> bulge. The swap_hint is retired; the mech
        # table entry itself is the trigger.
        mech = state.get("mech_checks") or []
        if any(m.get("severity") == "hard" and m.get("check") == "re_chain"
               for m in mech):
            chain_rank = {"disk": 3, "edgedisk": 3, "bar": 2, "bulge": 1}
            centrals = []
            for c in inv:
                nm = str(c.get("name") or "").lower()
                if nm in chain_rank and _re_eff(c) is not None:
                    centrals.append((nm, _re_eff(c)))
            if len(centrals) >= 2:
                by_re = [nm for nm, _r in sorted(centrals, key=lambda t: -t[1])]
                canonical = sorted({nm for nm, _r in centrals},
                                   key=lambda s: -chain_rank[s])
                mapping = {frm: to for frm, to in zip(by_re, canonical)
                           if frm != to}
                if mapping:
                    raw.append(("mcts_reclassify_rechain", 0.85,
                                [{"op": "reclassify", "reclassify": {
                                    "map": [{"from": k, "to": v}
                                            for k, v in mapping.items()]}}],
                                "Scripted Re-inversion identity repair "
                                "(mech re_chain hard): the light model is "
                                "right, the labels are swapped — reclassify "
                                "re-sorts the chain by fitted Re (largest -> "
                                "disk); type mandates applied by code."))
        # removals (Occam validation; R2 dedup discards redundant ones)
        for c in inv:
            target = str(c.get("name") or "").lower()
            if target not in {"bar", "agn", "bulge"} and not _companion(target):
                continue
            remaining = [n for n in names if n != target]
            if len(remaining) > 1 and not ("disk" in remaining
                                           or "edgedisk" in remaining
                                           or "singlesersic" in remaining):
                continue   # would land on a diskless multi-component inventory
            lum_left = [n for n in remaining if n != "agn"]
            if lum_left == ["disk"]:
                # multi->single terminal REVERT: a lone (n=1-FIXED) disk is
                # dominated by the singlesersic slot (n FREE) — bundle the
                # reclassify so the landed single component explores n
                raw.append((f"mcts_remove_{target}_to_singlesersic", 0.5,
                            [{"op": "remove", "remove": target},
                             {"op": "reclassify", "reclassify": {
                                 "map": [{"from": "disk",
                                          "to": "singlesersic"}]}}],
                            f"Scripted simpler-model hypothesis: remove "
                            f"{target} and revert the disk to the "
                            "singlesersic slot (n free — strictly dominates "
                            "the lone n=1-fixed disk encoding)."))
                continue
            raw.append((f"mcts_remove_{target}", 0.5,
                        [{"op": "remove", "remove": target}],
                        f"Scripted simpler-model competing hypothesis: remove "
                        f"{target} (Occam validation)."))

    candidates = []
    for tag, sigma, prims, motivation in raw:
        hypo, _err = _project(graph, inv, _to_plain_galfit(prims))
        if hypo is None:
            continue   # primitives do not land — never propose
        names_hypo = sorted({str(c.get("name") or "?").lower() for c in hypo})
        candidates.append(Candidate(
            primitives=prims,
            physical_motivation=motivation,
            expected_C_prime="{" + "; ".join(names_hypo) + "}",
            novelty_claim="scripted mcts direction",
            expected_behavior_tag=tag,
            pred_bic=-sigma,          # queue runs ascending (array order)
            prior=sigma,              # PUCT P(s,a) — survives the round-0
                                      # pred_bic normalisation
        ))
    return candidates


# ----------------------------------------------- mb enumerator (px + band)
def _mb_ref_band(graph) -> tuple[str | None, float]:
    """(reference band label, its pixscale arcsec/px) — the px frame the
    mb enumerator declares its lengths in."""
    bands = graph.g.graph.get("meta", {}).get("bands") or {}
    for band, meta in bands.items():
        scale = (meta or {}).get("pixscale")
        if scale:
            try:
                return band, float(scale)
            except (TypeError, ValueError):
                continue
    return None, 0.0


def _enumerate_mb(graph, state_label: str, is_opening: bool) -> list:
    """Deterministic mb macro-action enumeration (px of the reference band,
    sky-PA, arcsec->px via the band pixscale)."""
    from beam_mb.candidate_schema_mb import MbCandidate

    state = graph.state(state_label)
    inv = state.get("inventory", [])
    names = [str(c.get("name") or "").lower() for c in inv]
    parent_is_single = names == ["singlesersic"]
    ref_band, scale = _mb_ref_band(graph)

    def find(name: str):
        return next((c for c in inv if str(c.get("name") or "").lower() == name),
                    None)

    anchor = find("singlesersic") or find("disk")
    re_arc = _re_eff(anchor) or 3.0
    pa_a = _pa_trusted(anchor) or 0.0
    q_a = _q_of(anchor) or 0.6
    bar_pa_hint = _stage1_bar_pa(graph)

    def px(arcsec: float) -> float:
        return round(arcsec / scale, 3) if scale else round(arcsec, 3)

    def add_mb(name: str, re_arcsec: float, q: float, pa: float,
               sigma_n: float | None = None) -> dict:
        entry = {"op": "add", "structure_name": name,
                 "component_type": "sersic",
                 "re_px": px(max(re_arcsec, 0.05)), "q": q,
                 "pa_sky_deg": round(float(pa), 3),
                 "dx_px": 0.0, "dy_px": 0.0}
        if ref_band:
            entry["panel_band"] = ref_band
        if sigma_n is not None and name == "bulge":
            entry["n"] = sigma_n       # bulge n free with prior 4 (optional)
        return entry

    raw: list[tuple[str, float, list[dict], str]] = []

    if is_opening:
        # whole-luminous-model skeletons — the perception-free regime ladder
        # (singlesersic baseline / disk+bulge / disk+bulge+bar), mirroring
        # the galfit opening. n is code-mandated (disk 1, bar 0.5, bulge free).
        def skel_mb(name: str, re_arcsec: float, q: float, pa: float) -> dict:
            entry = {"structure_name": name,
                     "re_px": px(max(re_arcsec, 0.05)), "q": q,
                     "pa_sky_deg": round(float(pa), 3),
                     "dx_px": 0.0, "dy_px": 0.0}
            if ref_band:
                entry["panel_band"] = ref_band
            return entry

        s = skel_mb("singlesersic", re_arc, q_a, pa_a)
        d = skel_mb("disk", re_arc, q_a, pa_a)
        b = skel_mb("bulge", re_arc / 4.0, 0.85, pa_a)
        b["n"] = 4
        r = skel_mb("bar", _clamp(re_arc * 0.35, 0.05, re_arc * 0.9), 0.35,
                    bar_pa_hint if bar_pa_hint is not None else pa_a)
        raw.append(("mcts_skel_disk_bulge", 0.7,
                    [{"op": "skeleton", "components": [d, b]}],
                    "Scripted opening: disk + compact bulge (Re_ref/4)."))
        raw.append(("mcts_skel_disk_bulge_bar", 0.6,
                    [{"op": "skeleton", "components": [d, b, r]}],
                    "Scripted opening: disk + bulge + bar."))
        raw.append(("mcts_skel_singlesersic", 0.6,
                    [{"op": "skeleton", "components": [s]}],
                    "Scripted opening baseline: the single-Sersic model "
                    "(elliptical / concentrated-single hypothesis)."))
    elif parent_is_single:
        # the singlesersic -> multi transition is implicit on the first
        # central add (no convert primitive in the mb contract)
        raw.append(("mcts_add_bulge", 0.9, [add_mb("bulge", re_arc / 4.0, 0.85, pa_a, 4)],
                    "Scripted decomposition: implicit singlesersic->disk "
                    "conversion + compact bulge."))
        raw.append(("mcts_add_bar",
                    0.7 if bar_pa_hint is not None else 0.5,
                    [add_mb("bar", _clamp(re_arc * 0.35, 0.05, re_arc * 0.9),
                            0.35, bar_pa_hint if bar_pa_hint is not None else pa_a)],
                    "Scripted decomposition: implicit conversion + bar."))
        raw.append(("mcts_add_agn", 0.5, [add_mb("agn", 0.1, 0.5, 0.0)],
                    "Scripted competing variant: single Sersic + N-block "
                    "point core ({singlesersic, agn} is legal without any "
                    "conversion)."))
    else:
        disk = find("disk")
        bulge = find("bulge")
        agn = find("agn")
        disk_re = _re_eff(disk)
        bulge_re = _re_eff(bulge)

        from beam.digest import build_local_state_description

        _desc, triggers = build_local_state_description(graph, state_label, {})

        if disk is not None and bulge is None and disk_re:
            raw.append(("mcts_add_bulge", 0.9,
                        [add_mb("bulge", disk_re / 4.0, 0.85,
                                _pa_trusted(disk) or 0.0, 4)],
                        "Scripted central skeleton completion: compact bulge "
                        "(Re = Re_disk/4)."))
        if disk is not None and "bar" not in names and disk_re:
            bar_re = _clamp((disk_re or 3.0) * 0.35, 0.05, disk_re * 0.9)
            if bulge_re is not None and bar_re <= bulge_re * 1.05:
                bar_re = _clamp(bulge_re * 1.3, 0.05, disk_re * 0.9)
            pa = bar_pa_hint
            if pa is None and bulge is not None and (_q_of(bulge) or 1.0) < 0.5:
                pa = _pa_trusted(bulge)
            if pa is None:
                pa = _pa_trusted(disk) or 0.0
            raw.append(("mcts_add_bar", 0.7 if bar_pa_hint is not None else 0.5,
                        [add_mb("bar", bar_re, 0.35, pa or 0.0)],
                        "Scripted bar hypothesis between bulge and disk radii."))
        if agn is None:
            bulge_ok = bulge is None or bulge_re is None
            border_ok = bulge_re is not None and \
                bulge_re / (scale or 1.0) <= _RE_EQUIV_BORDER
            if bulge_ok or border_ok:
                sigma = 0.7 if border_ok else 0.5
                raw.append(("mcts_add_agn", sigma, [add_mb("agn", 0.1, 0.5, 0.0)],
                            "Scripted AGN point core (numeric admission rule "
                            "only; the N block ignores re/q/PA)."))
        if triggers.get("disk_re_bottleneck") and disk is not None and disk_re:
            tune = {"op": "tune", "target": disk.get("name") or "disk",
                    "params": {"re_px": px(disk_re * 1.3)}}
            if ref_band:
                tune["params"]["panel_band"] = ref_band
            raw.append(("mcts_tune_disk_re_growth", 0.85, [tune],
                        "Scripted disk-Re growth (bottleneck signal)."))
        if triggers.get("flat_bulge_bar") and bulge is not None \
                and "bar" not in names:
            # mb collapse-repair priority: REPAIR the collapsed component
            # (tune q/re jointly), never a bare remove
            q0 = _q_of(bulge) or 0.85
            re0 = bulge_re or _re_eff(disk) or 3.0
            params: dict = {"q": 0.65}
            if disk_re is not None and re0 * 1.5 <= disk_re:
                params["re_px"] = px(re0 * 1.5)   # re-round + grow a touch
            if ref_band:
                params["panel_band"] = ref_band
            raw.append(("mcts_tune_bulge_repair", 0.8,
                        [{"op": "tune", "target": "bulge", "params": params}],
                        "Scripted flat-bulge repair (trigger values hold): "
                        "re-round toward q~0.65 (collapse = a seeding "
                        "problem, not evidence of absence)."))
        # Re-chain inversion (KILOGAS_296): rank-based identity reassignment
        # over the PRESENT central slot names — same rule as the galfit
        # enumerator (largest Re -> disk, next -> bar, smallest -> bulge);
        # the mb reclassify primitive natively frees n on the singlesersic
        # slot and applies the type mandates on the others.
        mech = state.get("mech_checks") or []
        if any(m.get("severity") == "hard" and m.get("check") == "re_chain"
               for m in mech):
            chain_rank = {"disk": 3, "bar": 2, "bulge": 1}
            centrals = []
            for c in inv:
                nm = str(c.get("name") or "").lower()
                if nm in chain_rank and _re_eff(c) is not None:
                    centrals.append((nm, _re_eff(c)))
            if len(centrals) >= 2:
                by_re = [nm for nm, _r in sorted(centrals, key=lambda t: -t[1])]
                canonical = sorted({nm for nm, _r in centrals},
                                   key=lambda s: -chain_rank[s])
                mapping = {frm: to for frm, to in zip(by_re, canonical)
                           if frm != to}
                if mapping:
                    raw.append(("mcts_reclassify_rechain", 0.85,
                                [{"op": "reclassify", "reclassify": {
                                    "map": [{"from": k, "to": v}
                                            for k, v in mapping.items()]}}],
                                "Scripted Re-inversion identity repair "
                                "(mech re_chain hard): reclassify re-sorts "
                                "the chain by fitted Re (largest -> disk); "
                                "type mandates applied by code."))
        for c in inv:
            target = str(c.get("name") or "").lower()
            if target not in {"bar", "agn", "bulge"} and not _companion(target):
                continue
            remaining = [n for n in names if n != target and n != "agn"]
            if len(remaining) > 1 and "disk" not in remaining \
                    and "singlesersic" not in remaining:
                continue   # would land on a diskless multi-component inventory
            if remaining == ["disk"]:
                # multi->single terminal revert: singlesersic (n free by the
                # reclassify n-release) dominates the lone n=1-mandated disk
                raw.append((f"mcts_remove_{target}_to_singlesersic", 0.5,
                            [{"op": "remove", "target": target},
                             {"op": "reclassify", "reclassify": {
                                 "map": [{"from": "disk",
                                          "to": "singlesersic"}]}}],
                            f"Scripted simpler-model hypothesis: remove "
                            f"{target} and revert the disk to singlesersic "
                            "(n released by the reclassify)."))
                continue
            raw.append((f"mcts_remove_{target}", 0.5,
                        [{"op": "remove", "target": target}],
                        f"Scripted simpler-model competing hypothesis: remove "
                        f"{target} (Occam validation)."))

    candidates = []
    for tag, sigma, prims, motivation in raw:
        hypo, _err = _project(graph, inv, prims)
        if hypo is None:
            continue
        names_hypo = sorted({str(c.get("name") or "?").lower() for c in hypo})
        candidates.append(MbCandidate(
            primitives=prims,
            physical_motivation=motivation,
            expected_C_prime="{" + "; ".join(names_hypo) + "}",
            novelty_claim="scripted mcts direction",
            expected_behavior_tag=tag,
            pred_bic=-sigma,
            prior=sigma,      # survives the round-0 pred_bic normalisation
        ))
    return candidates


# ------------------------------------------------- enumeration entry point
def enumerate_candidates(graph, state_label: str, is_opening: bool) -> list:
    """Deterministic macro-action enumeration for one state (expansion).

    Returns Candidate/MbCandidate model objects, already per-candidate
    legality-filtered (error-level issues drop the candidate so the batch
    validation never fails on one bad scripted move) and depth/count-capped
    (the survey-level count discipline of each mode).
    """
    state = graph.state(state_label)
    depth = int(state.get("depth", 1))
    if graph.mode == "galfits":
        candidates = _enumerate_mb(graph, state_label, is_opening)
        max_count = 3 if (is_opening or depth <= 1) else 4
    else:
        from beam.candidate_schema import DEPTH_COUNTS

        candidates = _enumerate_galfit(graph, state_label, is_opening)
        max_count = 3 if is_opening else DEPTH_COUNTS.get(depth, (2, 4))[1]

    # rank by prior (descending sigma == ascending pred_bic) before capping;
    # for round-0 skeleton batches the array order becomes the mechanical
    # pred_bic encoding, i.e. the confidence ranking
    candidates.sort(key=lambda c: (c.pred_bic, c.expected_behavior_tag))
    candidates = candidates[:max_count]

    # per-candidate legality filter
    from beam.candidate_schema import validate_candidate

    inv = state.get("inventory", [])
    is_root_opening = is_opening
    combo_counts = graph.combo_counts()
    # dynamic shares of the TOTAL budget (2026-12-01): user-directed repair
    # grants grow the shares (graph.effective_class_caps)
    class_caps = graph.effective_class_caps()
    refuted = graph.g.graph.get("refuted_hypotheses", [])
    temp = graph.g.graph.get("temporary_constraints", [])
    ledger = graph.input_ledger_signatures()
    stage1_bar_pa = _stage1_bar_pa(graph)

    legal: list = []
    for cand in candidates:
        if graph.mode == "galfits":
            from beam_mb.candidate_schema_mb import validate_mb_candidate

            issues = validate_mb_candidate(
                cand, inv,
                graph.g.graph.get("meta", {}).get("bands") or {},
                is_root_opening,
                cand.action_id or cand.expected_behavior_tag)
            bad = [i for i in issues if i.severity == "error"]
        else:
            issues = validate_candidate(
                cand, inv, combo_counts, 0, depth, refuted, temp, ledger,
                stage1_bar_pa=stage1_bar_pa,
                is_root_opening=is_root_opening,
                central_spike_evidence=False,
                class_caps=class_caps)
            bad = [i for i in issues if i.severity == "error"]
        if bad:
            graph.log_decision({
                "kind": "mcts-enumerate-illegal", "state": state_label,
                "tag": cand.expected_behavior_tag,
                "issues": [f"{i.code}: {i.message}" for i in bad],
            })
            continue
        legal.append(cand)

    _combo_guard(graph, legal, state_label)
    return legal


def _combo_guard(graph, candidates: list, state_label: str) -> None:
    """Keep at most one candidate per expected inventory combination: the
    deterministic enumerator would otherwise re-propose near-identical
    composites from the same parent every round (combo caps handle
    cross-round repeats; this guards within a single expansion batch)."""
    state = graph.state(state_label)
    inv = state.get("inventory", [])
    seen: set[str] = set()
    kept: list = []
    for cand in candidates:
        prims = cand.to_plain_primitives()
        if graph.mode != "galfits":
            prims = _to_plain_galfit(prims)   # mb plain form is already flat
        hypo, _err = _project(graph, inv, prims)
        from beam.signature import combo_identity

        combo = combo_identity(hypo) if hypo is not None else "?"
        if combo in seen:
            graph.log_decision({
                "kind": "mcts-enumerate-dedup", "state": state_label,
                "tag": cand.expected_behavior_tag, "combo": combo})
            continue
        seen.add(combo)
        kept.append(cand)
    candidates[:] = kept


# ------------------------------------------------------------------ selection
def _prior_of(rec: dict) -> float:
    """P(s,a): the scripted prior. Carried explicitly on the pending record
    (``prior``) because the round-0 skeleton batch normalises pred_bic by
    array order, which would otherwise destroy it; the -pred_bic fallback
    covers records predating the field (and F1's 0.0 -> 0)."""
    prior = rec.get("prior")
    if prior is not None:
        try:
            return _clamp(float(prior), 0.0, 1.0)
        except (TypeError, ValueError):
            pass
    try:
        return _clamp(-float(rec.get("pred_bic") or 0.0), 0.0, 1.0)
    except (TypeError, ValueError):
        return 0.0


def _stats_key(rec: dict) -> str:
    from beam.enqueue import _primitive_kinds

    combo = rec.get("combo_key") or "?"
    return f"{rec.get('parent')}|{combo}|{_primitive_kinds(rec.get('primitives', []))}"


def ucb_score(graph, rec: dict, ucb_c: float = UCB_C) -> float:
    """PUCT score of one pending candidate (frontier-UCT selection rule)."""
    st = graph.mcts_stats().get(_stats_key(rec)) or {}
    n_sa = int(st.get("visits", 0))
    q = float(st.get("total_reward", 0.0)) / n_sa if n_sa else 0.0
    prior = _prior_of(rec)
    n_s = graph.mcts_state_visits(rec.get("parent")) \
        if rec.get("parent") in graph.g.nodes else 1
    return q + ucb_c * prior * math.sqrt(math.log(n_s + 1) / (1 + n_sa))


def ucb_reorder(graph, ucb_c: float = UCB_C) -> list[dict]:
    """Order the pending queue by PUCT score (the mcts selection rule), with
    the OPENING BAND pinned ahead of it.

    Round-0 skeleton alternates (``opening_alternate`` flag) execute FIRST,
    in their mechanical rank order (pred_bic ascending, i.e. the -2/-1/0
    encoding), before any later-generated candidate competes through PUCT —
    the multi-direction opening (regime ladder) is fully explored before
    the search deepens. Without the pin, normal-round candidates
    (pred_bic = -prior, same numeric range) would interleave with the band
    and PUCT could bury the untried skeletons behind high-reward
    directions (KILOGAS_4 rerun finding).

    Returns the scored queue snapshot (for audit/return payloads; pinned
    entries carry ``"pinned": true``). Untried directions compete through
    their prior term only; tried ones add their mean reward, and the
    log-growth exploration term re-arms under-visited directions as the
    parent accumulates fits — the canonical UCT balance.
    """
    pending = graph.g.graph.get("pending", {})
    queue = [a for a in graph.g.graph.get("queue", [])
             if a in pending and pending[a].get("status") == "pending"]
    opening = [a for a in queue
               if (pending[a].get("code_flags") or {}).get("opening_alternate")]
    in_band = set(opening)
    rest = [a for a in queue if a not in in_band]

    scored = []
    for aid in rest:
        rec = pending[aid]
        score = ucb_score(graph, rec, ucb_c=ucb_c)
        scored.append({"action_id": aid, "ucb": round(score, 4),
                       "prior": round(_prior_of(rec), 3),
                       "n_sa": int((graph.mcts_stats().get(_stats_key(rec))
                                    or {}).get("visits", 0))})
    scored.sort(key=lambda d: (-d["ucb"], -(d["prior"] or 0.0), d["action_id"]))

    def _pred(aid):
        pred = pending[aid].get("pred_bic")
        return float(pred) if pred is not None else 0.0

    opening.sort(key=_pred)
    pinned = [{"action_id": aid, "pinned": True,
               "ucb": round(ucb_score(graph, pending[aid], ucb_c=ucb_c), 4),
               "prior": round(_prior_of(pending[aid]), 3),
               "n_sa": int((graph.mcts_stats().get(_stats_key(pending[aid]))
                            or {}).get("visits", 0))}
              for aid in opening]
    graph.g.graph["queue"] = opening + [d["action_id"] for d in scored]
    return pinned + scored


# --------------------------------------------------------- backprop helpers
def _seed_crash_penalties(graph) -> list[str]:
    """Seed a near-floor reward onto the directions of FAILED fits (GALFIT /
    GalfitS crash — beam_mark_failure leaves no state, hence no backprop).

    A crash is the strongest negative evidence about a direction's
    reliability, and it is caused by the landed INVENTORY's parameter
    degeneracy — so the penalty propagates COMBO-wide: every pending
    (parent, direction) whose expected combo matches a crashed combo is
    seeded, not just the exact crashed edge. Without this the PUCT would
    keep treating the crashy direction as perpetually untried and
    re-select it. Idempotent via the stats key.
    """
    CRASH_REWARD = 0.02
    from beam.enqueue import _primitive_kinds

    stats = graph.mcts_stats()
    seeded: list[str] = []
    failed_combos: set[str] = set()
    for rec in graph.g.graph.get("pending", {}).values():
        if rec.get("status") == "failed" and rec.get("combo_key"):
            failed_combos.add(rec["combo_key"])
    if not failed_combos:
        return seeded
    for rec in graph.g.graph.get("pending", {}).values():
        if rec.get("status") != "pending" or rec.get("combo_key") not in failed_combos:
            continue
        key = f"{rec.get('parent')}|{rec.get('combo_key')}" \
              f"|{_primitive_kinds(rec.get('primitives', []))}"
        if key in stats:
            continue
        stats[key] = {"visits": 1, "total_reward": CRASH_REWARD}
        seeded.append(key)
        graph.log_decision({"kind": "mcts-crash-penalty",
                            "parent": rec.get("parent"), "direction": key,
                            "reward": CRASH_REWARD,
                            "note": "failed-fit seeding (no state, no backprop "
                                    "exists — crash counted as near-floor "
                                    "reward, combo-wide propagation)"})
    return seeded


def _backprop_edge(graph, label: str, verdict: dict) -> dict:
    """Update the (parent, direction) statistic of the executed edge."""
    state = graph.state(label)
    dk = graph.state_direction_key(label)
    if dk is None:
        return {"updated": False,
                "reason": "no executed action (deterministic first fit)"}
    parent, key = dk
    parent_metrics = graph.state(parent).get("metrics", {}) \
        if parent in graph.g.nodes else {}
    reward = edge_reward(graph, state.get("metrics", {}), parent_metrics, verdict)
    if reward is None:
        graph.log_decision({
            "kind": "mcts-backprop-skip", "state": label, "direction": key,
            "note": "invalid evidence (sub-converged or unmeasurable) — "
                    "no statistic update"})
        return {"updated": False, "reason": "invalid evidence (reward skipped)"}
    rec = graph.mcts_update_stats(parent, key, reward)
    graph.log_decision({"kind": "mcts-backprop", "state": label,
                        "parent": parent, "direction": key,
                        "reward": round(reward, 4),
                        "visits": rec["visits"],
                        "mean_q": round(rec["total_reward"] / rec["visits"], 4)})
    return {"updated": True, "parent": parent, "direction": key,
            "reward": round(reward, 4), "visits": rec["visits"]}


# ----------------------------------------------------------------- the round
def mcts_round(galaxy_dir: str, state_label: str = "",
               ucb_c: float | None = None) -> dict[str, Any]:
    """One MCTS round (the mcts generator's survey_round — no VLM, no image).

    Round-0 opening (the unfitted root A.0): expands the scripted opening
    skeletons (token-free replacement of the VLM opening survey). Later
    rounds: backprops the executed edge's shaped reward onto the
    per-direction statistics, seeds crash penalties, expands the state
    through the scripted macro-action enumerator (validated + enqueued
    through the SHARED gates), and re-orders the frontier by PUCT.
    """
    from beam.graph import BeamGraph

    try:
        graph = BeamGraph.load(galaxy_dir)
    except Exception as e:
        return {"status": "failure", "error": f"cannot load beam graph: {e}"}

    if graph.candidate_generator != "mcts":
        return {"status": "failure",
                "error": "E_GENERATOR: mcts_round requires "
                         "beam_init(candidate_generator=\"mcts\"); this run's "
                         f"generator is '{graph.candidate_generator}' — use "
                         "survey_round"}

    label = state_label or graph.latest_state()
    if not label or label not in graph.g.nodes:
        return {"status": "failure",
                "error": f"state '{label}' not found in the graph"}
    state = graph.state(label)
    is_opening = int(state.get("global_iter_id", 0)) == 0
    c = float(ucb_c) if ucb_c else UCB_C

    backprop: dict = {"updated": False, "reason": "round-0 opening (nothing executed)"}
    crash_seeded: list[str] = []
    verdict: dict = {}
    triggers: dict = {}
    if not is_opening:
        # the mech verdict settled mechanically at beam_record_fit time —
        # no settling step exists in this generator
        verdict = state.get("verdict") or {}
        backprop = _backprop_edge(graph, label, verdict)
        crash_seeded = _seed_crash_penalties(graph)
        graph.commit()

    # ---- expansion: scripted candidates through the shared validation+ingest
    try:
        candidates = enumerate_candidates(graph, label, is_opening)
    except Exception as e:
        return {"status": "failure",
                "error": f"mcts enumeration failed: {e}",
                "backprop": backprop}

    session_id = f"mcts-{uuid.uuid4().hex[:8]}"
    enqueued: list[dict] = []
    discarded: list[dict] = []
    if candidates:
        from beam.survey import _schema_pair

        if graph.mode == "galfits":
            from beam_mb.candidate_schema_mb import MbSurveyResponse

            resp = MbSurveyResponse(candidates=candidates)
        else:
            from beam.candidate_schema import SurveyResponse

            resp = SurveyResponse(candidates=candidates)
        report = _schema_pair(graph.mode)[1](resp, graph, label)
        if not report.ok:
            # cannot happen through the per-candidate filter — guard anyway
            graph.log_decision({"kind": "mcts-validation-failed",
                                "state": label, "session": session_id,
                                "issues": [f"{i.code}: {i.message}"
                                           for i in report.errors]})
            graph.commit()
            return {"status": "failure",
                    "error": "mcts batch validation failed (internal)",
                    "issues": [{"code": i.code, "message": i.message}
                               for i in report.errors],
                    "backprop": backprop}
        if not is_opening:
            from beam.digest import build_local_state_description

            _desc, triggers = build_local_state_description(graph, label, {})
        from beam.enqueue import ingest

        result_ingest = ingest(graph, resp.candidates, session_id=session_id,
                               parent_label=label,
                               numeric_triggers=triggers)
        enqueued = result_ingest.enqueued
        discarded = result_ingest.discarded
    else:
        graph.log_decision({"kind": "mcts-expansion-empty", "state": label,
                            "note": "no legal scripted macro-action for this "
                                    "state"})

    graph.age_pending()   # pending entries age while a round passes (parity)

    # ---- PUCT selection over the frontier (ingest already ordered via the
    # _order_queue hook; the explicit pass also snapshots the scores)
    scored_queue = ucb_reorder(graph, ucb_c=c)
    graph.log_decision({"kind": "mcts-round", "state": label,
                        "session": session_id,
                        "enqueued": [e["action_id"] for e in enqueued],
                        "discarded": discarded,
                        "opening": is_opening})
    graph.commit()

    # ---- audit archive (the lock-check artefact story: *_mcts_*.md is the
    # mcts generator's survey artefact)
    md_path = _write_audit_md(graph, label, session_id, is_opening,
                              candidates, scored_queue, verdict)

    return {
        "status": "success",
        "state": label,
        "generator": "mcts",
        "opening": is_opening,
        "verdict": verdict or None,
        "backprop": backprop,
        "crash_seeded": crash_seeded,
        "enqueued": enqueued,
        "discarded": discarded,
        "numeric_triggers": triggers,
        "queue": scored_queue,
        "next_candidate": graph.next_action(),
        "best_state": graph.g.graph.get("best_state"),
        "termination": graph.termination_check(),
        "session_id": session_id,
        "candidates_file": md_path,
    }


def _write_audit_md(graph, label: str, session_id: str, is_opening: bool,
                    candidates, scored_queue, verdict: dict) -> str:
    """Archive the round (candidates + PUCT frontier + mech table) next to
    the state's comparison image when one exists, else in the galaxy dir."""
    state = graph.state(label)
    base_dir = graph.g.graph.get("meta", {}).get("galaxy_dir") or "."
    base_name = f"mcts_opening_{label}" if is_opening else f"mcts_{label}"
    comparison = (state.get("artifacts") or {}).get("comparison_png") \
        or (state.get("artifacts") or {}).get("feedme") \
        or (state.get("artifacts") or {}).get("lyric")
    if comparison and os.path.exists(comparison):
        out_dir = os.path.dirname(os.path.abspath(comparison))
        stem = os.path.splitext(os.path.basename(comparison))[0]
        path = os.path.join(out_dir, f"{stem}_mcts_{label}_{session_id}.md")
    else:
        path = os.path.join(base_dir, f"{base_name}_{session_id}.md")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# mcts_round {label} (session {session_id}"
                    f"{', opening' if is_opening else ''})\n\n"
                    f"## Mechanical check table (settled at record time)\n"
                    + "".join(f"- [{m.get('severity')}] {m.get('check')}: "
                              f"{m.get('detail')}\n"
                              for m in (state.get("mech_checks") or []))
                    + (f"\n## Mech verdict\n\n{json.dumps(verdict, default=str)}\n"
                       if verdict else "")
                    + "\n## Enumerated candidates\n"
                    + "".join(f"- {c.expected_behavior_tag} "
                              f"(prior={-c.pred_bic:.2f}): "
                              f"{c.physical_motivation}\n" for c in candidates)
                    + "\n## PUCT frontier (descending)\n"
                    + "".join(f"- {d['action_id']}: ucb={d['ucb']} "
                              f"prior={d.get('prior')} n_sa={d.get('n_sa')}\n"
                              for d in scored_queue))
    except OSError:
        return ""
    return path
