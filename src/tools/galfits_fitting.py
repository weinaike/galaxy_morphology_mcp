import os
os.environ['XLA_PYTHON_CLIENT_PREALLOCATE']='false'

from typing import Annotated, Optional, List
import ast
import glob
import numpy as np
from galfits import gsutils
from astropy.io import ascii
from astropy.io import fits
from astropy.wcs import WCS
from astropy.cosmology import Planck18 as cosmo
from pathlib import Path
import re
import subprocess

__all__ = ["ImageFitting", "PureSEDFitting", "ImageSEDFitting"]

ALL_BANDS = [
    "nircam_f115w", "nircam_f150w", "nircam_f200w",
    "nircam_f277w", "nircam_f356w", "nircam_f410m",
    "nircam_f444w",
    "sloan_r", "sloan_g", "sloan_u", "sloan_i", "sloan_z",
    "decam_u", "decam_g", "decam_r", "decam_i", "decam_z", "decam_y",
]
MAG_ZERO_POINTS = [
    28.96697568756239, 28.96697568756239, 28.96697568756239,
    27.461825709242483, 27.461825709242483, 27.461825709242483,
    27.461825709242483,
    22.5, 22.5, 22.5, 22.5, 22.5,
    22.5, 22.5, 22.5, 22.5, 22.5, 22.5,
]
BANDS_ZEROPOINTS = {band: zp for band, zp in zip (ALL_BANDS, MAG_ZERO_POINTS)}


def load_gs_model(config_lyric, workplace, prior_path = None,): 
    
    '''
    load galfits model from gssummary.
    '''

    Myfitter, targ, fs = gsutils.read_config_file(config = config_lyric
            , workplace=workplace, priorpath=prior_path, )

    summary_file = workplace + "/{0}.gssummary".format(targ)
    if os.path.isfile(summary_file):
        smfile = ascii.read(summary_file)

        ## fill value
        for loopx in range(len(smfile)):
            # TODO(FIXME?): skip nan values and names not existed in Myfitter.lmParameters
            name, best_value = smfile['pname'][loopx], smfile['best_value'][loopx]
            if np.isnan(best_value) or name not in Myfitter.lmParameters:
                continue
            Myfitter.lmParameters[name].value = best_value 

        Myfitter.loose_fix_pars()
        Myfitter.cal_model_image()
    
    return Myfitter, targ

def extract_redshift(config_lyric):
    """Extract the redshift value from the R3) line in a lyric config file."""
    pattern = re.compile(r'^R3\)\s*(-?\d+\.?\d*)', re.MULTILINE)
    with open(config_lyric, 'r', encoding='utf-8') as f:
        text = f.read()
    match = pattern.search(text)
    if not match:
        raise ValueError(f"R3) redshift not found in {config_lyric}")
    return float(match.group(1))

def extract_band_fits_pairs(config_lyric):
    pattern1 = re.compile(r'^I([a-z])1\)\s*(.+)', re.IGNORECASE)  # Match Ix1)
    pattern2 = re.compile(r'^I([a-z])2\)\s*(.+)', re.IGNORECASE)  # Match Ix2)

    config_dir = os.path.dirname(os.path.abspath(config_lyric))
    band_fits_pairs = {}
    temp = {}

    with open(config_lyric, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue

            match1 = pattern1.match(line)
            if match1:
                img_label = match1.group(1)  # a, b, c...
                fits_file = match1.group(2).strip()
                # Resolve relative paths against config file directory
                fits_path = fits_file.strip("[]").split(",")[0].strip()
                if not os.path.isabs(fits_path):
                    abs_path = os.path.normpath(os.path.join(config_dir, fits_path))
                    fits_file_resolved = fits_file.replace(fits_path, abs_path)
                else:
                    fits_file_resolved = fits_file
                temp[img_label] = {'1': fits_file_resolved}
                continue

            match2 = pattern2.match(line)
            if match2:
                img_label = match2.group(1)
                band = match2.group(2).strip()
                if img_label in temp:
                    temp[img_label]['2'] = band
                    band_fits_pairs[band] = (img_label, temp[img_label]['1'])

    return band_fits_pairs

def calculate_profile_fluxes(config_lyric, workplace, prior_path=None):
    '''
    Estimate fluxes of each component in each band using the best-fit model from galfits, which can be used as a reference for pure SED fitting. 

    config_lyric: str
        the path to the galfits config file (.lyric)
    workplace: str
        the path to the galfits workplace, where the gssummary file can be found.
    prior_path: str or None
        optional, the path to the prior file used in galfits fitting, which will be passed to load_gs_model function. 
    '''

    fluxes = {} # path: model_name/profile_name/band -> (flux, flux_error)
    Myfitter, _ = load_gs_model(config_lyric=config_lyric, workplace=workplace, prior_path=prior_path)
    bands = Myfitter.GSdata.allbands ## some sources lack some bands' images

    for model in Myfitter.model_list:
        if not hasattr(model, "subnames"):
            # skip AGNs and Stars
            continue
        fluxes[model.name] = {}
        for profile_name in model.subnames: # for each profile/component in current galaxy
            fluxes[model.name][profile_name] = {}
            for band in bands:
                img = Myfitter.GSdata.get_image(band)

                logNorm_key = f"logNorm_{profile_name}_{band}"
                logNorm = Myfitter.pardict[logNorm_key] if logNorm_key in Myfitter.pardict else -7.5
                logMass_key = f"logM_{profile_name}"
                logMass = Myfitter.pardict[logMass_key] if logMass_key in Myfitter.pardict else 9.0
                mag = img.magzp - 2.5*(logNorm + logMass)
                flux_mJy = 3631* 10**(-0.4*mag) * 1e3 ## mmJy = 1e-3 Jy

                fluxes[model.name][profile_name][band] = (flux_mJy, flux_mJy * 0.1)

    return fluxes

# SED pass-through P-block rows copied verbatim from the parent lyric into the
# pure-SED mock (structural rows 3-8 are NOT copied: the mock fits a fresh
# single component; rows 17-25 are reserved for other SFH types and stay absent).
SED_PASS_THROUGH_ROWS = (9, 10, 11, 12, 13, 14, 15, 16, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36)

def extract_parent_sed_rows(config_lyric_text: str, profile_name: str) -> dict:
    """Collect the SED pass-through rows of one component from the parent lyric.

    Returns a dict {row_index: value_text} with the raw value text (everything
    after `P<label>N)`), to be re-emitted verbatim under the mock's own label
    'a'. An unknown profile (or a parent without P blocks) yields {} so the
    generator falls back to its built-in defaults.
    """
    try:
        label = search_profile_label_by_name(config_lyric_text, profile_name)
    except ValueError:
        return {}
    pattern = re.compile(rf'^P{re.escape(label)}(\d+)\)\s*(.+)$', re.MULTILINE)
    rows = {int(m.group(1)): m.group(2).strip() for m in pattern.finditer(config_lyric_text)}
    return {idx: rows[idx] for idx in SED_PASS_THROUGH_ROWS if idx in rows}

# Pa27 semantic shift between GalfitS versions (verified 2026-11-12,
# KILOGAS_325 SED stage): the legacy comment "Pa27: 0=full SED" is stale.
# zezhong's galaxy.py maps 0 -> (1,0,0) "stellar only", and its
# fiducial_sed(button=2) never appends the stellar-only branch (the append is
# a TODO there), so cal_model_image returns an EMPTY zred_list and
# standard_display crashes on zred_list[0] (both sedfitter — pure-SED stage —
# and imagefitter_SED_allconst — joint image-SED stage share this path).
# Value 1 -> (0,1,0) is FLUX-IDENTICAL under zezhong (fc = fc_att +
# sed_mode[2]*fc_duste; index 2 is 0 for both values) and yields a non-empty
# f_subs. We therefore rewrite 0 -> 1 in every lyric we hand to GalfitS for
# SED work; values 2/3/'T'/'Z' pass through untouched. GalfitS itself cannot
# be patched here (upstream-maintained checkouts).
def _normalize_pa27_value(value_text: str) -> str:
    return "1" if value_text.strip() in ("0", "0.0") else value_text

def normalize_pa27_zezhong(lyric_text: str) -> str:
    """Rewrite every P-block Pa27 row from 0 (legacy 'full') to 1.

    Applied on OUR side at the two consumption points: the pure-SED mock
    write (value level) and the joint image-SED lyric handoff (text level).
    """
    return re.sub(r"^(P[a-z]27\)\s*)0(?:\.0*)?\s*$", r"\g<1>1", lyric_text, flags=re.MULTILINE)

# Rows the pure-SED mock fits FREELY (vary=1) in the original generator design.
# The image-stage lyric freezes every SED row (vary=0, anti-degeneracy), so a
# verbatim copy would leave the mock with ZERO free parameters and crash the
# optimizer — these rows get their vary flag forced back to 1 on copy.
MOCK_FREE_ROWS = {9, 11, 12, 14, 26}

def _apply_mock_vary(value_text: str, vary: int):
    """Re-flag the vary element of a copied 5-tuple row (nested lists included).

    Returns the re-serialized value text, or None when the text is not a
    parseable 5-tuple structure (bare words like 'bins'/'0', the Pa10 age list)
    or a band is degenerate (min == max on a freed row) — the caller then
    falls back to the built-in default.
    """
    try:
        parsed = ast.literal_eval(value_text)
    except (ValueError, SyntaxError):
        return None

    found = {"tuple": False}

    def walk(node):
        if isinstance(node, list) and len(node) == 5 and all(isinstance(v, (int, float)) for v in node):
            if vary and not node[1] < node[2]:
                raise ValueError("degenerate band on a freed row")
            found["tuple"] = True
            return list(node[:4]) + [vary]
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    try:
        result = walk(parsed)
    except ValueError:
        return None
    if not found["tuple"]:
        return None  # not a 5-tuple structure (bare word / Pa10 age list)
    return str(result)

def generate_pure_sed_fitting_lyric(*, profile_name, mock_profile_root, bands, band_fits_pairs, z_fit, ebv=0.1, parent_sed_rows=None):
    original_fits = band_fits_pairs[bands[0]][1].strip("[]").split(",")[0].strip() # can any of these bands be used ?
    header = fits.getheader(original_fits) 
    shape = fits.getdata(original_fits).shape 
    ra,dec = WCS(header).all_pix2world((shape[0]+1)/2, (shape[1]+1)/2, 1)

    with open(os.path.join(mock_profile_root, "pure_sed.lyric"), "w") as filp:
        filp.write("# This is a galfitS configuration file for galaxy "+str(profile_name)+"\n")
        filp.write("# The config file provide a galfitS setup to perform a single sersic SED fitting with multi-band images.\n")

        # Region information
        filp.write("# Region information\n")
        filp.write('R1) '+str(profile_name)+'\n')  # name of the target
        filp.write('R2) ['+str(ra)+','+str(dec)+']\n')  # sky coordinate of the target [RA, Dec]
        filp.write('R3) '+str(z_fit)+' \n\n') # redshift of the target
        imgatlas = []

        for band in bands:    
            imagel = band_fits_pairs[band][0]

            imgatlas.append(imagel)
            mockfile = os.path.join(mock_profile_root, f'{band}.fits') # mock path 

            filp.write('# Image '+imagel.upper()+' \n')
            filp.write('I'+imagel+'1)  [' + mockfile + ',0] \n') #sci image
            filp.write('I'+imagel+f'2)  {band}\n') # band name
            filp.write('I'+imagel+'3)  [' + mockfile + ',2] \n') # sigma image
            filp.write('I'+imagel+'4)  [' + mockfile + ',3]\n') #psf image
            filp.write('I'+imagel+'5)  1\n') # PSF fine sampling factor relative to data
            filp.write('I'+imagel+'6)  [Noimg,0]\n') #mask image
            filp.write('I'+imagel+'7)  cR\n') # unit of the image
            filp.write('I'+imagel+'8)  -1 \n') # size to make cutout image region for fitting, unit arcsec
            filp.write('I'+imagel+'9)  1 \n') # Conversion from image unit to flambda, -1 for default                 ## why ? for pure sed fitting, it must be specified as 1.
            filp.write('I'+imagel+f'10) {BANDS_ZEROPOINTS[band]}\n') # Magnitude photometric zeropoint                                 ## mag zp calculate
            filp.write('I'+imagel+'11) uniform\n') # sky model
            filp.write('I'+imagel+'12) [[0,-0.5,0.5,0.1,0]]\n') # sky parameter, (value, min, max, step)
            filp.write('I'+imagel+'13) 0\n') # allow relative shifting
            filp.write('I'+imagel+'14) [[0,-5,5,0.1,0],[0,-5,5,0.1,0]]\n') # [shiftx, shifty]
            filp.write('I'+imagel+'15) 1\n\n') # Use SED information

        age= round(cosmo.age(z_fit).value,2)-0.2 
        age_list = [0] + list(np.logspace(-1, np.log10(age), 5))


        filp.write("# Image atlas\n")
        filp.write("Aa1) 'all'\n") # name of the image atlas
        filp.write("Aa2) "+str(imgatlas)+"\n") # images in this atlas
        filp.write('Aa3) 0\n') # whether the images have same pixel size
        filp.write('Aa4) 0\n') # link relative shiftings
        filp.write('Aa5) []\n') # spectra
        filp.write('Aa6) []\n') # aperture size
        filp.write('Aa7) []\n\n') # references images
        
        filp.write("# Profile A\n")
        filp.write(f'Pa1) {profile_name}\n') # name of the component
        filp.write('Pa2) sersic\n') # profile type
        filp.write('Pa3) [0,-0.3,0.3,0.1,0]\n') # x-center [arcsec]
        filp.write('Pa4) [0,-0.3,0.3,0.1,0]\n') # y-center [arcsec]
        filp.write('Pa5) [0.2,0.1,1.7,0.1,0]\n') # effective radius [arcsec]
        filp.write('Pa6) [2,0.5,6,0.1,0]\n') # Sersic index
        filp.write('Pa7) [0,-90,90,1,0]\n') # position angle (PA) [degrees: Up=0, Left=90]
        filp.write('Pa8) [0.8,0.5,1,0.01,0]\n') # axis ratio (b/a) [0.1=round, 1=flat]

        # SED pass-through rows: the parent lyric's values win (copied verbatim,
        # including Pa33-36), built-in defaults only for rows the parent lacks.
        parent_sed_rows = parent_sed_rows or {}
        sed_defaults = {
            9: '[[-2,-8,0,0.1,1],[-2,-8,0,0.1,1],[-2,-8,0,0.1,1],[-2,-8,0,0.1,1],[-2,-8,0,0.1,1]]', # contemporary log star formation fraction
            10: f'[{round(age_list[0],2)}, {round(age_list[1],2)}, {round(age_list[2], 2)}, {round(age_list[3],2)}, {round(age_list[4],2)}, {round(age_list[5],2)}]', # burst stellar age [Gyr]
            11: '[[0.001,0.001,0.04,0.001,1]]', # metallicity [Z=0.02=Solar]
            12: '[[0.7,0,5.1,0.1,1]]', # Av dust extinction [mag]
            13: '[100,40,200,1,0]', # stellar velocity dispersion
            14: '[9,6,12,0.1,1]', # log stellar mass
            15: 'bins', # star formation history type: burst/conti
            16: '[-2,-4,-2,0.1,0]', # logU nebular ionization parameter
            26: '[3,0,5,0.1,1]', # amplitude of the 2175A bump on extinction curve
            27: '0', # SED model, 0: full; 1: stellar only; 2: nebular only; 3: dust only
            28: '[8.14,4.5,10,0.1,0]', # log dust mass
            29: '[1.0, 0.1, 50, 0.1, 0]', # Umin, minimum radiation field
            30: '[1.0, 0.47, 7.32, 0.1, 0]', # qPAH, mass fraction of PAH
            31: '[1.0, 1.0, 3.0, 0.1, 0]', # alpha, powerlaw slope of U
            32: '[0.1, 0, 1.0, 0.1, 0]', # gamma, fraction illuminated by star forming region
            33: '[[0.004,0.0001,0.04,0.001,0]]', # nebular metallicity (Zneb)
            34: '[0.3,0,4,1,0]', # dust2, diffuse dust optical depth
            35: '[1,0,2,0.3,0]', # dust_ratio, extra extinction towards young stars
            36: '[-0.7,-1,0.4,0.1,0]', # dust_index, power-law slope of Calzetti-like attenuation
        }
        for idx in SED_PASS_THROUGH_ROWS:
            value = parent_sed_rows.get(idx, sed_defaults[idx])
            if idx in MOCK_FREE_ROWS and idx in parent_sed_rows:
                # keep the parent's init/min/max/step but restore the mock's
                # free-vary design (the image stage freezes these rows)
                value = _apply_mock_vary(value, vary=1) or sed_defaults[idx]
            if idx == 27:
                # legacy '0 = full' is a display-crashing stellar-only mode
                # under the zezhong mapping — see the PA27 note above
                value = _normalize_pa27_value(value)
            filp.write(f'Pa{idx}) {value}\n')
        filp.write('\n')

        # Galaixes
        filp.write("# Galaxy A\n")
        filp.write('Ga1) mygal\n') # name of the galaxy
        filp.write("Ga2) ['a']\n") # profile component
        filp.write('Ga3) ['+str(z_fit)+',0.01,12.0,0.01,0]\n') # galaxy redshift
        filp.write(f'Ga4) {ebv}\n') # the EB-V of Galactic dust reddening 
        filp.write('Ga5) [1.0,0.5,2,0.05,0]\n') # normalization of spectrum when images+spec fitting
        filp.write('Ga6) []\n') # narrow lines in nebular
        filp.write('Ga7) 1\n\n') # number of components for narrow lines

def generate_mock_files_for_pure_sed(
    fluxes, mock_root, z_fit, band_fits_pairs, config_lyric_text=None
):
    os.makedirs(mock_root, exist_ok=True)
    for galaxy_name in fluxes.keys():
        os.makedirs(os.path.join(mock_root, galaxy_name), exist_ok=True)
        for profile_name in fluxes[galaxy_name].keys():
            mock_profile_root = os.path.join(mock_root, galaxy_name, profile_name)
            os.makedirs(mock_profile_root, exist_ok=True)

            # creates a fits file for each band
            for band, (flux, flux_err) in fluxes[galaxy_name][profile_name].items():
                output_fits = os.path.join(mock_profile_root, band + ".fits")
                gsutils.photometry_to_img(flux, flux_err, z_fit, output_fits, band, unit='mJy')

            # carries the component's SED pass-through rows (incl. Pa33-36)
            # from the parent lyric into the pure-SED mock
            parent_sed_rows = (
                extract_parent_sed_rows(config_lyric_text, profile_name)
                if config_lyric_text else None
            )

            # creates a pure_sed.lyric file for current profile/component
            generate_pure_sed_fitting_lyric(
                profile_name=profile_name,
                mock_profile_root=mock_profile_root,
                bands=list(fluxes[galaxy_name][profile_name].keys()),
                band_fits_pairs=band_fits_pairs,
                z_fit=z_fit,
                parent_sed_rows=parent_sed_rows
            )
        
def guess_mass(
    config_lyric: Annotated[str, "Path to the galfits config file (.lyric)"], 
    workplace: Annotated[str, "Path to the galfits workplace where gssummary can be found"],
    mock_root: Annotated[str, "Path to the mock root directory. It uses the default directory structure if None"] = None
) -> Annotated[dict, "A dict containing the status and content of the mass estimation result. The status can be 'success' or 'error', and the content provides detailed information about the result or error message."]:
    """
    Estimate the fluxes of each component in each band using the model from galfits, and then generate mock files for pure SED fitting. The generated mock files include a pure_sed.lyric file for each profile/component, and a fits file for each band. The pure_sed.lyric file provides the galfitS setup for pure SED fitting, and the fits files provide the input images for fitting. The generated mock files can be used to perform pure SED fitting for each component in each galaxy, and the fitting results can be synced back to the original lyric file using the update_lyric_with_gssummary function.
    """

    try:
        # Each item in band_fits_pairs follows the pattern:
        #     band_name: (<image_label such as 'a', 'b', ...>, <the image fits file>)
        band_fits_pairs = extract_band_fits_pairs(config_lyric)

        z_fit = extract_redshift(config_lyric)

        fluxes = calculate_profile_fluxes(config_lyric=config_lyric, workplace=workplace)

        if mock_root is None:
            mock_root = Path(os.path.dirname(config_lyric)) / f"{Path(config_lyric).stem}_mock"
            mock_root = str(mock_root)
        mock_root = mock_root + "/" if not mock_root.endswith("/") else mock_root

        with open(config_lyric, encoding="utf-8") as f:
            config_lyric_text = f.read()

        generate_mock_files_for_pure_sed(fluxes=fluxes, mock_root=mock_root, z_fit=z_fit, band_fits_pairs=band_fits_pairs, config_lyric_text=config_lyric_text)

        return {
            "status": "success",
            "message": f"Successfully generated mock files for pure SED fitting at {mock_root}. You can run run_pure_sed_fitting function to perform the fitting, and then use update_lyric_with_gssummary function to sync the fitting results back to the original lyric file."
        }
    except ValueError as e:
        return {
            "status": "error",
            "message": f"Failed to generate mock files for pure SED fitting: {str(e)}"
        }

def do_pure_sed_fitting(
    mock_root: Annotated[str, "Path to the mock root directory."], 
    args: Annotated[Optional[str|List[str]], "Additional command line arguments for galfitS fitting. It can be a single string or a list of strings."] = None
) -> Annotated[List[dict], "Each dict contains the status and content of the fitting result for each profile in each galaxy. The status can be 'success' or 'failed', and the content provides detailed information about the fitting result or error message."]:
    results = [] 
    args = args or []
    if isinstance(args, str):
        args = [args]
    mock_root = Path(mock_root) if not isinstance(mock_root, Path) else mock_root
    for galaxy_name in [d.name for d in mock_root.iterdir() if d.is_dir()]:
        mock_galaxy_root = mock_root / galaxy_name
        for profile_name in [d.name for d in mock_galaxy_root.iterdir() if d.is_dir()]:
            lyric_file = os.path.join(mock_root, galaxy_name, profile_name, "pure_sed.lyric")
            cmd_working_dir = os.path.join(mock_root, galaxy_name, profile_name)
            workplace = os.path.join(cmd_working_dir, "result")

            r = ImageFitting(lyric_file, workplace, args)
            results.append(r)

    return results            

def ImageFitting(
    lyric_file: Annotated[str, "Path to the galfits config file (.lyric)"], 
    workplace: Annotated[str, "Path to the galfits workplace where gssummary can be found"],
    args: Annotated[Optional[str|List[str]], "Additional command line arguments for galfits fitting. It can be a single string or a list of strings."] = None
) -> Annotated[dict, "A dict containing the status and content of the galfits fitting result. The status can be 'success' or 'error', and the content provides detailed information about the result or error message."]:
    args = args or []
    if isinstance(args, str):
        args = [args]
    command = ["python", "-m", "galfits.galfitS", "--config", f'{lyric_file}', '--workplace', f'{workplace}'] + args
    try:
        cpi = subprocess.run(
            command,
            cwd=os.path.dirname(lyric_file),
            capture_output=True,
            text=True,
            check=True,
            timeout=1800,  # 30 minute timeout
        )
        return {
            "status": "success",
            "message": f"run galfits successfully for {lyric_file}"
        }
    except subprocess.CalledProcessError as e:
        return {
            "status": "error",
            "message": f"run galfits failed for {lyric_file}: {e.stderr}"
        }
    except TimeoutError as e:
        return {
            "status": "error",
            "message": f"run galfits timedout: {e}"
        }    
    except Exception as e:
        return {
            "status": "error",
            "message": f"run galfit failed: {str(e)}"
        }    

ImageSEDFitting = ImageFitting

# Required gssummary parameters, built per profile. The f_cont bin count N
# is NOT fixed at 5: it follows the lyric's own Px9 row (the root-authored
# parameterization is inherited verbatim by the transcriber, so a 7-bin
# corpus yields f_cont_bin1..7 here).
def required_parameters(profile_name: str, n_bins: int) -> set:
    params = {f"{profile_name}_f_cont_bin{i}" for i in range(1, n_bins + 1)}
    params |= {
        f"{profile_name}_Av_value",
        f"logM_{profile_name}",
        f"{profile_name}_Z_value",
    }
    return params

# Precompile regex patterns for better performance (compile once).
# Whitespace handling: lists may contain spaces after commas (e.g.
# "[9.0, 6, 12, 0.1, 0]"). To preserve any existing whitespace on output, the
# separator-and-value portion that must be carried over verbatim is captured as
# a single group (the ",min,max,step," run including all internal whitespace).
# Only the init value (group 2 / even groups) and the vary flag (last value per
# bin) are replaced; everything else is re-emitted untouched.
def _px9_pattern(label: str, n_bins: int) -> str:
    """Build the Px9 row regex for an arbitrary number of f_cont bins.

    Group layout mirrors the historical 5-bin pattern exactly: group 1 is
    the ``Px9) [[`` head; per bin, an init group, a separator group (the
    ``,min,max,step,`` run incl. all internal whitespace) and a vary-flag
    group; bins are joined by a ``], [`` separator group; the last bin is
    closed by the ``]]`` tail group. For n_bins=5 the emitted string is
    identical to the former hardcoded PATTERNS['Px9'] entry.
    """
    head = rf"(P{label}9\)\s*\[\[)"
    tup = (r"(-?\d+\.?\d*)"
           r"(,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*)"
           r"(-?\d+\.?\d*)")
    sep = r"(\]\s*,\s*\[)"
    tail = r"(\]\])"
    return head + sep.join([tup] * n_bins) + tail

PATTERNS = {
    "Px11": r"(P{label}11\)\s*\[\[)(-?\d+\.?\d*)(,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*)(-?\d+\.?\d*)(\]\])",
    "Px12": r"(P{label}12\)\s*\[\[)(-?\d+\.?\d*)(,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*)(-?\d+\.?\d*)(\]\])",
    "Px14": r"(P{label}14\)\s*\[)(-?\d+\.?\d*)(,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*-?\d+\.?\d*,\s*)(-?\d+\.?\d*)(\])",
}


def parse_gssummary(gssummary_file: str, profile_name: str, n_bins: int = 5) -> dict:
    """Parse gssummary file or raw text content and extract required parameters.

    Args:
        gssummary_file: Path to the .gssummary file OR raw text content.
        profile_name: Component/profile name the keys are prefixed with.
        n_bins: Number of f_cont bins the lyric declared (GalfitS writes
            ``f_cont_bin1..binN`` per declared bin; the count follows the
            lyric's own Px9 row, not a fixed 5).

    Returns:
        Dictionary containing parsed parameter key-value pairs.

    Raises:
        ValueError: If required parameters are missing or values are invalid numbers.
    """
    results = {}
    required = required_parameters(profile_name, n_bins)

    # Read content from file or use input directly as text
    if os.path.isfile(gssummary_file):
        with open(gssummary_file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = gssummary_file

    for line in text.splitlines():
        line = line.strip()
        # Skip empty lines and comment lines
        if not line or line.startswith("#"):
            continue

        # Safe split to avoid crashes from malformed lines
        parts = line.split(maxsplit=2)
        if len(parts) < 2:
            continue

        pname, best_value = parts[0], parts[1]
        if pname in required:
            try:
                results[pname] = float(best_value)
            except (ValueError, TypeError):
                raise ValueError(f"Invalid numeric value for parameter {pname}: {best_value}")

    # Check for missing required parameters
    missing_params = required - results.keys()
    if missing_params:
        raise ValueError(f"Missing required parameters in gssummary: {sorted(missing_params)}")

    return results

def search_profile_label_by_name(text: str, profile_name: str):
    pattern = re.compile(
        rf'^P([a-z])1\)\s*{re.escape(profile_name)}\b',
        re.MULTILINE
    )
    label_match = pattern.search(text)
    if not label_match:
        raise ValueError(f"profile: {profile_name} not found!")
    
    label = label_match.group(1)  
    return label

def _count_f_cont_bins(lyric_text: str, label: str) -> int:
    """Number of f_cont 5-tuples in the ``P{label}9`` row of a lyric text.

    The lyric is the authoritative parameterization (the mock generator
    copies the row verbatim, so the gssummary's bin count matches it).
    Falls back to the historical default of 5 when the row is missing or
    unparseable.
    """
    m = re.search(rf"^P{re.escape(label)}9\)\s*(\[.*\])\s*$",
                  lyric_text, re.MULTILINE)
    if m:
        try:
            row = ast.literal_eval(m.group(1))
            if isinstance(row, list) and row:
                return len(row)
        except (ValueError, SyntaxError):
            pass
    return 5

def replace_Px9(label: str, text: str, values: list) -> str:
    """Replace the init values in the Px9 pattern block (arbitrary N bins).

    Group layout (see _px9_pattern): group 1 = head; per bin i (1-based),
    init = group 4*i - 2, separator = group 4*i - 1, vary = group 4*i;
    the join after bin i (i < N) and the ``]]`` tail (i = N) are both
    group 4*i + 1. Only the init values are replaced (from ``values``) and
    every vary flag is forced to 1; the ``,min,max,step,`` separators are
    re-emitted verbatim (whitespace preserved).

    Args:
        text: Original lyric file content.
        values: List of N float values (N = the row's f_cont bin count).

    Returns:
        Modified text with updated Px9 values.
    """
    n = len(values)
    parts = [r"\g<1>"]
    for i, v in enumerate(values, start=1):
        parts.append(f"{v}\\g<{4 * i - 1}>1")
        parts.append(rf"\g<{4 * i + 1}>")
    replacement = "".join(parts)
    return re.compile(_px9_pattern(label, n)).sub(replacement, text)


def replace_single_value(pattern_key: str, label: str, text: str, value: float) -> str:
    """Unified function to replace single numeric values (eliminates code duplication).

    Handles Px11, Px12, Px14 patterns.
    """
    return re.compile(PATTERNS[pattern_key].format(label=label)).sub(rf"\g<1>{value}\g<3>1\g<5>", text)


def update_lyric_with_gssummaries(
    lyric_file: Annotated[str, "Path to the lyric configuration file"],
    mock_root: Annotated[str, "Path to the mock root directory. It will search the default directory structure if None"] = None,
    new_lyric_file: Annotated[str, "Path to save the updated lyric file. If None, it will overwrite the original lyric file."] = None
) -> dict:
    """Assign fitted values from gssummary into the lyric configuration file.

    The default directory structure is as follows:

    |
    +---- <your_config>.lyric
    |
    +---- <your_config>_mock/
                |
                +---- <galaxy1>/
                |         |
                |         +---- <component1>/
                |         |          |
                |         |          +---- <XXXX>.fits
                |         |          |
                |         |          +---- pure_sed.lyric
                |         |          |
                |         |          +---- result/
                |         |                  |
                |         |                  +---- <component1>.constrain
                |         |                  |
                |         |                  +---- <component1>.gssummary
                |         |                  |
                |         |                  +---- <component1>.params
                |         |                  |
                |         |                  +---- <component1>SED_model.png
                |         |
                |         +---- <next component...>/
                |         |
                |
                |
                +---- <next galaxy>/
                |

    Args:
        lyric_file: Path to the original lyric file. 
        mock_root: Path to the mock root directory.
        new_lyric_file: Path to save the updated lyric file. If None, the original lyric file will be overwritten.

    Returns:
        Dictionary with status and message:
        - status: "success" or "error"
        - content: Detailed result or error message
    """
    try:
        with open(lyric_file, encoding="utf-8") as f:
            lyric_content = f.read()

        if mock_root is None:
            mock_root = Path(os.path.dirname(lyric_file)) / f"{Path(lyric_file).stem}_mock"
            mock_root = str(mock_root)
        mock_root = mock_root + "/" if not mock_root.endswith("/") else mock_root

        gssummary_files = glob.glob(f"{mock_root}**/*.gssummary", recursive=True)
        for gssummary_file in gssummary_files:
            profile_name = Path(os.path.basename(gssummary_file)).stem
            label = search_profile_label_by_name(lyric_content, profile_name)
            # N = the f_cont bin count declared by THIS component's Px9 row
            # (the lyric is the authoritative parameterization — a root with
            # a custom 7-bin grid stays 7-bin; Px10, the age-bin edges, is
            # never rewritten by the back-fill, it passes through verbatim).
            n_bins = _count_f_cont_bins(lyric_content, label)
            summary_data = parse_gssummary(gssummary_file, profile_name,
                                           n_bins=n_bins)

            # Apply all value replacements
            bin_values = [summary_data[f"{profile_name}_f_cont_bin{i}"]
                          for i in range(1, n_bins + 1)]
            lyric_content = replace_Px9(label, lyric_content, bin_values)
            lyric_content = replace_single_value("Px12", label, lyric_content, summary_data[f"{profile_name}_Av_value"])
            lyric_content = replace_single_value("Px14", label, lyric_content, summary_data[f"logM_{profile_name}"])
            lyric_content = replace_single_value("Px11", label, lyric_content, summary_data[f"{profile_name}_Z_value"])

        # Force Ix15) to 1 for all bands (Ia15, Ib15, Ic15, ...) to enable SED usage
        lyric_content = re.sub(r'(I[a-z]15\)\s*)\d+', r'\g<1>1', lyric_content)

        # Write updated content back to file
        new_lyric_file = new_lyric_file if new_lyric_file else lyric_file
        with open(new_lyric_file, "w", encoding="utf-8") as f:
            f.write(lyric_content)

        return {
            "status": "success",
            "message": f"Successfully assigned gssummary values to {new_lyric_file}."
        }

    except Exception as e:
        return {
            "status": "error",
            "message": f"Failed to assign gssummary values: {str(e)}"
        }

def PureSEDFitting(lyric_file, workplace, new_lyric_file, mock_root=None, args=[]):
    if mock_root is None:            
        mock_root = Path(os.path.dirname(lyric_file)) / f"{Path(lyric_file).stem}_mock"
        mock_root = str(mock_root)
    result = guess_mass(config_lyric=lyric_file, workplace=workplace, mock_root=mock_root)
    if result["status"] != "success":
        return result

    results = do_pure_sed_fitting(mock_root=mock_root, args=args)
    failed_results = [result for result in results if result["status"] != "success"]
    if len(failed_results) != 0:
        return {"status": "failed", "message": "\n".join([r["message"] for r in failed_results])}

    result = update_lyric_with_gssummaries(lyric_file, mock_root, new_lyric_file)
    if result["status"] != "success":
        return result

    # The joint image-SED stage consumes this lyric next; its
    # imagefitter_SED_allconst display path has the same empty-zred_list
    # crash on Pa27=0 (see the PA27 note above), so normalize the handoff.
    with open(new_lyric_file, encoding="utf-8") as f:
        joint_lyric_text = f.read()
    with open(new_lyric_file, "w", encoding="utf-8") as f:
        f.write(normalize_pa27_zezhong(joint_lyric_text))

    return {"status": "success", "message": "pure sed fitting success"}

if __name__ == '__main__':

    lyric_file = "/home/jiangbo/GALFITS_examples_2/10766/obj10766.lyric"
    workplace =  "/home/jiangbo/GALFITS_examples_2/10766/output/20260616_130333_obj10766_iter3"
    new_lyric_file = "/tmp/updated2.lyric"
    args = ["--fit_method", "ES"]
    result = PureSEDFitting(lyric_file=lyric_file, workplace=workplace, new_lyric_file=new_lyric_file, mock_root=None, args=args)
    print(result)

    # result = ImageSEDFitting(lyric_file=new_lyric_file, workplace=workplace + "_2", args=args)
    # print(result)

