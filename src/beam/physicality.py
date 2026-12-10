"""Code-side deterministic physicality checks on a FITTED state.

Why this module exists (KILOGAS_319 shakedown, defect A): the same numeric
condition was classified differently across surveyor rounds (bar q=0.6 pinned
at its band was a ``[note]`` in A.9's PASS verdict but a ``[hard]`` FAIL in
A.12) because the numeric checks lived in the VLM prompt. The verdict gates
best-state eligibility, so its numeric part must be mechanical.

Contract:
* ``compute_mech_checks(graph, state)`` returns ``[{"severity": "hard"|"note",
  "check": ..., "detail": ...}, ...]`` — deterministic, file-backed facts only
  (fitted inventory, effective .cons bands via the provenance-aware bound-hit
  scanner, graph meta).
* the state's verdict is settled from this table ALONE
  (``BeamGraph._settle_mech_verdict``, at record_fit time): any ``hard``
  entry forces FAIL (``mech_veto``); entries are prefixed ``[mech-hard]`` /
  ``[mech-note]`` into ``failed_checks``. No VLM verdict exists.

Check set (each grounded in a KILOGAS_319 round where the VLM applied it):
  re_chain        hard  central Re total order re_disk > re_lens > re_bar >
                        re_bulge (outerdisk above re_disk); survivors only;
                        3% relative tolerance (an inner Re may exceed the
                        adjacent outer Re by at most RE_CHAIN_TOL)
  axis_ratio      hard  bar q > 0.7; bar q < 0.15 (needle degeneration;
                        fixed astronomer-mandated floor, no PSF coupling);
                        any shaped component q < 0.05
                        (thin-line degeneracy) or q > 1.0
  containment     hard  2*Re of a shaped component leaving the fit region
                        from its centre (A.5/A.7/A.11/A.13 disk 2*Re)
  concentric      hard  a chained central component's centre deviating
                        > 2 px from the disk/anchor centre (A.10 outerdisk)
  degeneracy      hard  two shaped main-galaxy components with
                        min/max(Re) > 0.95 and both > PSF FWHM
                        (A.10 disk 109.8px vs outerdisk 115.2px)
  bound_pin       hard  a non-exempt bound hit whose band is self-imposed
                        (candidate tightening: the candidate premise failed);
                        original/default-band pins and standing exemptions
                        (q<=1 domain edge, Re pinned at the mandatory
                        PSF-scale Re floor — any provenance, bar n prior)
                        are notes
  zombie          note  flux < 0.5% of the brightest (dedup criterion only)
  priors          note  bulge q < 0.5 / lens q < 0.5 prior violations

Expert-round-2 additions (thresholds validated by the offline replay over
dual_agents_w5, 925 rounds — scripts/replay_physicality_checks.py):
  onion           hard  2Re ellipse nesting outerdisk > disk > lens > bar >
                        bulge, in two layers: (a) AREA ordering (Re^2*q of
                        adjacent chain pairs) — always on for any disk q;
                        (b) directional non-crossing (sampled over position
                        angles) — skipped in the flat-disk regime (disk q <
                        0.3 or the edgedisk slot) only when the flat disk is
                        corroborated by image-level evidence (Stage-1
                        edge-on/dust-lane text or consistency with the
                        outer-isophote anchor q_iso; KILOGAS_120 defect: a
                        degenerate fit flattened the disk below the old
                        unconditional skip and self-immunized against the
                        nesting check); per-pair exempt (both layers) when
                        the inner is a bulge rounder than the outer by > 0.25
                        (a round bulge sits laterally wider than a flat bar —
                        the normal configuration, not a violation)
  disk_shape_inconsistency note fitted disk q far flatter than the image's
                        outer-isophote anchor q_iso (|q_disk - q_iso| >
                        ONION_Q_ISO_TOL) with no Stage-1 edge-on corroboration
                        — possible disk-role collapse (flux usurpation);
                        advisory only (q_iso itself is a coarse anchor —
                        jwst/1071: downgraded hard -> note, no PASS veto);
                        still re-arms the directional onion layer
  shape_order     hard  q_bar >= q_lens when both exist (a bar must be more
                        elongated than the lens it sits inside)
  profile_prior   hard  lens n >= 0.6 (not a lens profile; 0.5-0.6 note);
                        outerdisk (sersic variant) n >= 1.0
                        (the former lens flat-degeneration sub-check — n <= 0.1
                        AND Re >= 0.9 x its .cons re cap — was removed with
                        candidate-declared bands: with the default bound set
                        only, self-imposed caps no longer exist to hit)
  mu0_order       hard  central surface brightness (analytic): mu0_bulge >=
                        mu0_disk, mu0_agn >= mu0_bulge
                        (psf peak via the A_psf proxy; the mu0_bar variant was
                        retired 2026-10-29 — bar dimness is judged by the < 5%
                        flux existence floor alone)
  flux_share      hard  f_lens >= f_bar (a lens must not outshine its bar);
                        bulge < 3% / bar < 5% existence floors (2026-10-28
                        expert call, hard: the component should not exist or
                        its flux was over-absorbed)
                  note  bar flux fraction outside 10-40%; lens outside 5-35%
  shape_prior     hard  bulge q < 0.3 (0.3-0.4 stays a note); lens q <= 0.5;
                        bar q in (0.5, 0.7] becomes a note (round-bar watch)
  bar_identity     note bar Re < 4 px AND q > 0.3 with no bulge present — a
                        compact, only mildly elongated central component is
                        more plausibly a misidentified bulge (inner oval);
                        suggested repair reclassify(bar->bulge) alone
                        (complete by itself); add(bar) with a LARGER Re,
                        seeded from the residual feature, ONLY when residual
                        evidence warrants (2026-10-30 expert call)

Companion admission (2026-12-09, non-expert outer-only default; boundary
  2026-12-10 revision 2*Re -> 1*Re, user-directed — the classic embedded
  contamination zone 0.3-0.8*Re stays illegal, the 1-2*Re annulus of
  adjacent/overlapping-disk companions is admitted, KILOGAS_48 lesson):
  companion_embedding hard a fitted companion's centre inside the 1*Re
                        ellipse of the disk/edgedisk (or the singlesersic
                        in the single-Sersic regime) while the run-level
                        outer-only restriction is ACTIVE — embedded
                        companions are expert-only (E_COMPANION_TIMING
                        semantics hold there); registered runs only, so
                        expert/legacy graphs replay unchanged

Administrative disable switch (temporary experimentation): the env var
``GALMCP_DISABLE_MECH_CHECKS`` holds a comma-separated list of check families
to drop from the table — a bare family name disables all its severities,
``<family>:hard`` / ``<family>:note`` only that severity. Filtering happens at
the single choke point ``compute_mech_checks``, so the merge, the record_fit
fail-safe and the prompt digest never see disabled entries.
"""

from __future__ import annotations

import math
import os
import re
import sys

from beam.signature import normalize_inventory

_COMPANION_RE = re.compile(r"^(companion|comp|secondary|satellite)", re.IGNORECASE)

# Re-chain rank (mirrors candidate_schema._check_re_chain; higher = outer)
RE_RANK = {"bulge": 0, "bar": 1, "lens": 2, "disk": 3, "edgedisk": 3, "outerdisk": 4}
# ("singlesersic"/"agn" join only the concentric check; re_chain uses
#  RE_RANK and the onion tuple lists the five shaped slots — unaffected)
CENTRAL_CHAIN = {"disk", "edgedisk", "bulge", "bar", "lens", "outerdisk",
                 "agn", "singlesersic"}

BAR_Q_HARD_MAX = 0.7   # 2026-10-28 expert call: q>0.7 is not bar-like (the three
                        # 0.7-0.8 historical bests KILOGAS_113/291/361 ruled NON-BAR;
                        # history: 0.7 -> 0.8 on 2026-10-14, reverted)
BAR_Q_NOTE_MAX = 0.5
# Bar needle floor: a FIXED astronomer-mandated lower limit — q >= 0.15 hard,
# 0.15-0.2 watch note (jwst/1071 retrospective: bulge-family slivers collapsed
# to q~0.05 across four rounds; below 0.15 the "bar" is a ridge/needle
# artefact). NOT PSF-coupled: the earlier minor-axis resolution check
# (2*Re*q >= PSF FWHM) was removed 2026-10-09 — for small-Re bars its implied
# q floor rose far above 0.15 and over-rejected legitimate bars. The .cons
# default q band keeps its 0.05 lower bound — the floor is enforced here,
# post-hoc, on the fitted values (the fitter stays free to touch the bound;
# the mech table then routes the identity question).
BAR_Q_HARD_MIN = 0.15
BAR_Q_NOTE_MIN = 0.2
BULGE_Q_HARD_MIN = 0.3
BULGE_Q_NOTE_MIN = 0.4
LENS_Q_HARD_MIN = 0.5
LENS_N_HARD_MIN = 0.6
LENS_N_NOTE_MIN = 0.5
OUTERDISK_N_HARD_MAX = 1.0
THIN_LINE_Q = 0.05
CONCENTRIC_TOL_PX = 2.0
DEGENERACY_RATIO = 0.95
RE_CHAIN_EPS_PX = 0.01
# re_chain relative tolerance (mirrors candidate_schema._check_re_chain):
# the inner Re may exceed the adjacent outer Re by at most 3% without firing
# (warm-start jitter / fit noise on near-equal adjacent components)
RE_CHAIN_TOL = 0.03
# containment tolerance: ignore sub-pixel overshoot at the panel edge
CONTAIN_TOL_PX = 2.0
# onion nesting (expert round 2, replay-validated rule B)
ONION_TOL = 0.02
ONION_SKIP_Q = 0.3          # edge-on regime: directional nesting undefined
ONION_BULGE_MISMATCH = 0.25  # round bulge in a flat bar/lens: normal config
# anchored flat-disk skip (KILOGAS_120 defect): a fitted disk q below
# ONION_SKIP_Q only earns the directional-skip when the IMAGE is that flat —
# |q_disk - q_iso| <= tolerance against the outer-isophote anchor measured
# once at beam_init (graph meta q_iso_outer), or an explicit Stage-1
# edge-on/dust-lane classification. The fitter's own q never corroborates
# itself: degenerate flattening must not self-immunize against the check.
ONION_Q_ISO_TOL = 0.15
_EDGE_ON_RE = re.compile(r"edge[- ]?on|dust[- ]lane", re.IGNORECASE)
# central surface brightness ordering
# flux-share windows (fractions of the total model light)
BAR_FLUX_WIN = (0.10, 0.40)
LENS_FLUX_WIN = (0.05, 0.35)
# existence floors (expert call 2026-10-28, HARD): below these the component
# should not exist or other components over-absorbed its flux — the round
# FAILS the mech verdict; repairs: remove / mag reapportionment / (starved
# bulge + central spike) the AGN replacement channel
BULGE_EXIST_FLOOR = 0.03
BAR_EXIST_FLOOR = 0.05
# Bar compactness identity (2026-10-30 expert call): a bar with Re below
# BAR_COMPACT_RE_PX, q above BAR_COMPACT_Q and no bulge in the model is more
# plausibly a misidentified bulge/inner oval than a bar — real bars are
# extended structures. NOTE-level advisory: suggest reclassify(bar->bulge)
# (light parameters carried; the n=0.5 mandate releases on transcription)
# — a complete repair by itself; an add(bar) with a LARGER Re follows ONLY
# when the residual evidence warrants it (parameters seeded from that
# residual feature).
BAR_COMPACT_RE_PX = 4.0
BAR_COMPACT_Q = 0.3

# ---- administrative disable switch (GALMCP_DISABLE_MECH_CHECKS) -----------
DISABLE_ENV = "GALMCP_DISABLE_MECH_CHECKS"
_MECH_CHECK_NAMES = frozenset({
    "re_chain", "axis_ratio", "containment", "concentric", "degeneracy",
    "bound_pin", "onion", "shape_order", "profile_prior", "mu0_order",
    "flux_share", "shape_prior", "prior", "zombie", "internal",
    "disk_shape_inconsistency", "bar_identity",
})
_warned_unknown: set[str] = set()
_disable_announced = False


def _disabled_checks() -> dict[str, set[str]]:
    """{check_name: {severities to drop}} from the env var ({} = none).

    Tokens are comma-separated; a bare ``<family>`` disables all severities,
    ``<family>:hard`` / ``<family>:note`` only that severity. Unknown family
    names warn once (typo guard) and are ignored.
    """
    global _disable_announced
    raw = (os.environ.get(DISABLE_ENV) or "").strip()
    out: dict[str, set[str]] = {}
    if not raw:
        return out
    for token in raw.replace(";", ",").replace(" ", ",").split(","):
        token = token.strip()
        if not token:
            continue
        name, _, sev = token.partition(":")
        name = name.strip().lower()
        if name not in _MECH_CHECK_NAMES:
            if name not in _warned_unknown:
                _warned_unknown.add(name)
                print(f"[physicality] WARNING: unknown check family '{name}' in "
                      f"{DISABLE_ENV} (valid: {', '.join(sorted(_MECH_CHECK_NAMES))})",
                      file=sys.stderr)
            continue
        sev = sev.strip().lower()
        sevs = {sev} if sev in {"hard", "note"} else {"hard", "note"}
        out.setdefault(name, set()).update(sevs)
    if out and not _disable_announced:
        _disable_announced = True
        desc = ", ".join(f"{n}({'/'.join(sorted(s))})" for n, s in sorted(out.items()))
        print(f"[physicality] NOTE: mech-check families disabled by "
              f"{DISABLE_ENV}: {desc}", file=sys.stderr)
    return out


def _f(v) -> float | None:
    try:
        if v is None:
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


_LN10 = math.log(10.0)


def _sersic_mu0(mag: float, re: float, n: float) -> float | None:
    """Analytic central surface brightness of a Sersic profile (zeropoint-free:
    only differences between components are used). None when n < 0.5 — the
    k ~ 2n - 1/3 + 4/(405n) approximation is invalid for flatter profiles."""
    if n < 0.5 or re <= 0:
        return None
    k = 2.0 * n - 1.0 / 3.0 + 4.0 / (405.0 * n)
    if k <= 0.05:
        return None
    mu_e = mag + 5.0 * math.log10(re) + 2.5 * math.log10(
        2.0 * math.pi * n * math.exp(k) / k ** (2.0 * n))
    return mu_e - 2.5 * k / _LN10


def _comp_mu0(c: dict, a_psf: float | None) -> float | None:
    """Central surface brightness of one fitted component; the psf peak uses
    the A_psf proxy (total flux spread over one PSF area)."""
    mag, t = _f(c.get("mag")), (c.get("type") or "").lower()
    if mag is None:
        return None
    if t == "psf":
        return mag + 2.5 * math.log10(a_psf) if a_psf else None
    if t == "expdisk":
        rs = _f(c.get("re"))
        return mag + 5.0 * math.log10(rs) + 2.5 * math.log10(2.0 * math.pi) if rs else None
    n, re = _f(c.get("n")), _f(c.get("re_effective"))
    if t == "sersic" and n and re:
        return _sersic_mu0(mag, re, n)
    return None


def _ellipse_r(theta_deg: float, a: float, b: float, pa_deg: float) -> float:
    """Radius of an ellipse (semi-axes a >= b, major-axis PA) along the
    direction theta_deg (degrees from +Y, N=+Y contract)."""
    d = math.radians(theta_deg - pa_deg)
    den = math.hypot(b * math.cos(d), a * math.sin(d))
    return a * b / den if den > 0 else math.inf


def point_inside_re_ellipse(px: float, py: float, comp: dict,
                            scale: float = 2.0) -> bool | None:
    """True when the point (px, py) lies inside the scale*Re ellipse of a
    shaped component dict (fitted x/y/re_effective, optional q/pa; N=+Y
    contract, GALFIT PA: from +Y CCW toward -X, i.e. Up=0 / Left=90 — the
    same chirality the 2*Re ellipses are DRAWN with on the model panel, so
    the VLM's visual judgement and this test cannot be mirror-flipped
    relative to each other).  Isotropic fallback (circle, scale*Re) when
    q/pa are unavailable; None when the geometry is unusable (no Re or no
    centre) — callers treat None as 'cannot test'.

    Shared by the enqueue-side companion gate (candidate_schema) and the
    record-side companion_embedding mech check — both pass scale=1.0 since
    the 2026-12-10 boundary revision (outer-only line = the 1*Re ellipse;
    scale=2.0 remains the default for any other geometry).
    """
    re_eff = _f(comp.get("re_effective"))
    x, y = _f(comp.get("x")), _f(comp.get("y"))
    if re_eff is None or re_eff <= 0 or x is None or y is None:
        return None
    a = scale * re_eff
    dx, dy = px - x, py - y
    r_pt = math.hypot(dx, dy)
    q = _f(comp.get("q", comp.get("ba")))
    pa = _f(comp.get("pa"))
    if q is not None and pa is not None and 0.0 < q <= 1.0 + 1e-6:
        # theta from +Y toward -X (Left=90), matching the PA convention above
        theta = math.degrees(math.atan2(-dx, dy))
        r_el = _ellipse_r(theta, a, a * q, pa)
    else:
        r_el = a
    return r_pt <= r_el


def outer_only_companions_active(graph) -> bool:
    """True when an ACTIVE temporary constraint carries the run-level
    'outer-only companions' restriction (non-expert default, 2026-12-09).
    Expert/unregistered runs stay on the plain E_COMPANION_TIMING semantics
    (embedded companions legal once the bulge/bar skeleton exists)."""
    for tc in (graph.g.graph.get("temporary_constraints") or []):
        if not tc.get("active", True):
            continue
        restrict = tc.get("restrict_structures") or {}
        if str(restrict.get("companion", "")).lower() == "outer-only":
            return True
    return False


_ONION_ANGLES = list(range(0, 180, 2))  # degrees, 2-degree steps


def scan_state_bound_hits(graph, state: dict) -> list[dict]:
    """Bound-hit dicts (provenance-aware) for a fitted state; [] when the
    artefacts/cons file are unavailable (old states, missing files)."""
    artifacts = state.get("artifacts", {})
    feedme = artifacts.get("feedme")
    fitted = artifacts.get("galfit_nn")
    if not feedme or not fitted or not os.path.exists(feedme) or not os.path.exists(fitted):
        return []
    meta = graph.g.graph.get("meta", {})
    try:
        from tools.parse_feedme import parse_feedme

        cons_rel = parse_feedme(feedme).get("constraint")
    except Exception:
        return []
    if not cons_rel or str(cons_rel).lower() == "none":
        return []
    cons_file = cons_rel if os.path.isabs(cons_rel) else \
        os.path.join(os.path.dirname(feedme), cons_rel)
    region = meta.get("fit_region")
    from beam.cons_decode import scan_cons_bound_hits

    hits, _warn = scan_cons_bound_hits(
        cons_file, feedme, fitted,
        psf_fwhm_px=meta.get("psf_fwhm_px"),
        fit_region=tuple(region) if region else None)
    return hits


def _flat_disk_corroborated(graph, dq: float | None) -> bool | None:
    """Image-level corroboration for a flat fitted disk (q < ONION_SKIP_Q).

    Returns True (flat disk corroborated — the directional nesting skip
    stands), False (flat q contradicts the image — degeneration suspected,
    re-arm the directional check and flag disk_shape_inconsistency) or None
    (no anchor information — legacy behaviour: the skip stands, so graphs
    initialised before q_iso existed replay unchanged).

    Anchors, in order: an explicit Stage-1 edge-on/dust-lane classification;
    then consistency with the outer-isophote axis ratio q_iso measured once
    at beam_init (graph meta ``q_iso_outer``). The fitter's own q never
    counts — the optimiser controls it (KILOGAS_120: disk q collapsed
    0.79 -> 0.26 in exactly the round the lens usurped 86.5% of the flux).
    """
    try:
        stage1 = str((graph.g.graph.get("stage1") or {}).get("morphology") or "")
    except Exception:
        stage1 = ""
    if stage1 and _EDGE_ON_RE.search(stage1):
        return True
    q_iso = _f((graph.g.graph.get("meta") or {}).get("q_iso_outer"))
    if q_iso is not None and dq is not None:
        return abs(dq - q_iso) <= ONION_Q_ISO_TOL
    return None


def compute_mech_checks(graph, state: dict) -> list[dict]:
    """Deterministic numeric check table for one fitted state."""
    checks: list[dict] = []
    inv = normalize_inventory(state.get("inventory", []))
    if not inv:
        return checks
    meta = graph.g.graph.get("meta", {})
    _mode = (meta.get("mode") or "galfit").lower()
    _is_mb = _mode == "galfits"
    _bands = meta.get("bands") or {} if _is_mb else {}
    if _is_mb:
        # canonical mb inventory is ARCSEC — derive the PSF scale from the
        # widest band (FWHM_px x pixscale) so the degeneracy / multi-pin
        # comparisons stay unit-consistent (P5)
        _fw = [float(v["fwhm_px"]) * float(v["pixscale"])
               for v in _bands.values()
               if v.get("fwhm_px") and v.get("pixscale")]
        psf = max(_fw) if _fw else 1.0
        _ref_band = next(iter(_bands.values()), None) or {}
        _ref_scale = float(_ref_band.get("pixscale") or 0.0)
        # px-denominated thresholds -> arcsec equivalents on the reference band
        _bar_compact = BAR_COMPACT_RE_PX * _ref_scale if _ref_scale \
            else BAR_COMPACT_RE_PX
    else:
        psf = _f(meta.get("psf_fwhm_px")) or 1.0
        _ref_scale = 0.0
        _bar_compact = BAR_COMPACT_RE_PX
    region = meta.get("fit_region")

    main = [c for c in inv if not _COMPANION_RE.match(c.get("name") or "")]
    shaped = [c for c in inv if (c.get("type") or "") != "psf"]  # companions included
    main_shaped = [c for c in main if (c.get("type") or "") != "psf"]

    # ---- re_chain (hard): decrease with rank among existing central comps,
    # within the 3% relative tolerance (the inner Re may exceed the adjacent
    # outer Re by at most RE_CHAIN_TOL)
    chain = [c for c in shaped if c.get("name") in RE_RANK and _f(c.get("re_effective"))]
    chain.sort(key=lambda c: RE_RANK[c["name"]])
    for a, b in zip(chain, chain[1:]):
        ra, rb = _f(a.get("re_effective")), _f(b.get("re_effective"))
        # decrease outward required, 3% slack: inner Re <= 1.03 * outer Re
        if ra > rb * (1.0 + RE_CHAIN_TOL) + RE_CHAIN_EPS_PX:
            checks.append({
                "severity": "hard", "check": "re_chain",
                "detail": f"re inversion: re_{a['name']}({ra:g}px) exceeds "
                          f"re_{b['name']}({rb:g}px) by more than "
                          f"{RE_CHAIN_TOL:.0%} (required decrease outward "
                          f"bulge < bar < lens < disk < outerdisk, 3% tolerance)",
            })

    # ---- bulge Re <= 0.5 * disk Re (hard; expert call 2026-10-29): a bulge
    # exceeding half the disk's effective radius is oversized — physically the
    # bulge should be a compact central concentration, not rival the disk.
    # Re comparison is in EFFECTIVE radii: an expdisk's raw `re` is Rs, the
    # record path stores re_effective = 1.68*Rs, which is what we read here.
    _b_c = next((c for c in shaped if c.get("name") == "bulge"), None)
    _d_c = next((c for c in shaped if c.get("name") in ("disk", "edgedisk")), None)
    _re_b = _f(_b_c.get("re_effective")) if _b_c else None
    _re_d = _f(_d_c.get("re_effective")) if _d_c else None
    if _re_b is not None and _re_d is not None and _re_b > 0.5 * _re_d:
        # bar-identity repair hint (user rule 2026-11-19): an oversized bulge
        # whose q falls inside the bar axis-ratio range (<= BAR_Q_HARD_MAX) is
        # the classic misidentified bar — a FLAT component rivaling the disk
        # in size is bar-like, not bulge-like (the q prior firing on the
        # bulge slot is not a disqualifier here: post-reclassify, as a bar,
        # that q is legal). Repair: reclassify(bulge->bar) carrying the fitted
        # light verbatim (the code applies the n=0.5-fixed bar mandate);
        # bundle add(bulge, compact round core) in the SAME candidate when no
        # AGN holds the compact-core role yet — with an AGN already present
        # the point core is covered and the reclassify stands alone.
        _hint = ""
        _q_b = _f(_b_c.get("q")) if _b_c else None
        if _q_b is not None and _q_b <= BAR_Q_HARD_MAX:
            _has_agn = any((c.get("name") or "") == "agn" for c in inv)
            if _has_agn:
                _hint = ("; bar-identity repair: reclassify(bulge->bar) — a "
                         "flat oversized 'bulge' (q within the bar range) "
                         "rivaling the disk is the classic misidentified bar; "
                         "the AGN already covers the compact-core role, so "
                         "the reclassify stands alone (fitted light carried "
                         "verbatim; the bar n=0.5-fixed mandate applies on "
                         "transcription, and the resulting bar must clear "
                         "the bar-disk projection size floor)")
            else:
                _hint = ("; bar-identity repair: reclassify(bulge->bar) + "
                         "add(bulge, compact round core: Re~1-3px, q~0.6-0.8, "
                         "n free) as ONE candidate — a flat oversized 'bulge' "
                         "(q within the bar range) rivaling the disk is the "
                         "classic misidentified bar, and with no AGN the "
                         "genuine compact core still needs its own component "
                         "(fitted light carried verbatim; the bar n=0.5-fixed "
                         "mandate applies on transcription, and the resulting "
                         "bar must clear the bar-disk projection size floor)")
        checks.append({
            "severity": "hard", "check": "re_ratio",
            "detail": f"re_bulge({_re_b:g}px) > 0.5 * re_disk({_re_d:g}px) — "
                      f"the bulge is oversized relative to the disk (must be "
                      f"at most half the disk's effective radius; expdisk "
                      f"compared in Re = 1.68*Rs)" + _hint,
        })

    # ---- axis_ratio (hard; all shaped components incl. companions) + priors (note)
    for c in shaped:
        q = _f(c.get("q"))
        if q is None:
            continue
        name = c.get("name") or "?"
        if q < THIN_LINE_Q:
            checks.append({"severity": "hard", "check": "axis_ratio",
                           "detail": f"{name} q={q:g} <= {THIN_LINE_Q:g}: thin-line "
                                     "degeneracy (infinitely thin component)"})
        if q > 1.0 + 1e-6:
            checks.append({"severity": "hard", "check": "axis_ratio",
                           "detail": f"{name} q={q:g} > 1.0 (impossible geometry)"})
    for c in main_shaped:
        q = _f(c.get("q"))
        if q is None:
            continue
        name = c.get("name") or "?"
        if name == "bar" and q > BAR_Q_HARD_MAX:
            checks.append({"severity": "hard", "check": "axis_ratio",
                           "detail": f"bar q={q:g} > {BAR_Q_HARD_MAX:g} (axis-ratio hard limit)"})
        elif name == "bar" and q > BAR_Q_NOTE_MAX:
            checks.append({"severity": "note", "check": "shape_prior",
                           "detail": f"bar q={q:g} in (0.5,{BAR_Q_HARD_MAX:g}] "
                                     "(round-bar watch: "
                                     "bar/lens identity confusion risk)"})
        if name == "bar":
            # needle floor (hard): below this no physical bar survives
            # projection — a ridge artefact chasing a nuclear spike / noise.
            # Fixed floor at 0.15 (astronomer-mandated); no PSF-coupled
            # resolution check (removed 2026-10-09 — it over-rejected
            # small-Re bars whose implied q floor rose far above 0.15).
            if q < BAR_Q_HARD_MIN:
                checks.append({"severity": "hard", "check": "shape_prior",
                               "detail": f"bar q={q:g} < {BAR_Q_HARD_MIN:g} "
                                         "(needle degeneration: not a bar — re-round "
                                         "q_init≈0.3 as a warm start; with a central "
                                         "<5 px spike present this is the point-source "
                                         "identity question (AGN branch), not a bar)"})
            elif q < BAR_Q_NOTE_MIN:
                checks.append({"severity": "note", "check": "shape_prior",
                               "detail": f"bar q={q:g} in "
                                         f"[{BAR_Q_HARD_MIN:g},{BAR_Q_NOTE_MIN:g}) "
                                         "(needle watch: unusually thin — verify the "
                                         "bar identity)"})
        if name == "bulge":
            if q < BULGE_Q_HARD_MIN:
                checks.append({"severity": "hard", "check": "shape_prior",
                               "detail": f"bulge q={q:g} < {BULGE_Q_HARD_MIN:g} "
                                         "(not a bulge: bar/lens/sliver identity question)"})
            elif q < BULGE_Q_NOTE_MIN:
                checks.append({"severity": "note", "check": "prior",
                               "detail": f"bulge q={q:g} < {BULGE_Q_NOTE_MIN:g} prior "
                                         "(bar/lens confusion risk)"})
        if name == "lens" and q <= LENS_Q_HARD_MIN:
            checks.append({"severity": "hard", "check": "shape_prior",
                           "detail": f"lens q={q:g} <= {LENS_Q_HARD_MIN:g} "
                                     "(lens requires q > 0.5)"})

    # ---- containment (hard): the 2*Re ellipse leaves the fit region.
    # The reach toward each edge is the ellipse support radius along the
    # cardinal directions (N=+Y contract: 0 deg = +y, 90 deg = +x), i.e. PA
    # and q both matter — a flat (q<<1) component whose major axis runs
    # diagonally reaches the edges far less than 2*Re. Isotropic fallback
    # (2*Re circle) only when q/pa are unavailable.
    if region:
        xmin, xmax, ymin, ymax = (float(v) for v in region)
        for c in shaped:
            re2 = _f(c.get("re_effective"))
            x, y = _f(c.get("x")), _f(c.get("y"))
            if re2 is None or x is None or y is None:
                continue
            re2 *= 2.0
            q = _f(c.get("q"))
            pa = _f(c.get("pa"))
            if q is not None and pa is not None and 0.0 < q <= 1.0 + 1e-6:
                rx = _ellipse_r(90.0, re2, re2 * q, pa)  # reach toward ±x edges
                ry = _ellipse_r(0.0, re2, re2 * q, pa)   # reach toward ±y edges
                geom = f"2*Re ({re2:g}px, q={q:g}, PA={pa:g}deg) reach " \
                       f"x±{rx:g}px / y±{ry:g}px"
            else:
                rx = ry = re2
                geom = f"2*Re ({re2:g}px, isotropic) reach x±{rx:g}px / y±{ry:g}px"
            if (x + rx > xmax + CONTAIN_TOL_PX or x - rx < xmin - CONTAIN_TOL_PX
                    or y + ry > ymax + CONTAIN_TOL_PX or y - ry < ymin - CONTAIN_TOL_PX):
                checks.append({"severity": "hard", "check": "containment",
                               "detail": f"outermost containment: {c.get('name')} {geom} "
                                         f"leaves the fit region "
                                         f"[{xmin:g},{xmax:g}]x[{ymin:g},{ymax:g}]"})

    # ---- concentric (hard): chained central components vs the anchor centre
    # (drawn from inv, not shaped: the psf-typed member — the agn point core —
    #  is a chain member too and must sit on the anchor centre; companions
    #  are excluded by name via CENTRAL_CHAIN membership)
    chained = [c for c in inv if c.get("name") in CENTRAL_CHAIN
               and _f(c.get("x")) is not None and _f(c.get("y")) is not None]
    anchor = next((c for c in chained if c.get("name") in {"disk", "edgedisk"}), None)
    if anchor is None and chained:
        anchor = min(chained, key=lambda c: _f(c.get("mag")) or 99.0)
    if anchor is not None:
        ax, ay = _f(anchor.get("x")), _f(anchor.get("y"))
        for c in chained:
            if c is anchor:
                continue
            dev = math.hypot(_f(c.get("x")) - ax, _f(c.get("y")) - ay)
            if dev > CONCENTRIC_TOL_PX:
                checks.append({"severity": "hard", "check": "concentric",
                               "detail": f"{c.get('name')} centre deviates {dev:.2f}px "
                                         f"(> {CONCENTRIC_TOL_PX:g}px) from the "
                                         f"{anchor.get('name')} anchor centre"})

    # ---- degeneracy (hard): near-identical Re pairs (main galaxy only —
    # a companion at a different position with similar Re is not degeneracy)
    for i, a in enumerate(main_shaped):
        for b in main_shaped[i + 1:]:
            ra, rb = _f(a.get("re_effective")), _f(b.get("re_effective"))
            if ra is None or rb is None or min(ra, rb) <= psf:
                continue
            if min(ra, rb) / max(ra, rb) > DEGENERACY_RATIO:
                checks.append({"severity": "hard", "check": "degeneracy",
                               "detail": f"{a.get('name')} ({ra:g}px) and {b.get('name')} "
                                         f"({rb:g}px) degeneracy (Re ratio > "
                                         f"{DEGENERACY_RATIO:g}, both > PSF FWHM)"})

    # ---- companion_embedding (hard, outer-only runs only): with the
    # run-level outer-only restriction ACTIVE (non-expert default,
    # 2026-12-09), every fitted companion's CENTRE must lie outside the
    # 1*Re ellipse of the disk/edgedisk (multi-component regime) or the
    # singlesersic (single-Sersic regime) — an embedded companion is
    # expert-only territory (E_COMPANION_TIMING semantics hold there).
    # Boundary 2*Re -> 1*Re (2026-12-10, user-directed): the classic
    # embedded contamination zone 0.3-0.8*Re stays illegal; the 1-2*Re
    # annulus of adjacent/overlapping-disk companions is admitted
    # (KILOGAS_48 lesson). The drawn dashed panel ellipse stays 2*Re —
    # the blob needs to clear only HALF its extent along the
    # centre-to-blob direction.
    # Fitted centres, not declared ones: a companion added outside can
    # drift inside (its centre is free within the +/-5 px window), and the
    # record-time table is the authoritative backstop behind the
    # enqueue-side declared-coordinate gate.
    if outer_only_companions_active(graph):
        anchor = next((c for c in main if c.get("name") in ("disk", "edgedisk")), None)
        if anchor is None:
            anchor = next((c for c in main if c.get("name") == "singlesersic"), None)
        for c in inv:
            if not _COMPANION_RE.match(c.get("name") or ""):
                continue
            cx, cy = _f(c.get("x")), _f(c.get("y"))
            if anchor is None or cx is None or cy is None:
                continue
            if point_inside_re_ellipse(cx, cy, anchor, scale=1.0):
                checks.append({
                    "severity": "hard", "check": "companion_embedding",
                    "detail": f"{c.get('name')} centre "
                              f"({cx:g},{cy:g}) lies inside the "
                              f"{anchor.get('name')} 1*Re ellipse — EMBEDDED "
                              "companion; this run admits outer companions "
                              "only (blob centre must clear the 1*Re ellipse "
                              "— HALF the extent of the dashed 2*Re ellipses "
                              "drawn on the model panel); repair: "
                              "remove(companion), or re-identify the blob as "
                              "central structure (bulge/bar) instead of "
                              "tuning the companion's position/parameters"})

    # ---- bound pins (provenance-aware severity)
    seen_pins: set[tuple] = set()
    for h in scan_state_bound_hits(graph, state):
        key = (h.get("comp"), h.get("param"), h.get("direction"))
        if key in seen_pins:
            continue
        seen_pins.add(key)
        band = h.get("band") or [None, None]
        if h.get("exempt"):
            checks.append({"severity": "note", "check": "bound_pin",
                           "detail": f"{h.get('comp')} {h.get('param')}={h.get('fitted'):g} "
                                     f"at the {h.get('direction')} bound (exempt: {h.get('note')})"})
        elif h.get("provenance") == "self-imposed":
            checks.append({"severity": "hard", "check": "bound_pin",
                           "detail": f"{h.get('comp')} {h.get('param')}={h.get('fitted'):g} pinned "
                                     f"at the {h.get('direction')} bound "
                                     f"[{band[0]:g},{band[1]:g}] (self-imposed band: the "
                                     "candidate premise failed — relax or repair)"})
        else:
            checks.append({"severity": "note", "check": "bound_pin",
                           "detail": f"{h.get('comp')} {h.get('param')}={h.get('fitted'):g} at the "
                                     f"{h.get('direction')} bound "
                                     f"[{band[0]:g},{band[1]:g}] "
                                     f"({h.get('provenance')} band)"})

    # ---- onion nesting (hard; expert round 2, replay-validated rule B):
    # 2Re ellipses of the central chain must nest, in two layers:
    #   (a) AREA ordering — always on, any disk q: the inner 2*Re ellipse
    #       AREA (Re^2*q, semi-axes Re and q*Re) must stay below the outer's.
    #       Well defined even for flat disks, where directional containment is
    #       geometrically degenerate along the minor axis.
    #   (b) DIRECTIONAL containment (sampled over position angles) — skipped
    #       in the flat-disk regime (disk q < 0.3 or the edgedisk slot) ONLY
    #       when the flat disk is corroborated by image-level evidence
    #       (_flat_disk_corroborated); a fitted q below the threshold without
    #       corroboration is itself flagged (disk_shape_inconsistency) and the
    #       directional layer re-arms.
    # Both layers per-pair exempt when the inner is a bulge rounder than the
    # outer by > 0.25 (a round bulge sits laterally wider than a flat bar /
    # covers more projected area than a thin disk — the normal configuration;
    # this also protects genuine edge-on decompositions' thick bulges).
    by = {c["name"]: c for c in main_shaped if c.get("name") in CENTRAL_CHAIN}
    onion_chain = [n for n in ("outerdisk", "disk", "lens", "bar", "bulge")
                   if n in by]
    if "edgedisk" not in by and onion_chain:
        dq = _f(by["disk"].get("q")) if "disk" in by else None
        run_directional = dq is None or dq >= ONION_SKIP_Q
        if not run_directional and _flat_disk_corroborated(graph, dq) is False:
            q_iso = _f((graph.g.graph.get("meta") or {}).get("q_iso_outer"))
            anchor_txt = f"q_iso={q_iso:.2f}" if q_iso is not None else "q_iso unavailable"
            checks.append({
                "severity": "note", "check": "disk_shape_inconsistency",
                "detail": f"fitted disk q={dq:g} is far flatter than the image-level "
                          f"outer-isophote anchor ({anchor_txt}, |delta| > "
                          f"{ONION_Q_ISO_TOL:g}) and Stage-1 does not classify the "
                          "galaxy edge-on — possible degenerate flattening (disk-role "
                          "collapse / flux usurpation); advisory only: q_iso is a "
                          "coarse single-m outer-isophote measurement (jwst/1071: "
                          "note-level, does not veto PASS)"})
            run_directional = True
        for outer, inner in zip(onion_chain, onion_chain[1:]):
            co, ci = by[outer], by[inner]
            qo, qi = _f(co.get("q")), _f(ci.get("q"))
            if inner == "bulge" and qo is not None and qi is not None \
                    and qi - qo > ONION_BULGE_MISMATCH:
                continue
            ao = _f(co.get("re_effective"))
            ai = _f(ci.get("re_effective"))
            if not ao or not ai:
                continue
            bo, bi = (qo or 1.0) * ao, (qi or 1.0) * ai
            area_ratio = (ai * bi) / (ao * bo)
            if area_ratio > 1.0 + ONION_TOL:
                checks.append({"severity": "hard", "check": "onion",
                               "detail": f"{inner} 2*Re ellipse area exceeds "
                                         f"{outer} (Re^2*q ratio {area_ratio:.2f}; "
                                         f"q_{inner}={qi or 1:g}, "
                                         f"q_{outer}={qo or 1:g})"})
            if run_directional:
                po = _f(co.get("pa")) or 0.0
                pi = _f(ci.get("pa")) or 0.0
                worst = max(_ellipse_r(t, ai, bi, pi) / _ellipse_r(t, ao, bo, po)
                            for t in _ONION_ANGLES)
                if worst > 1.0 + ONION_TOL:
                    checks.append({"severity": "hard", "check": "onion",
                                   "detail": f"{inner} 2*Re ellipse pokes out of "
                                             f"{outer} (max radius ratio {worst:.2f}; "
                                             f"q_{inner}={qi or 1:g}, q_{outer}={qo or 1:g})"})

    # ---- multi-pin composite collapse rule (2026-10-17 VLM-verdict
    # retirement compensation, KILOGAS_113): three simultaneous note-level
    # pins on one sersic-family component — Re at the PSF-scale floor AND
    # mag pinned at the lowest component magnitude AND n at its cap —
    # synthesize to a hard "numerical artifact" (the VLM used to make this
    # exact judgment; the per-parameter mech rules only see notes).
    if psf:
        for _nm in ("bulge", "singlesersic", "bar"):
            c_ = by.get(_nm)
            if not c_:
                continue
            _re_ = _f(c_.get("re_effective"))
            if _re_ is None or _re_ > psf * 1.05:
                continue          # the anchor condition: Re at the PSF floor
            _n_ = _f(c_.get("n"))
            _nband = (state.get("cons_effective") or {}).get(
                f"{c_.get('number')}.n") if c_.get("number") else None
            _ncap = float(_nband[1]) if _nband and _nband[1] else 8.0
            _n_at_cap = _n_ is not None and _n_ >= 0.98 * _ncap
            _mag_pin = any(m.get("check") == "bound_pin"
                          and "mag" in str(m.get("detail", "") and _nm in str(m.get("detail", "")))
                          for m in (state.get("mech_checks") or []))
            _pins = (1 + (1 if _n_at_cap else 0) + (1 if _mag_pin else 0))
            if _pins >= 2:
                checks.append({
                    "severity": "hard", "check": "shape_prior",
                    "detail": f"{_nm} collapsed to a numerical artifact: "
                              f"Re={_re_:.3f}px at the PSF-scale floor with "
                              f"simultaneous parameter pins (n={_n_ if _n_ is None else round(_n_,2)} "
                              f"at cap, {_nm} mag at a bound) — multiple bound "
                              "pins + floor Re = the fit degenerated; re-seed "
                              "or re-identify (point-source / role question), "
                              "not a tuning problem"})

    # ---- flat-disk regime AREA CAPS (KILOGAS_114 A.1 retrospective): when
    # the directional layer is skipped (fitted disk q < ONION_SKIP_Q, or the
    # edgedisk slot which never runs it), tip-poking/crossing goes unchecked,
    # and the round-bulge exemption (qi - qo > 0.25 voids BOTH layers) leaves
    # a round bulge inside a FLAT disk completely unexamined — KILOGAS_114
    # A.1: bulge 2*Re area = 182% of the flat disk (Re_eff 45.8, q 0.126 vs
    # bulge Re 34.4, q 0.406), visibly crossing on the panel, verdict PASS
    # with an empty mech table. In that regime the inner components must
    # instead keep a MARGIN of the disk's 2*Re area (user-specified caps):
    # bulge <= 50%, bar <= 70%. NOT subject to the round-bulge exemption —
    # a round bulge laterally wider than a flat DISK is the pathology this
    # catches, not a normal configuration.
    FLAT_DISK_AREA_CAPS = {"bulge": 0.50, "bar": 0.70}
    disk_c = by.get("edgedisk") or by.get("disk")
    if disk_c is not None:
        dq_cap = _f(disk_c.get("q"))
        ad_cap = _f(disk_c.get("re_effective"))
        flat_regime = (disk_c.get("name") == "edgedisk"
                       or (dq_cap is not None and dq_cap < ONION_SKIP_Q))
        if flat_regime and ad_cap and dq_cap:
            a_disk = ad_cap * ad_cap * dq_cap
            for inner_name, cap in FLAT_DISK_AREA_CAPS.items():
                ci = by.get(inner_name)
                if ci is None:
                    continue
                ai = _f(ci.get("re_effective"))
                qi = _f(ci.get("q"))
                if ai is None or qi is None:
                    continue
                frac = (ai * ai * qi) / a_disk
                if frac > cap:
                    checks.append({
                        "severity": "hard", "check": "onion",
                        "detail": f"{inner_name} 2*Re ellipse covers {frac:.0%} "
                                  f"of the flat disk's area (cap {cap:.0%}; "
                                  f"q_disk={dq_cap:g}, q_{inner_name}={qi:g}) — "
                                  "directional containment is skipped in the "
                                  "flat-disk regime and the round-bulge exemption "
                                  "voids the bare area ordering, so the inner "
                                  "component must keep an area MARGIN instead; a "
                                  "bulge/bar comparable to (or larger than) the "
                                  "flat disk in projected area is the crossing "
                                  "pathology (KILOGAS_114 A.1: bulge at 182% of "
                                  "the disk, unchecked)"})

    # ---- shape order (hard): a bar must be more elongated than its lens
    bar_c, lens_c = by.get("bar"), by.get("lens")
    if bar_c and lens_c:
        qb, ql = _f(bar_c.get("q")), _f(lens_c.get("q"))
        if qb is not None and ql is not None and qb >= ql:
            checks.append({"severity": "hard", "check": "shape_order",
                           "detail": f"q_bar={qb:g} >= q_lens={ql:g} "
                                     "(a bar must be flatter than the lens)"})

    # ---- bar compactness identity (note; 2026-10-30 expert call): a bar with
    # Re < BAR_COMPACT_RE_PX, q > BAR_COMPACT_Q and NO bulge in the model is
    # more plausibly a misidentified bulge/inner oval than a bar — real bars
    # are extended structures, and a compact, only mildly elongated central
    # component is the bulge signature. Advisory identity repair (note, never
    # a veto): reclassify(bar->bulge) — a same-slot bijection carrying the
    # fitted light parameters verbatim, the n=0.5 bar mandate releasing on
    # transcription — is a COMPLETE repair by itself when the residuals show
    # no extended elongated feature; ONLY IF such a feature remains is an
    # additional add(bar) warranted, with an Re LARGER than the current one
    # and its parameters seeded from that residual feature.
    if bar_c and "bulge" not in by:
        _rb = _f(bar_c.get("re_effective"))
        _qb = _f(bar_c.get("q"))
        _unit = 'arcsec (ref band)' if _is_mb else 'px'
        if _rb is not None and _qb is not None \
                and _rb < _bar_compact and _qb > BAR_COMPACT_Q:
            checks.append({
                "severity": "note", "check": "bar_identity",
                "detail": f"bar Re={_rb:g} < {_bar_compact:g} {_unit} with "
                          f"q={_qb:g} > {BAR_COMPACT_Q:g} and no bulge in the "
                          "model — a compact, only mildly elongated central "
                          "component is more plausibly a bulge (inner oval) "
                          "than a bar; suggested repair: reclassify(bar->bulge) "
                          "(fitted light parameters carried verbatim) — a "
                          "COMPLETE repair by itself when the residuals show "
                          "no extended elongated feature; ONLY IF such a "
                          "feature remains, additionally add(bar) with a "
                          "LARGER Re, its Re/q/PA/mag seeded from that "
                          "residual feature's measured geometry",
            })

    # ---- bar-disk projection size floor (hard; user rule 2026-11-18): a bar
    # buried inside the disk's central region is not an extended structure.
    # Project the bar's major axis onto the disk's axes and require it to
    # clear 15% of the corresponding disk semi-axis:
    #   max( Re_bar*|sin(dPA)| / (Re_disk*q_disk),  Re_bar*|cos(dPA)| / Re_disk )
    #   > 0.15,  dPA = PA_bar - PA_disk (deg -> rad via /180*pi)
    # Both ratios are dimensionless (Re in the same unit, effective radii), so
    # the check is mode-agnostic (px / arcsec ref band). Repair hints: (1) no
    # bulge in the model AND bar q > 0.3 -> the component is plausibly a
    # BULGE (reclassify); (2) reseed the bar's parameters to a physical size/
    # attitude grounded in the residual evidence; (3) remove(bar).
    if bar_c:
        _dsk = by.get("disk") or by.get("edgedisk")
        _rb2 = _f(bar_c.get("re_effective"))
        _pb = _f(bar_c.get("pa"))
        _rd2 = _f(_dsk.get("re_effective")) if _dsk else None
        _qd = _f(_dsk.get("q")) if _dsk else None
        _pd = _f(_dsk.get("pa")) if _dsk else None
        if all(v is not None for v in (_rb2, _pb, _rd2, _qd, _pd)) \
                and _rd2 > 0 and _qd > 0:
            theta = math.radians(_pb - _pd)
            v_minor = _rb2 * abs(math.sin(theta)) / (_rd2 * _qd)
            v_major = _rb2 * abs(math.cos(theta)) / _rd2
            _proj = max(v_minor, v_major)
            if _proj <= 0.15:
                hints = []
                if "bulge" not in by and (_f(bar_c.get("q")) or 0.0) > 0.3:
                    hints.append("no bulge in the model and the bar q > 0.3 — "
                                 "the component is possibly a BULGE (compact, "
                                 "only mildly elongated central concentration): "
                                 "reclassify(bar->bulge) carrying the fitted "
                                 "light parameters verbatim")
                hints.append("OR reseed the bar's parameters to make it "
                             "physical (a larger Re and/or a PA aligned with "
                             "the measured bar-feature direction, grounded in "
                             "the residual evidence)")
                hints.append("OR remove(bar), letting the neighbouring "
                             "components reabsorb the light")
                checks.append({
                    "severity": "hard", "check": "bar_size_floor",
                    "detail": f"bar too small relative to the disk: "
                              f"max(Re_bar*|sin(dPA)|/(Re_disk*q_disk)="
                              f"{v_minor:.3f}, Re_bar*|cos(dPA)|/Re_disk="
                              f"{v_major:.3f}) = {_proj:.3f} <= 0.15 "
                              f"(Re_bar={_rb2:g}, Re_disk={_rd2:g}, q_disk="
                              f"{_qd:g}, dPA={_pb - _pd:g}deg) — the bar is "
                              "buried inside the disk's central region, not an "
                              "extended structure (non-physical); repairs: "
                              + "; ".join(hints),
                })

    # ---- profile priors (hard): lens/outerdisk n
    if lens_c:
        ln = _f(lens_c.get("n"))
        if ln is not None:
            if ln >= LENS_N_HARD_MIN:
                checks.append({"severity": "hard", "check": "profile_prior",
                               "detail": f"lens n={ln:g} >= {LENS_N_HARD_MIN:g} "
                                         "(not a lens profile: identity question)"})
            elif ln >= LENS_N_NOTE_MIN:
                checks.append({"severity": "note", "check": "profile_prior",
                               "detail": f"lens n={ln:g} in [0.5,0.6) (lens prior is n < 0.5)"})
    outer_c = by.get("outerdisk")
    if outer_c and (outer_c.get("type") or "") == "sersic":
        on = _f(outer_c.get("n"))
        if on is not None and on >= OUTERDISK_N_HARD_MAX:
            checks.append({"severity": "hard", "check": "profile_prior",
                           "detail": f"outerdisk n={on:g} >= 1.0 (outer envelope "
                                     "must be n < 1)"})

    # ---- bulge n at the cap (note; Plate0284 retrospective): a free bulge n
    # pinned at the default upper bound wants a cuspier-than-n=8 core —
    # usually an unfitted central point source (compact bulge) or envelope
    # flux-grabbing (large-Re bulge). The pin is a diagnostic fact, never a
    # veto (original default band); the prompt repair menu maps the competing
    # candidates (add(agn)+n re-warm / disk role reapportionment / giant-
    # elliptical waiver). Raising the cap or freezing n=8 is NOT a repair.
    bulge_c = by.get("bulge")
    if bulge_c:
        bn = _f(bulge_c.get("n"))
        t_n = (bulge_c.get("toggles") or {}).get("n", 1)
        t_n = 1 if t_n is None else t_n
        try:
            n_free = int(t_n) == 1
        except (TypeError, ValueError):
            n_free = True
        if bn is not None and n_free:
            num = str(bulge_c.get("number") or "")
            band = (state.get("cons_effective") or {}).get(f"{num}.n")
            cap = _f(band[1]) if band else None
            if (cap is not None and bn >= 0.98 * cap) or (cap is None and bn >= 7.84):
                checks.append({"severity": "note", "check": "profile_prior",
                               "detail": f"bulge n={bn:g} at the n upper bound "
                                         f"{cap if cap is not None else 8.0:g} "
                                         "(point-source/envelope identity question: a "
                                         "cuspier core usually compensates an unfitted "
                                         "central point source; a large-Re high-n wing "
                                         "grabs envelope flux)"})
            # mirror pin at the LOWER bound (user rule 2026-11-17): a free n
            # scraping the 0.1 floor wants a flatter-than-physical profile —
            # the flat-core identity question. For a SMALL bulge (Re < 3 px)
            # this co-occurs with q flatness and residual contamination; the
            # prompt repair menu maps it to the four-axis joint reseed
            # (Re, n, q, PA) via the remove+add(bulge) rebuild.
            lo = _f(band[0]) if band else 0.1
            if lo is not None and bn <= 1.02 * lo + 1e-9:
                checks.append({"severity": "note", "check": "profile_prior",
                               "detail": f"bulge n={bn:g} at the n lower bound "
                                          f"{lo:g} (flat-core identity question: the "
                                          "'bulge' wants a flatter-than-physical "
                                          "profile; for a small bulge Re < 3 px use "
                                          "the four-axis joint reseed Re/n/q/PA via "
                                          "remove+add(bulge))"})

    # ---- mu0 ordering (hard; analytic central surface brightness)
    # mb: A_psf is px^2 of the reference band while mu0 differences run on
    # arcsec Re — convert to arcsec^2 so the AGN proxy stays consistent
    a_psf = _f(meta.get("a_psf_px2"))
    if _is_mb and a_psf and _ref_scale:
        a_psf = a_psf * _ref_scale * _ref_scale
    m_disk = _comp_mu0(by["disk"], a_psf) if "disk" in by else None
    m_bulge = _comp_mu0(by["bulge"], a_psf) if "bulge" in by else None
    m_bar = _comp_mu0(by["bar"], a_psf) if "bar" in by else None
    agn = next((c for c in inv if c.get("name") == "agn"), None)
    m_agn = _comp_mu0(agn, a_psf) if agn else None
    if m_bulge is not None and m_disk is not None and m_bulge >= m_disk:
        checks.append({"severity": "hard", "check": "mu0_order",
                       "detail": f"mu0_bulge={m_bulge:.2f} >= mu0_disk={m_disk:.2f} "
                                 "(central surface-brightness inversion: flux "
                                 "misallocation or bulge/disk identity swap)"})
    if m_agn is not None and m_bulge is not None and m_agn >= m_bulge:
        checks.append({"severity": "hard", "check": "mu0_order",
                       "detail": f"mu0_agn={m_agn:.2f} >= mu0_bulge={m_bulge:.2f} "
                                 "(the AGN peak is not the brightest central source "
                                 "— A_psf proxy)"})
    # ---- flux share: fractions of the total model light
    lum_list = [10.0 ** (-0.4 * _f(c.get("mag")))
                for c in inv if _f(c.get("mag")) is not None]
    named_lum = {c.get("name"): 10.0 ** (-0.4 * _f(c.get("mag")))
                 for c in inv if c.get("name") in ("bar", "lens", "bulge")
                 and _f(c.get("mag")) is not None}
    tot = sum(lum_list)
    if tot > 0 and named_lum:
        fb = named_lum.get("bar", 0.0) / tot
        fl = named_lum.get("lens", 0.0) / tot
        fbu = named_lum.get("bulge", 0.0) / tot if "bulge" in named_lum else None
        if fbu is not None and fbu < BULGE_EXIST_FLOOR:
            checks.append({"severity": "hard", "check": "flux_share",
                           "detail": f"bulge flux fraction {fbu * 100:.1f}% < "
                                     f"{BULGE_EXIST_FLOOR * 100:.0f}% existence floor — "
                                     "the bulge should not exist here or other components "
                                     "over-absorbed its flux (remove(bulge) Occam-validation "
                                     "/ mag reapportionment / compact+spike -> the AGN "
                                     "replacement channel)"})
        if "bar" in named_lum:
            if fb < BAR_EXIST_FLOOR:
                checks.append({"severity": "hard", "check": "flux_share",
                               "detail": f"bar flux fraction {fb * 100:.1f}% < "
                                         f"{BAR_EXIST_FLOOR * 100:.0f}% existence floor — "
                                         "the bar should not exist here or other components "
                                         "over-absorbed its flux (remove(bar) / mag "
                                         "reapportionment)"})
            elif not (BAR_FLUX_WIN[0] <= fb <= BAR_FLUX_WIN[1]):
                checks.append({"severity": "note", "check": "flux_share",
                               "detail": f"bar flux fraction {fb * 100:.1f}% outside "
                                         f"{BAR_FLUX_WIN[0] * 100:.0f}-"
                                         f"{BAR_FLUX_WIN[1] * 100:.0f}%"})
        if "lens" in named_lum and not (LENS_FLUX_WIN[0] <= fl <= LENS_FLUX_WIN[1]):
            checks.append({"severity": "note", "check": "flux_share",
                           "detail": f"lens flux fraction {fl * 100:.1f}% outside "
                                     f"{LENS_FLUX_WIN[0] * 100:.0f}-{LENS_FLUX_WIN[1] * 100:.0f}%"})
        if "bar" in named_lum and "lens" in named_lum and fl >= fb:
            checks.append({"severity": "hard", "check": "flux_share",
                           "detail": f"lens flux fraction {fl * 100:.1f}% >= bar "
                                     f"{fb * 100:.1f}% (a lens must not outshine its bar)"})

    # ---- zombies (note only — never a removal ground by itself)
    for z in state.get("zombies", []) or []:
        checks.append({"severity": "note", "check": "zombie",
                       "detail": f"{z}: flux < 0.5% of the brightest component "
                                 "(zombie flag — dedup criterion only)"})

    # ---- administrative disable filter (GALMCP_DISABLE_MECH_CHECKS): drop
    # the configured families before anything consumes the table (the
    # record-time mech verdict settle, prompt digest).
    disabled = _disabled_checks()
    if disabled:
        checks = [c for c in checks
                  if c.get("severity") not in disabled.get(c.get("check"), ())]

    return checks
