"""1D Surface Brightness Profile rendering for GALFIT comparison plots.

Provides isophote-based radial profile extraction and matplotlib rendering
of data vs model surface brightness with a residual sub-panel.
"""

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Ellipse as EllipsePatch
from matplotlib.colors import Normalize

try:
    from photutils.isophote import EllipseSample, Ellipse
    from photutils.isophote.geometry import EllipseGeometry
    HAS_PHOTUTILS = True
except ImportError:
    HAS_PHOTUTILS = False

DEFAULT_COLORS = ['#1f77b4', '#2ca02c', '#ff7f0e', '#d62728',
                  '#9467bd', '#8c564b', '#e377c2', '#7f7f7f']

# Stable semantic color->identity mapping, shared by the model-panel 2·Re ellipses
# and the 1D component curves so panels (and successive fitting rounds) can be
# cross-referenced by color: disk=blue, bulge=green, bar=orange, lens=red,
# companion=purple, agn/nucleus=brown. Repeated instances of the same type
# (companion2/companion3/...) get distinct variant hues via
# assign_component_colors — see REPEAT_VARIANT_COLORS below.
SEMANTIC_COLORS = {
    'disk': '#1f77b4',
    'bulge': '#2ca02c',
    'bar': '#ff7f0e',
    'lens': '#d62728',
    'companion': '#9467bd',
    'agn': '#8c564b',
    'nucleus': '#8c564b',
}

# Name tokens mapping to the same physical family. Companions are labeled
# variously across configs (comp/compS/companion/secondary/satellite); all
# must share ONE color family AND one occurrence counter, otherwise e.g. a
# component named "comp" misses the 'companion' token, falls into the
# positional DEFAULT_COLORS fallback, and can collide with another type's
# color (observed: comp → DEFAULT_COLORS[3] = lens red) or change color
# between rounds when list positions shift.
SEMANTIC_TOKENS = {
    'disk': 'disk', 'bulge': 'bulge', 'bar': 'bar', 'lens': 'lens',
    'companion': 'companion', 'comp': 'companion', 'secondary': 'companion',
    'satellite': 'companion', 'agn': 'agn', 'nucleus': 'nucleus',
}


def semantic_family(name):
    """Family key for a component name (name-substring match), None if
    unrecognized. All companion-style tokens resolve to 'companion'."""
    key = str(name).lower() if name else ''
    for token, family in SEMANTIC_TOKENS.items():
        if token in key:
            return family
    return None

# tab10 hues no semantic type claims (blue/orange/green/red/purple/brown are
# taken, gray is reserved for the sky line). Assigned to the 2nd+ instance of a
# repeated type — in practice companion2/companion3, which would otherwise all
# collapse onto the same purple in the ellipses, legend and SB-profile curves.
REPEAT_VARIANT_COLORS = ['#17becf', '#bcbd22', '#e377c2']  # cyan, olive, pink


def component_color(name, index: int = 0) -> str:
    """Color for a component: semantic identity first (family substring match,
    so comp/compS/companion/secondary/satellite all read as companions),
    positional DEFAULT_COLORS fallback for unrecognized names."""
    family = semantic_family(name)
    if family is not None:
        return SEMANTIC_COLORS[family]
    return DEFAULT_COLORS[index % len(DEFAULT_COLORS)]


def assign_component_colors(names) -> list:
    """Color list for a full component-name list: the first instance of each
    semantic type keeps its type color; repeats (companion2, companion3, ...)
    take distinct variant hues so same-type components stay distinguishable
    everywhere the palette is drawn (model-panel 2·Re ellipses, legend, 1D
    SB-profile curves). Occurrence order follows the list order (the lyric's
    P-block order, stable across hot-start rounds), so colors are consistent
    across bands and rounds."""
    seen = {}
    colors = []
    for i, name in enumerate(names):
        family = semantic_family(name)
        if family is None:
            colors.append(DEFAULT_COLORS[i % len(DEFAULT_COLORS)])
            continue
        k = seen.get(family, 0)
        seen[family] = k + 1
        colors.append(SEMANTIC_COLORS[family] if k == 0
                      else REPEAT_VARIANT_COLORS[(k - 1) % len(REPEAT_VARIANT_COLORS)])
    return colors

integrmode = 'nearest_neighbor'
def parse_photometry_params(param_file: str) -> tuple[float, float]:
    """Parse zeropoint (J) and plate scale (K) from a GALFIT parameter file."""
    zeropoint, pltscale = 21.097, 0.750
    try:
        with open(param_file) as f:
            for line in f:
                s = line.strip()
                if s.startswith("J)"):
                    zeropoint = float(s.split()[1])
                elif s.startswith("K)"):
                    pltscale = float(s.split()[1])
    except Exception:
        pass
    return zeropoint, pltscale

def determine_center(image, mask=None):
    """Determine the fitting centre.

    1. Compute the flux-weighted centroid of positive pixels.
    2. If it is offset from the image centre by > CENTER_OFFSET_MAX, use the image centre.
    """
    ny, nx = image.shape
    img_cx, img_cy = (nx - 1) / 2.0, (ny - 1) / 2.0

    positive = image > 0
    if mask is not None:
        positive &= ~mask

    if not np.any(positive):
        return img_cx, img_cy

    values = np.where(positive, image, 0)
    total = values.sum()
    if total <= 0:
        return img_cx, img_cy

    yy, xx = np.indices(image.shape)
    cx = (xx * values).sum() / total
    cy = (yy * values).sum() / total

    offset = np.sqrt((cx - img_cx)**2 + (cy - img_cy)**2)
    if offset > 3: #CENTER_OFFSET_MAX
        return img_cx, img_cy
    return cx, cy
def get_initial_params(image, mask=None):
    """Derive initial isophote-fitting parameters from the image (generic path when no segmentation map is available)."""
    ny, nx = image.shape

    # Get center 10x10 region coordinates
    half_size = 5  # 10x10 = ±5 pixels from center
    y_start = max(0, ny // 2 - half_size)
    y_end = min(ny, ny // 2 + half_size + 1)
    x_start = max(0, nx // 2 - half_size)
    x_end = min(nx, nx // 2 + half_size + 1)

    # Extract central region
    central_region = image[y_start:y_end, x_start:x_end]

    # Find peak in central region
    if mask is not None and np.any(mask > 0):
        masked = image.copy()
        masked[mask > 0] = -np.inf
        central_masked = masked[y_start:y_end, x_start:x_end]
        peak_local_y, peak_local_x = np.unravel_index(np.argmax(central_masked), central_masked.shape)
    else:
        peak_local_y, peak_local_x = np.unravel_index(np.argmax(central_region), central_region.shape)

    # Convert to full image coordinates
    peak_y = y_start + peak_local_y
    peak_x = x_start + peak_local_x
    cx, cy = float(peak_x), float(peak_y)
    # cx, cy = determine_center(image)

    # Estimate ellipticity and PA from second moments
    positive = image > 0
    if mask is not None:
        positive &= ~mask

    if np.sum(positive) < 10:
        return cx, cy, 0.2, 0.0, max(3, min(nx, ny) // 6)

    values = np.where(positive, image, 0)
    total = values.sum()
    if total <= 0:
        return cx, cy, 0.2, 0.0, max(3, min(nx, ny) // 6)

    yy, xx = np.indices(image.shape)
    dx = xx - cx
    dy = yy - cy
    w = values / total

    x2 = np.sum(w * dx * dx)
    y2 = np.sum(w * dy * dy)
    xy = np.sum(w * dx * dy)

    # Major-axis orientation
    theta = 0.5 * np.arctan2(2 * xy, x2 - y2)
    # Ellipticity
    Ixx = x2 * np.cos(theta)**2 + 2 * xy * np.cos(theta) * np.sin(theta) + y2 * np.sin(theta)**2
    Iyy = x2 * np.sin(theta)**2 - 2 * xy * np.cos(theta) * np.sin(theta) + y2 * np.cos(theta)**2
    eps = 1.0 - np.sqrt(Iyy / max(Ixx, 1e-30))
    eps = np.clip(eps, 0.01, 0.9)

    # Initial semi-major-axis length: based on the second-moment scale
    sma0 = max(3, int(round(np.sqrt(Ixx) * 0.5)))

    return cx, cy, eps, theta, sma0
def fit_data_isophotes(image_data, sma_max=None, mask=None, auto_sky=True):
    """Fit isophotes with fixed center (peak pixel), 2-step approach.

    Step 1: Fixed center, free PA/eps, large maxsma -> find outer boundary + derive PA
    Step 2: Fixed center, fixed PA (from Step 1), free eps, bounded maxsma
    """
    if not HAS_PHOTUTILS:
        return None
    if np.any(np.isnan(image_data)):
        image_data = np.nan_to_num(image_data, nan=0.0)

    dim = min(image_data.shape)

    if mask is not None and np.any(mask > 0):
        image_data = np.ma.MaskedArray(image_data, mask=mask > 0)
    
    cx,cy,e0,pa0,sma0_base = get_initial_params(image_data)
    # print(cx, cy, e0, pa0, sma0_base)
    # ---- sma0 retry list ----
    sma0_list = sorted(set(min(s, dim//2 - 2) for s in [3,5,10,20,sma0_base, sma0_base + 5, sma0_base + 10]))

    # ---- Edge noise for outer boundary ----
    edge = max(3, int(dim * 0.1))
    edge_mask = np.zeros(image_data.shape, dtype=bool)
    edge_mask[:edge, :] = True; edge_mask[-edge:, :] = True
    edge_mask[:, :edge] = True; edge_mask[:, -edge:] = True
    edge_pixels = image_data[edge_mask]
    if hasattr(edge_pixels, 'compressed'):
        edge_pixels = edge_pixels.compressed()
    from astropy.stats import sigma_clipped_stats
    _, bg_median, bg_std = sigma_clipped_stats(edge_pixels, sigma=3.0) if len(edge_pixels) > 10 else (0, 0.0, 1.0)
    intensity_threshold = bg_std * 1.0

    maxsma = sma_max or (dim / 2 * 1.35)

    # ---- Step 1: fixed center, free PA/eps, large maxsma ----
    # photutils aborts fit_image to an EMPTY list when the FIRST isophote's
    # gradient_rel_err exceeds maxgerr twice in a row (low central S/B galaxies,
    # KILOGAS_53 et al.). The retry ladder therefore tries every sma0 at the
    # strict gate first (current behaviour, unchanged), then once more at a
    # relaxed gate before giving up.
    iso_step1 = None
    maxsma_bounded = None
    for sma0, maxgerr in [(s, 0.5) for s in sma0_list] + [(s, 2.0) for s in sma0_list]:
        try:
            geometry = EllipseGeometry(
                x0=round(cx), y0=round(cy),
                sma=sma0, eps=e0, pa=pa0
            )
            ellipse = Ellipse(image_data, geometry=geometry)
            iso_step1 = ellipse.fit_image(
                fix_center=True, fix_pa=False, fix_eps=False,
                minsma=1, maxsma=maxsma, step=0.2, maxgerr=maxgerr
            )
            if iso_step1 is not None and len(iso_step1.sma) > 0:
                # Find outer boundary
                indices = np.where(iso_step1.intens < intensity_threshold)[0]
                out_idx = indices[0] if len(indices) > 0 else len(iso_step1.sma) - 1
                maxsma_bounded = iso_step1.sma[min(out_idx, len(iso_step1.sma) - 1)]
                eps_bounded = iso_step1.eps[min(out_idx, len(iso_step1.sma) - 1)]
                pa_bounded = iso_step1.pa[min(out_idx, len(iso_step1.sma) - 1)]
                break
        except Exception:
            continue
    
    if iso_step1 is None or len(iso_step1.sma) == 0:
        return None, None if auto_sky else None

    sky_value = bg_median
    if auto_sky:
        from photutils.aperture import EllipticalAperture
        mask_a = maxsma_bounded*3
        mask_b = maxsma_bounded*(1-eps_bounded)*3
        if np.max([mask_a, mask_b]) > 0.4*dim:
            mask_a = 0.4*dim
        aperture = EllipticalAperture((cx,cy), mask_a, mask_b, theta=np.deg2rad(pa_bounded+90))
        galmask = aperture.to_mask(method='center')
        galmask_bool = galmask.to_image(image_data.shape).astype(bool)
        if isinstance(image_data, np.ma.MaskedArray):
            combined_mask = image_data.mask | galmask_bool
        else:
            combined_mask = galmask_bool
        sky_image = np.ma.MaskedArray(np.asarray(image_data), mask=combined_mask)
        sky_value = sigma_clipped_stats(sky_image, sigma=3, maxiters=10)[1]
        

    # ---- Derive PA from Step 1 isophotes within outer boundary ----
    pas = np.array([iso.pa for iso in iso_step1
                    if iso.valid and iso.sma <= maxsma_bounded])
    if len(pas) > 0:
        pa_refined = np.arctan2(np.mean(np.sin(pas)), np.mean(np.cos(pas)))
    else:
        pa_refined = pa0

    # ---- Step 2: fixed center, fixed PA, free eps ----
    iso_best = None

    for sma0, maxgerr in [(s, 0.5) for s in sma0_list] + [(s, 2.0) for s in sma0_list]:
        # print("  Testing sma0:", sma0)
        try:
            geometry2 = EllipseGeometry(
                x0=int(round(cx)), y0=int(round(cy)),
                sma=sma0, eps=e0, pa=pa_refined
            )
            ellipse2 = Ellipse(image_data, geometry=geometry2)
            iso_best = ellipse2.fit_image(
                fix_center=True, fix_pa=True, fix_eps=False,
                minsma=1, maxsma=maxsma, step=0.1, maxgerr=maxgerr
            )

            if iso_best is not None and len(iso_best.sma) > 0:
                break
        except Exception:
            continue

    # print("Best isophote found:", iso_best.sma)
    # print("success")
    # An EMPTY IsophoteList (not just None) also means step 2 never got past
    # its first isophote — fall back to the step-1 result in that case too.
    if iso_best is None or len(iso_best) == 0:
        iso_best = iso_step1
    if auto_sky:
        return iso_best, sky_value
    else:
        return iso_best


def extract_profile(image_data, geometry, x_offset=0, y_offset=0, mask=None):
    """Extract 1D radial profile using pre-fitted isophote geometry.

    Args:
        image_data: 2D image array.
        geometry: List of (sma, eps, pa_deg, x0, y0) tuples.
        x_offset: Offset to subtract from isophote x-center.
        y_offset: Offset to subtract from isophote y-center.
        mask: 2D mask array (mask>0 = bad pixel).

    Returns:
        (sma_array, intensity_array) as numpy arrays.
    """
    if not HAS_PHOTUTILS:
        return np.array([]), np.array([])
    if mask is not None and mask.shape == image_data.shape:
        image_data = np.ma.array(image_data, mask=mask > 0)
    sma_arr, intensity_arr, intensity_err_arr = [], [], []
    for sma, eps, pa_deg, x0, y0 in geometry:
        if sma < 1:
            continue
        try:
            sample = EllipseSample(image_data, sma,
                                   x0=x0 - x_offset, y0=y0 - y_offset,
                                   eps=eps, position_angle=np.radians(pa_deg), integrmode=integrmode)
            s = sample.extract()
            if len(s) == 0:
                continue
            intensities = s[2]
            if len(intensities) > 0:
                med = np.mean(intensities)
                sma_arr.append(sma)
                intensity_arr.append(med)
                intensity_err_arr.append(np.std(intensities)/np.sqrt(len(intensities)))
        except Exception:
            continue
    return np.array(sma_arr), np.array(intensity_arr), np.array(intensity_err_arr)


def intensity_to_sb(intensity, zeropoint, pixscale):
    """Convert intensity to surface brightness (mag/arcsec²)."""
    with np.errstate(divide='ignore', invalid='ignore'):
        return -2.5 * np.log10(intensity / pixscale ** 2) + zeropoint


def render_sb_profile(ax_main, ax_resid, original_data, sigma_data, model_data,
                      param_file, components, fit_region,
                      comp_images=None, comp_types=None, mask=None, auto_sky=True, **kwargs):
    """Render 1D SB profile onto a pair of (main, residual) axes.

    Fits isophotes on the original data, extracts profiles for both data and
    model, converts to mag/arcsec², then draws scatter/line plots plus a
    log-scale inset and a Δμ residual panel.

    If photutils is unavailable or isophote fitting fails, a placeholder
    message is drawn instead.

    Args:
        ax_main: Matplotlib Axes for the main SB profile.
        ax_resid: Matplotlib Axes for the residual (Δμ) panel (sharex with ax_main).
        original_data: 2D original image array (cropped to fit region).
        model_data: 2D model image array (same shape as original_data).
        param_file: Path to GALFIT parameter file for zeropoint/plate scale.
        components: List of component dicts from parse_components (may be None).
        fit_region: (xmin, xmax, ymin, ymax) in 1-indexed pixels, or None.
    """
    if not HAS_PHOTUTILS:
        ax_main.text(0.5, 0.5, 'SB Profile unavailable (photutils not installed)',
                     ha='center', va='center', transform=ax_main.transAxes,
                     fontsize=11, color='gray')
        _style_resid_axes(ax_resid)
        return None

    if model_data is None:
        ax_main.text(0.5, 0.5, 'SB Profile unavailable (missing data)',
                     ha='center', va='center', transform=ax_main.transAxes,
                     fontsize=11, color='gray')
        _style_resid_axes(ax_resid)
        return None

    if param_file is not None:
        zeropoint, pltscale = parse_photometry_params(param_file)
    else:
        zeropoint = kwargs.get("zeropoint", 21.0)
        pltscale = kwargs.get("pixscale", 0.75)

    sma_max = min(original_data.shape) * 0.45
    sky_value = 0
    if auto_sky:
        isolist,sky_value = fit_data_isophotes(original_data,
                                  sma_max=sma_max, mask=mask, auto_sky=auto_sky)
    else:
        isolist = fit_data_isophotes(original_data,
                                  sma_max=sma_max, mask=mask, auto_sky=auto_sky)
    if isolist is None or len(isolist) == 0:
        ax_main.text(0.5, 0.5, 'SB Profile unavailable (isophote fitting failed)',
                     ha='center', va='center', transform=ax_main.transAxes,
                     fontsize=11, color='gray')
        _style_resid_axes(ax_resid)
        return None
    
    # sma_data = isolist.sma
    # intens_data = isolist.intens
    # int_err_data = getattr(isolist, 'int_err', np.zeros_like(intens_data))

    
    geometry = [(iso.sma, iso.eps, np.degrees(iso.pa), iso.x0, iso.y0)
                for iso in isolist if iso.valid]
    sma_data,intens_data,int_err_data = extract_profile(original_data, geometry, mask=mask)
    mu_data = intensity_to_sb(intens_data, zeropoint, pltscale)

    '''
    ### sigma map
    sigma_I = []

    varmap = sigma_data**2
    if mask is not None:
        varmap = np.ma.array(varmap, mask=mask > 0)
    for iso in isolist:
        if iso.sma<1:
            continue
        geom = iso.sample.geometry

        # Sample the variance map along the same ellipse
        var_sample = EllipseSample(
            varmap,
            sma=iso.sma,
            geometry=geom,
            integrmode=integrmode,
            sclip=iso.sample.sclip,
            n_clip=iso.sample.n_clip,
        )
        values = var_sample.extract()
        if len(values) == 0:
            continue    
        # values[2] contains sampled variance values
        var_values = values[2]
        n = len(var_values)
        if n > 0:
            sigma_mean = np.sqrt(np.sum(var_values)) / n
            sigma_I.append(sigma_mean)

    sigma_I = np.array(sigma_I)

    # Add sky uncertainty if known
    # sigma_sky_level is the uncertainty in the residual sky level per pixel
    sigma_total_I = np.sqrt(sigma_I**2 )#+ systematic error!!!

    int_err_data = sigma_total_I
    '''
    
    # Propagate intensity error to SB error: dmu = (2.5 / (ln10 * intens)) * int_err
    with np.errstate(divide='ignore', invalid='ignore'):
        muerr_data = (2.5 / (np.log(10) * intens_data)) * int_err_data
    valid = np.isfinite(mu_data) & (intens_data > 0) & np.isfinite(muerr_data)
    sma_data = sma_data[valid]
    mu_data = mu_data[valid]
    muerr_data = muerr_data[valid]

    # Model profile using same geometry
    geometry = [(iso.sma, iso.eps, np.degrees(iso.pa), iso.x0, iso.y0)
                for iso in isolist if iso.valid]
    sma_model, intens_model, _ = extract_profile(model_data, geometry, mask=mask)
    mu_model = intensity_to_sb(intens_model, zeropoint, pltscale)

    # Align data and model by sma (extract_profile may skip points, causing size mismatch)
    common_sma = np.intersect1d(np.round(sma_data, 4), np.round(sma_model, 4))
    data_idx = np.searchsorted(np.round(sma_data, 4), common_sma)
    model_idx = np.searchsorted(np.round(sma_model, 4), common_sma)
    intens_data_aligned = intens_data[data_idx]
    int_err_data_aligned = int_err_data[data_idx]
    intens_model_aligned = intens_model[model_idx]

    chisq = np.sum((intens_model_aligned - intens_data_aligned)**2 / int_err_data_aligned**2)
    n1d = len(common_sma)

    # Main SB panel
    # ax_main.scatter(sma_data, mu_data, s=8, facecolors='none',
                    # edgecolors='black', linewidths=0.4, zorder=5, label='Data')
    ax_main.errorbar(sma_data, mu_data, yerr=muerr_data, fmt='o', mfc='none',
                     mec='black', ecolor='black', markersize=3,
                     linewidth=0.4, zorder=5, label='Data')
    ax_main.plot(sma_model, mu_model, 'r--', linewidth=1.2,
                 zorder=4, label='Total Model')

    # Component profiles (image-based from GALFIT subcomps)
    if comp_images and comp_types:
        # Flux shares describe the LUMINOUS components only: the sky is a
        # background pedestal, not emitted light, and a NEGATIVE fitted sky
        # (input background slightly oversubtracted) would otherwise show as
        # a negative share and push the luminous shares' sum past 100%
        # (KILOGAS_27: disk 124% / sky -24%). The sky curve is still drawn,
        # labelled without a share, so the fitted sky level stays comparable
        # against the 'Sky Background' dashed line.
        lum_indices = [i for i, t in enumerate(comp_types) if t.lower() != 'sky']
        comp_fluxes = [np.nansum(comp_images[i]) for i in lum_indices]
        total_model_flux = np.sum(comp_fluxes)
        comp_fractions = {i: f / total_model_flux if total_model_flux > 0 else 0
                          for i, f in zip(lum_indices, comp_fluxes)}

        for i, (comp_img, comp_type) in enumerate(zip(comp_images, comp_types)):
            sma_c, intens_c, _ = extract_profile(comp_img, geometry, mask=mask)
            if len(sma_c) == 0:
                continue
            mu_c = intensity_to_sb(intens_c, zeropoint, pltscale)

            comp_entry = components[i] if (components and i < len(components)) else {}
            comp_name = comp_entry.get('name')
            color = comp_entry.get('color') or component_color(comp_name, i)
            name_prefix = f'{comp_name} ' if comp_name else ''
            if comp_type.lower() == 'sky':
                # GALFIT's fitted sky level (absolute, ADU/px) plus the
                # pedestal's total flux relative to the luminous light —
                # informative, but explicitly NOT a share of the light
                # partition (luminous shares must sum to 100%).
                sky_level = float(np.nanmedian(comp_img))
                sky_rel = (np.nansum(comp_img) / total_model_flux
                           if total_model_flux > 0 else 0.0)
                label = (f'{name_prefix}{comp_type} (level {sky_level:.3g}; '
                         f'pedestal flux {sky_rel:+.1%} of luminous light)')
            elif comp_type.lower() in ['sersic', 'sersic_f'] and components and i < len(components):
                n_val = components[i].get('n')
                label = f'{name_prefix}{comp_type.lower()}(n={n_val:.2f}) {comp_fractions[i]:.3f}' if n_val is not None else f'{name_prefix}{comp_type.lower()} {comp_fractions[i]:.3f}'
            else:
                label = f'{name_prefix}{comp_type} {comp_fractions[i]:.3f}'
            ax_main.plot(sma_c, mu_c, '-', color=color, linewidth=1.2,
                         zorder=3, label=label)
    if auto_sky:
        if sky_value > 0:
            mu_sky = intensity_to_sb(sky_value, zeropoint, pltscale)
        else:
            mu_sky = 0
        ax_main.axhline(mu_sky, linestyle='--', color='gray', alpha=0.9, label=f'Sky Background: {sky_value:.6f}')
        
    ax_main.set_xscale('log')
    ax_main.set_ylabel(r'Surface Brightness [mag arcsec$^{-2}$]', fontsize=11)
    ax_main.set_xlim(sma_data[sma_data > 0].min() * 0.8, sma_data.max() * 1.1)
    ax_main.set_ylim(mu_data.min() * 0.95, mu_data.max() * 1.05)
    ax_main.invert_yaxis()
    ax_main.legend(loc='lower left', fontsize=9,
                   frameon=True, fancybox=True, framealpha=0.7)
    ax_main.set_title('1D Surface Brightness Profile\nComponent label: type (n=sersic index) flux_fraction (of luminous model light, sky excluded)\nSky background: sigma-clipped background\n',
                      fontsize=10)
    ax_main.grid(True, which='both', alpha=0.1, linestyle='--')
    ax_main.tick_params(labelbottom=False)

    # Residual panel: Δμ = μ_data − μ_model
    if len(sma_model) > 2:
        from scipy.interpolate import interp1d
        common_min = max(sma_data.min(), sma_model.min())
        common_max = min(sma_data.max(), sma_model.max())
        cmask = (sma_data >= common_min) & (sma_data <= common_max)
        sma_common = sma_data[cmask]
        mu_data_c = mu_data[cmask]
        model_interp = interp1d(sma_model, mu_model,
                                kind='linear', bounds_error=False,
                                fill_value=np.nan)
        residual = mu_data_c - model_interp(sma_common)
        vresid = np.isfinite(residual)
        if np.any(vresid):
            ax_resid.axhline(0, color='gray', linewidth=0.8)
            # ax_resid.scatter(sma_common[vresid], residual[vresid],
            #                  s=8, facecolors='none',
            #                  edgecolors='black', linewidths=0.7)
            ax_resid.errorbar(sma_common[vresid], residual[vresid], yerr=muerr_data[cmask][vresid],
                              fmt='o', mfc='none', mec='black',
                              ecolor='black', markersize=3,
                              linewidth=0.4, zorder=5)
            # Mark out-of-range points (|Δμ| > 0.5) with red triangles
            out_hi = vresid & (residual > 0.5)
            out_lo = vresid & (residual < -0.5)
            if np.any(out_hi):
                ax_resid.scatter(sma_common[out_hi],
                                 np.full(np.sum(out_hi), 0.42),
                                 s=25, c='red', marker='v', zorder=5,
                                 clip_on=True)
            if np.any(out_lo):
                ax_resid.scatter(sma_common[out_lo],
                                 np.full(np.sum(out_lo), -0.42),
                                 s=25, c='red', marker='^', zorder=5,
                                 clip_on=True)
            ax_resid.set_ylim(0.5, -0.5)

    _style_resid_axes(ax_resid)

    statistics_1d = {"chisq1d": chisq, "n1d": n1d, "sky_value": sky_value}
    return isolist, statistics_1d


def render_isophote_panel(ax, image_data, isolist=None, mask=None,
                          norm_params=None):
    """Render isophote ellipses onto an existing axes (for embedding in comparison figure).

    Args:
        isolist: Pre-fitted IsophoteList from render_sb_profile.
        norm_params: Dict with vmin, vmax, asinh_a from render_asinh_panel.
                     If provided, render base image with the same stretch as panel 1.
    """
    if not HAS_PHOTUTILS:
        ax.text(0.5, 0.5, 'photutils not installed',
                ha='center', va='center', transform=ax.transAxes,
                fontsize=11, color='gray')
        return

    if isolist is None or len(isolist) == 0:
        ax.set_title('Isophote Ellipses', fontsize=11)
        return

    # Render base image with same stretch as panel 1
    if norm_params is not None:
        from astropy.visualization import simple_norm
        snorm = simple_norm(image_data, 'asinh',
                            vmin=norm_params["vmin"], vmax=norm_params["vmax"],
                            asinh_a=norm_params["asinh_a"])
        ax.imshow(image_data, origin='lower', cmap='Greys_r', norm=snorm)

    # Mask overlay (same style as first column)
    if mask is not None and np.any(mask > 0):
        mask_overlay = np.zeros((*mask.shape, 4))
        mask_overlay[mask > 0] = [0, 0, 0, 0.7]
        ax.imshow(mask_overlay, origin='lower')

    sma_values = np.array([iso.sma for iso in isolist if iso.valid])
    if len(sma_values) == 0:
        return
    norm = Normalize(vmin=sma_values.min(), vmax=sma_values.max())
    cmap = plt.cm.plasma

    for iso in isolist:
        if not iso.valid:
            continue
        width = 2.0 * iso.sma
        height = 2.0 * iso.sma * (1.0 - iso.eps)
        angle = np.degrees(iso.pa)
        color = cmap(norm(iso.sma))
        ell = EllipsePatch(xy=(iso.x0, iso.y0), width=width, height=height,
                           angle=angle, fill=False, edgecolor=color,
                           linewidth=0.6, alpha=0.85)
        ax.add_patch(ell)

    ax.set_title('Isophote Ellipses', fontsize=11)
    ax.tick_params(labelsize=9)


def _style_resid_axes(ax):
    """Apply shared styling to the residual axes."""
    ax.set_ylabel(r'$\Delta\mu$ (Data $-$ Model)', fontsize=11)
    ax.set_xlabel(r'Semi-major Axis [pixels]', fontsize=11)
    ax.grid(True, which='both', alpha=0.3, linestyle='--')
