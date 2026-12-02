# Component Addition Specification

## GALFIT component-type rules (must be strictly followed)
**Branch restriction (`restrict-disk-bulge-bar-agn`; Companion admitted per the 2026-12-01 expert directive)**: only Disk / Bulge / Bar / AGN (psf) / Companion (sersic or psf) / F1 / SingleSersic are addable on this branch — Lens, OuterDisk (a second Disk/envelope component) and edgedisk additions are forbidden (outside the solution space; see CLAUDE.md).
- To add a Disk, use component type `sersic` with **n = 1 fixed** (2026-11-17 expert alignment — the exponential disk is encoded as a Sérsic whose n is pinned at 1, rows `5) 1 0`; the legacy `expdisk` type is no longer used).
- To add a Bulge, use component type `sersic`.
- When the added Bulge has Re < 0.2 pixel, the type must be changed to `psf` (it has collapsed to a point source); when Re is in the 0.2–0.5 pixel border zone, you may create a competing `psf` variant for comparison — adopt the `psf` only if the residuals are clearly better, otherwise keep `sersic`; for Re > 0.5 px keep the `sersic` type.
- To add a Bar, use a `sersic` model with n = 0.5 [fixed].
- If the galaxy is an elliptical and a single component suffices, use a `sersic` model directly:
  - However, if a single-`sersic` fit returns an axis ratio q < 0.5, the elliptical classification must be revisited — a disk is implied, and where there is a disk, a bulge or further components should be considered.
- Azimuthal Fourier modes may only be attached to a Disk component, never to a Bulge or Bar. For a single-component model they may be attached to the (single) Sersic.

## Reference for setting initial component parameters

The following acquisition rules are common to all model types:
- x and y (centre position): read the pixel coordinates of the component's brightness peak directly from the image. When multiple components are concentric (e.g. bulge + disk), add a constraint that binds their initial x, y together to enforce concentricity. (No co-alignment of PA is required.)
- mag (integrated magnitude): for multi-component fits, set the initial value by adjusting from the existing Sérsic magnitude. Avoid initial values that are so far off that the fit fails:
  - a. Inter-component flux contrast is best described in three tiers: "Comparable",
  - b. "Faint" (about 1/3),
  - c. "Much fainter" (1–1.5 mag fainter).
- b/a (axis ratio): estimate visually. 1 = circular; the flatter, the closer to 0.
- PA (position angle): the angle of the major axis measured counterclockwise from the +Y axis (usually North). Estimate the initial value from the original image; for a Bar this initial value is especially important.
- When splitting a single component into two (e.g. replacing one Sérsic with Bulge + Disk):
  - Flux split: partition the measured total flux 3:7 or 4:6 and convert each share into a magnitude for the bulge and the disk.
  - Size split:
    - The bulge's initial R_e is typically 1/5 to 1/3 of the total photometric radius;
    - The disk's initial R_e must be larger than the single Sérsic's Re (the exact value follows the mid- and outer-range behaviour of the 1D surface-brightness residual profile: the Disk must be able to carry the flux in that region). The Disk's `4)` row IS R_e (px) — written verbatim, no conversion.
- If Bar signatures are visible in the residual map and the original image, consider adding a Bar component:
  - Initial Bar parameters:
    - n fixed at 0.5,
    - initial axis ratio b/a is **EVIDENCE-CONDITIONAL** (KILOGAS_11 retrospective: the 0.2–0.4 default seeded the thin-bar basin on an oval-bar galaxy and the whole run searched the wrong decomposition — the fat-bar basin q≈0.65 won by ΔBIC_eff 152 with a small pseudobulge instead of a big n≈7.6 bulge + thin bar): a linear/rectangular centre seeds **0.2–0.4**; a fat OVAL centre (measured q ≳ 0.5 on the HIGH-DR panel) seeds **the measured value (0.5–0.7)**; when the shape is ambiguous, hedge BOTH q variants as separate candidates (the same logic as the PA hedge),
    - PA initialised from the measured major-axis direction of the bar in the image,
    - size parameter R_e set between those of the bulge and the disk,
    - mag set following the flux-split tiers above,
  - When adding the Bar, also adjust the Disk's initial Re so that the overall budget remains sensible.
**Always base estimates and edits on the previous round's fitting results (a copy thereof) so that successive rounds improve incrementally — never restart from scratch.**

## Component parameter definitions
1. sersic — commonly used for BULGE / Bar

```
0) sersic                 #  Component type
1) <x>  <y>  1 1          #  Position x, y
3) <mag>       1          #  Integrated magnitude
4) <R_e>       1          #  R_e (effective radius) [pix]
5) <n>         1          #  Sersic index n (de Vaucouleurs n=4)
6) 0.0000      0          #  -----
7) 0.0000      0          #  -----
8) 0.0000      0          #  -----
9) <b/a>       1          #  Axis ratio (b/a)
10) <PA>       1          #  Position angle (PA) [deg]
Z) 0                      #  Skip this model? (yes=1, no=0)
```

---
1. sersic (n = 1 fixed) — used for DISK (2026-11-17 expert alignment)

```
0) sersic                 #  Component type
1) <x>  <y>  1 1          #  Position x, y
3) <mag>       1          #  Integrated magnitude
4) <R_e>       1          #  R_e (effective radius) [pix] — written verbatim, no conversion
5) 1           0          #  Sersic index n FIXED at 1 (the exponential disk profile)
6) 0.0000      0          #  -----
7) 0.0000      0          #  -----
8) 0.0000      0          #  -----
9) <b/a>       1          #  Axis ratio (b/a)
10) <PA>       1          #  Position angle (PA) [deg: Up=0, Left=90]
Z) 0                      #  Skip this model?
```

Key parameter: R_e (effective radius)
- The Disk is a Sérsic profile with n pinned at 1 — mathematically the same exponential disk the legacy `expdisk` type encoded, but parametrised by the effective radius directly: the `4)` row IS R_e (px). The half-light radius R_e relates to the exponential scale length as R_e ≈ 1.678·R_s; the VLM always declares effective radii, which are written verbatim.
- The n row MUST stay `5) 1 0` (n = 1, toggle fixed): the exponential profile is guaranteed by the FIXED n, never by a released n. Releasing/altering the Disk's n is forbidden at every stage.

Note (this workflow): the Disk's q and PA are **free** (`1`); oblique disk configurations are legal search directions (see the solution-space definition in CLAUDE.md). The n toggle stays `0`.

Note (SingleSersic start): the single-component start is named `singlesersic` (sersic, free n). The moment a second **central** component is added, the start must be converted to a `sersic` with n=1 fixed and renamed `disk` (`4)` row = the fitted Re, kept verbatim; the n row becomes `5) 1 0`) — bundled with the first add as its second primitive. **Exception**: `add(agn)` (psf point core) needs NO conversion — `{singlesersic, agn}` is the legal elliptical+point-core terminal state (the AGN is not a central component for the conversion rule).

---
1. psf — (commonly used for an AGN / a foreground star / an unresolved companion; the central point-source role of the main galaxy belongs **exclusively** to the AGN, admitted under the Bulge-Re-collapse rule or, on a SingleSersic-only model, the central-spike branch)

```
0) psf                    #  Component type
1) <x>  <y>  1 1          #  Position x, y
3) <mag>       1          #  Integrated magnitude
Z) 0                      #  Skip this model?
```

Key parameters: only the x, y position and the integrated magnitude; all shape parameters are fixed.
- x, y (centre position): must be extremely precise. Usually lock onto the brightest pixel of the image.
- mag (magnitude): if there is an obvious compact bright core (e.g. an AGN), estimate the point source's magnitude; a small-aperture photometry measurement is a reasonable initial value.


---
1. sky — used to model the background

```
0) sky
1) <sky>      1       # sky background       [ADU counts]
2) 0.000      0       # dsky/dx (sky gradient in x)
3) 0.000      0       # dsky/dy (sky gradient in y)
Z) 0                  #  Skip this model in output image?  (yes=1, no=0)
```
The <sky> value must reference the sky-background data shown on the 1D SB profile; before fitting, <sky> must be fixed to the sky-background value.

Note (this workflow; 2026-12-02 astronomer directive): the sky block (value **and fit toggle**) is the manually provided setting of the input feedme and is carried verbatim into every `_iter{n}.feedme` — a template toggle of 0 stays 0 (sky held fixed by GALFIT), a template toggle of 1 stays 1 (sky fitted by GALFIT); it is never backfilled from converged values and never freed or re-tuned by candidates (the sky is not a search dimension; forcing a toggle-1 template to 0 is a transcription error — see the solution-space definition in CLAUDE.md).

## Higher-order component parameters — used only when fitting higher-order structural features.
The parameters C0, B1, B2, F1, F2, etc. listed below are hidden from the user unless explicitly requested. These can be tagged on to the end of any previous component except, of course, the PSF and the sky — If a Fourier or Bending amplitude is set to 0 initially, GALFIT will reset it to a value of 0.01. To prevent GALFIT from doing so, one can set it to any other value.

```
- Bending modes
B1)  0.07      1       # Bending mode 1 (shear)
B2)  0.01      1       # Bending mode 2 (banana shape)
B3)  0.03      1       # Bending mode 3 (S-shape)

- Azimuthal fourier modes
F1)  0.07  30.1  1  1  # Az. Fourier mode 1, amplitude and phase angle (amplitude above the 0.02 threshold may be kept; no need to remove it)

- Traditional diskyness/boxyness parameter c
C0) 0.1         0      # traditional diskyness(-)/boxyness(+)
```

## How to set sensible constraints (best practice)

Constraints are the safety net that stops the optimiser from "running away", but a net woven too tight strangles legitimate exploration. The recommended pipeline strategy:

- Impose physically motivated soft bounds (hard bounds) via the `.cons` constraint file, drawing absolute intervals for the key parameters that are safe yet not cramped:
  - Centre coordinates (x, y): constrain within ±2 to ±5 pixels of the initial value (relax for heavily disturbed mergers). Never let the galaxy centre drift to the image edge.
  - Effective radius R_e: minimum 0.1 pixel (or half the PSF size), maximum 1/2 or 1/3 of the image side length, preventing the model from inflating without bound while trying to fit a flat background.
  - Sérsic index n: the parameter most prone to running away. For genuine galaxy structure, physically sensible n lies roughly in 0.1–8.0; enforce that range.
  - Axis ratio b/a: constrain to 0.05–1.0 so a low-SNR disk cannot be crushed into a physically meaningless infinitely thin line.

Note (this workflow): in the single-band beam flow these recommended bounds are not optional — the orchestrator writes them as the **mandatory default bound set** every round, merged into `iter{n}.cons`; see the solution-space definition in CLAUDE.md (which also fixes the Re floor at `max(0.1, 0.1 × PSF FWHM)` px and the Re cap at half the fit-region side).

```text
# Component/    parameter   constraint    Comment
# operation (see below)   range

  3_2_1_9        x          offset      # Hard constraint: Constrains the
  3_2_1_9        y          offset      # x,y parameter for components 3, 2,
                                        # 1, and 9 to have RELATIVE positions
                                        # defined by the initial parameter file.
```
