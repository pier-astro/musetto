"""HTCondor-only preparation and creation of the first dedicated SKY model.

Default: freeze verified inputs/SOF/config. --execute: run muse_create_sky once.
Diagnostics describe input/model properties; they are not scientific acceptance.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import time

import numpy as np
from astropy.io import fits

PARAMETERS = {"fraction": 0.75, "ignore": 0.05, "lambdamin": 4750.,
              "lambdamax": 9350., "lambdaref": 7000.}
CATEGORIES = ["EXTINCT_TABLE", "STD_RESPONSE", "LSF_PROFILE", "SKY_LINES"]


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def same_line_catalogue(archived, installed):
    """Compare scientific table contents/units, allowing different provenance headers."""
    with fits.open(archived) as a, fits.open(installed) as b:
        left = [h for h in a if isinstance(h, fits.BinTableHDU)]
        right = [h for h in b if isinstance(h, fits.BinTableHDU)]
        if [h.name for h in left] != [h.name for h in right]:
            return False
        for x, y in zip(left, right):
            if x.columns.names != y.columns.names or len(x.data) != len(y.data):
                return False
            for column in x.columns:
                if column.unit != y.columns[column.name].unit:
                    return False
                u, v = x.data[column.name], y.data[column.name]
                equal = np.array_equal(u, v, equal_nan=True) if u.dtype.kind in "fc" else np.array_equal(u, v)
                if not equal:
                    return False
    return True


def prepare(args):
    dataset, pilot, run = args.dataset.resolve(), args.pilot.resolve(), args.run.resolve()
    if run.exists():
        raise FileExistsError(f"Refusing to replace {run}")
    if shutil.disk_usage(run.parent).free < 50 * 1024**3:
        raise OSError("Require 50 GiB free for this scoped stage")
    manifest = json.loads((dataset / "metadata/server-manifest.json").read_text())
    if manifest["ob_id"] != 4246996:
        raise ValueError("This first model is restricted to OB 4246996")
    acquired = json.loads((dataset / "metadata/server-manifest.downloads.json").read_text())
    completed = json.loads((pilot / "execution.json").read_text())
    if completed["status"] != "pilot_complete_review_pending":
        raise ValueError("Expected completed scibasic pilot")
    parent_plan = json.loads((pilot / "plan.json").read_text())
    exposure = next(e for e in parent_plan["exposures"] if e["role"] == "SKY")
    qa = json.loads((Path(exposure["directory"]) / "qa.json").read_text())
    # Gather the flux calibration, line atlas and preprocessed SKY pixel tables.
    inputs = []
    for category in CATEGORIES:
        entries = [e for e in manifest["files"] if e["category"] == category]
        if len(entries) != 1:
            raise ValueError(f"Expected one {category}")
        e = entries[0]
        path = (dataset / e["path"]).resolve()
        if not path.is_relative_to(dataset):
            raise ValueError("Calibration outside dataset")
        inputs.append({"path": str(path), "category": category,
                       "expected_bytes": e["size_bytes"], "expected_sha256": acquired[e["path"]]["sha256"]})
    source = Path(exposure["directory"]) / "products"
    for item in qa["pixel_tables"]:
        inputs.append({"path": str(source / item["file"]), "category": "PIXTABLE_SKY",
                       "expected_bytes": item["size_bytes"]})
    if len([i for i in inputs if i["category"] == "PIXTABLE_SKY"]) != 24:
        raise ValueError("Need all 24 SKY pixel tables")
    for item in inputs:
        path = Path(item["path"])
        if path.stat().st_size != item["expected_bytes"]:
            raise ValueError(f"Size changed: {path}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if "expected_sha256" in item and digest != item["expected_sha256"]:
            raise ValueError(f"Acquisition hash mismatch: {path}")
        with fits.open(path, memmap=True) as f:
            f.verify("exception")
            if f[0].header.get("ESO PRO CATG") != item["category"]:
                raise ValueError(f"Wrong product category: {path}")
            item["pipeline"] = f[0].header.get("ESO PRO REC1 PIPE ID")
        item.update(sha256=digest, mtime_ns=path.stat().st_mtime_ns)
    atlas = next(Path(e["path"]) for e in inputs if e["category"] == "SKY_LINES")
    if not same_line_catalogue(atlas, args.static_lines):
        raise ValueError("Extended archived SKY_LINES differs from installed static atlas; review before use")
    run.mkdir()
    help_text = subprocess.run([args.esorex, "--man-page", "muse_create_sky"], cwd=run,
                               check=True, capture_output=True, text=True).stdout
    if "muse_create_sky -- version 2.11.6" not in help_text:
        raise ValueError("Expected MUSE 2.11.6")
    (run / "recipe-help.txt").write_text(help_text)
    config = run / "create-sky.rc"
    subprocess.run([args.esorex, f"--create-config={config}", "muse_create_sky"], cwd=run,
                   check=True, capture_output=True)
    sof = run / "input.sof"
    sof.write_text("".join(f"{e['path']} {e['category']}\n" for e in inputs))
    plan = {"status": "preflight_passed", "esorex": args.esorex, "inputs": inputs,
            "parameters": PARAMETERS, "threads": 8, "configuration": str(config),
            "config_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
            "sof_sha256": hashlib.sha256(sof.read_bytes()).hexdigest(),
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "archived_atlas_matches_installed_scientific_contents": True,
            "notes": ["Keep original archived SKY_LINES; extended association flag is preserved",
                      "No collision catalogue/warning flood; only strongest observed features summarized",
                      "STD_TELLURIC omitted for SKY model as in installed ESO sky task",
                      "Normal isolated residuals are not an automatic failure; scientific adequacy requires context"]}
    save(run / "plan.json", plan)
    print("SKY_MODEL_PREFLIGHT_PASSED", flush=True)


def spatial_metrics(image, mask):
    if image.shape != mask.shape:
        raise ValueError("Incompatible SKY image/mask shapes")
    valid = np.isfinite(image)
    selected = valid & (mask > 0)
    if not selected.any():
        raise ValueError("No valid selected SKY image area or incompatible mask")
    background = float(np.median(image[valid]))
    scatter = float(1.4826 * np.median(np.abs(image[valid] - background)))
    # Independent of the pipeline's fixed quantile selection. Descriptive
    # robust contrast, not a calibrated Gaussian detection significance.
    bright = valid & (image > background + 5 * scatter) if scatter > 0 else np.zeros_like(valid)
    metrics = {"valid_pixels": int(valid.sum()), "selected_pixels": int(selected.sum()),
               "selected_fraction_of_valid": float(selected.sum() / valid.sum()),
               "image_median": background, "image_robust_sigma": scatter,
               "bright_contrast_pixels": int(bright.sum()),
               "bright_contrast_pixels_selected": int((bright & selected).sum()),
               "bright_contrast_is_not_a_contamination_verdict": True}
    for name, first, second in [("left_right", np.indices(image.shape)[1] < image.shape[1] // 2,
                                 np.indices(image.shape)[1] >= image.shape[1] // 2),
                                ("bottom_top", np.indices(image.shape)[0] < image.shape[0] // 2,
                                 np.indices(image.shape)[0] >= image.shape[0] // 2)]:
        a, b = image[selected & first], image[selected & second]
        metrics[name + "_median_difference"] = float(np.median(a) - np.median(b)) if a.size and b.size else None
    return metrics, bright


def spectral_metrics(wave, observed, continuum_wave, continuum, error=None):
    if not np.all(np.diff(wave) > 0) or not np.all(np.diff(continuum_wave) > 0):
        raise ValueError("Spectral wavelength grid must increase strictly")
    smooth = np.interp(wave, continuum_wave, continuum, left=np.nan, right=np.nan)
    signal = observed - smooth
    valid = np.isfinite(wave) & np.isfinite(signal)
    if not valid.any():
        raise ValueError("No finite sky spectrum/continuum overlap")
    indices = np.flatnonzero(valid[1:-1] & (signal[1:-1] > signal[:-2]) &
                             (signal[1:-1] >= signal[2:]) & (signal[1:-1] > 0)) + 1
    peaks = []
    for index in indices[np.argsort(signal[indices])[::-1]]:
        # Presentation spacing only: avoids reporting adjacent samples of one
        # feature. This is not a line identification or catalogue cross-match.
        if any(abs(wave[index] - p["air_wavelength_angstrom"]) < 3 for p in peaks):
            continue
        snr = float(signal[index] / error[index]) if error is not None and np.isfinite(error[index]) and error[index] > 0 else None
        peaks.append({"air_wavelength_angstrom": float(wave[index]),
                      "peak_above_continuum": float(signal[index]), "sample_snr": snr})
        if len(peaks) == 5:
            break
    bands = []
    for low, high in [(5000, 5500), (6500, 6800), (8000, 8500)]:
        values = continuum[(continuum_wave >= low) & (continuum_wave < high) & np.isfinite(continuum)]
        median = float(np.median(values)) if values.size else None
        bands.append({"air_wavelength_range_angstrom": [low, high], "samples": int(values.size),
                      "continuum_median": median,
                      "continuum_mad": float(np.median(np.abs(values - median))) if values.size else None})
    return {"finite_spectrum_fraction": float(valid.mean()), "continuum_bands": bands,
            "strongest_observed_features": peaks,
            "interpretation": "Atmospheric-line signal above continuum, NOT subtraction residuals; sample SNR is not a trial-corrected detection significance"}, smooth


def read_sky_spectra(products):
    """Read the two distinct native MUSE 2.11.6 table schemas.

    muse_sky_master.c:muse_sky_continuum_create directly subtracts the line
    model from spectrum.data and interpolates, without unit/area rescaling.
    The generic continuum TUNIT differs from the inherited spectrum TUNIT;
    retain that discrepancy rather than converting numerically equal scales.
    Native stat is not used as uncertainty on a mean without further validation.
    """
    with fits.open(products / "SKY_SPECTRUM.fits", memmap=True) as f:
        wave = f[1].data["lambda"].copy()
        observed = f[1].data["data"].copy()
        observed[f[1].data["dq"] != 0] = np.nan
        spectrum_unit = f[1].columns["data"].unit
    with fits.open(products / "SKY_CONTINUUM.fits", memmap=True) as f:
        continuum_wave = f[1].data["lambda"].copy()
        continuum = f[1].data["flux"].copy()
        continuum_unit = f[1].columns["flux"].unit
    metadata = {"spectrum_data_tunit": spectrum_unit, "continuum_flux_tunit": continuum_unit,
                "comparison": "Native numerical scale, no rescaling: verified muse_sky_continuum_create in MUSE 2.11.6",
                "continuum_is_not_an_independent_smooth_fit": True,
                "native_stat_not_used_as_mean_spectrum_uncertainty": True}
    return wave, observed, continuum_wave, continuum, metadata


def diagnostics(run):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    products = run / "products"
    required = ["SKY_IMAGE", "SKY_MASK", "SKY_SPECTRUM", "SKY_CONTINUUM", "SKY_LINES"]
    paths = {}
    native_qc = {}
    for path in products.glob("*.fits"):
        with fits.open(path, memmap=True) as hdus:
            hdus.verify("exception")
            category = hdus[0].header.get("ESO PRO CATG")
            if category in paths:
                raise ValueError(f"Duplicate product category {category}")
            paths[category] = path
            for key in hdus[0].header:
                if key.startswith("ESO QC SKY"):
                    value = hdus[0].header[key]
                    native_qc[key] = None if isinstance(value, float) and not np.isfinite(value) else value
    if not all(k in paths for k in required):
        raise ValueError(f"Missing model products: {set(required) - set(paths)}")
    with fits.open(paths["SKY_IMAGE"], memmap=True) as f:
        image = f["DATA"].data.copy()
        image[f["DQ"].data != 0] = np.nan
        image_unit = f["DATA"].header.get("BUNIT", "native image units")
    with fits.open(paths["SKY_MASK"], memmap=True) as f:
        mask = f[0].data.copy()
    # Check the selected area and describe the continuum and line signal separately.
    wave, observed, continuum_wave, continuum, spectral_metadata = read_sky_spectra(products)
    spatial, bright = spatial_metrics(image, mask)
    spectral, smooth = spectral_metrics(wave, observed, continuum_wave, continuum)
    warnings = [s for s in (run / "console.log").read_text(errors="replace").splitlines()
                if re.search(r"\[\s*WARNING\s*\]", s)]
    report = {"status": "sky_model_ready_for_review", "spatial": spatial, "spectral": spectral,
              "image_unit": image_unit, "spectral_metadata": spectral_metadata, "native_qc": native_qc,
              "native_warning_lines": warnings,
              "limitations": ["No OBJECT sky subtraction has been done: local subtraction-residual metrics are deferred",
                              "Mask coverage is descriptive, not independent proof of empty sky",
                              "Spatially uniform diffuse contaminants can evade these checks",
                              "Features above ESO continuum depend on the fitted line model; not independent line detections",
                              "No automatic veto for isolated peaks or imperfect fit; no single quality score",
                              "Spectral mask sensitivity and target/sky catalogue collisions are not implemented"]}
    save(run / "qa.json", report)
    fig, axes = plt.subplots(1, 3, figsize=(14, 4), layout="constrained")
    finite = image[np.isfinite(image)]
    low, high = np.percentile(finite, [1, 99])
    axes[0].imshow(image, origin="lower", cmap="gray", vmin=low, vmax=high)
    axes[0].set_title("SKY image: 1–99% display clipping")
    axes[1].imshow(mask, origin="lower", cmap="gray", vmin=0, vmax=1)
    axes[1].set_title("ESO selection mask (white = selected)")
    axes[2].imshow(image, origin="lower", cmap="gray", vmin=low, vmax=high)
    y, x = np.where(bright)
    axes[2].scatter(x, y, s=5, facecolors="none", edgecolors="red", linewidths=.3)
    axes[2].set_title("Robust-contrast candidates; not a veto")
    fig.savefig(run / "sky-spatial.png", dpi=130)
    plt.close(fig)
    fig, axes = plt.subplots(2, 1, figsize=(12, 6), layout="constrained", sharex=True)
    axes[0].plot(wave, observed, lw=.5, label="Observed SKY")
    axes[0].plot(wave, smooth, lw=.6, label="ESO continuum (line model removed)")
    axes[0].set_ylabel("Native spectral scale (see QA unit metadata)")
    axes[0].legend()
    axes[1].plot(wave, observed - smooth, lw=.5)
    axes[1].set_title("Line signal above continuum — NOT a subtraction residual")
    axes[1].set_xlabel("Air wavelength [Angstrom], observer frame")
    axes[1].set_ylabel("Native spectral scale")
    fig.savefig(run / "sky-spectrum.png", dpi=130)
    plt.close(fig)


def execute(run):
    plan = json.loads((run / "plan.json").read_text())
    ad = Path(os.environ["_CONDOR_JOB_AD"]).read_text()
    for name, minimum in [("RequestCpus", 8), ("RequestMemory", 65536)]:
        match = re.search(rf"^{name}\s*=\s*(\d+)", ad, re.MULTILINE | re.IGNORECASE)
        if match is None or int(match.group(1)) < minimum:
            raise RuntimeError(f"Need {name} >= {minimum}")
    for path, expected in [(Path(__file__), plan["script_sha256"]),
                           (Path(plan["configuration"]), plan["config_sha256"]),
                           (run / "input.sof", plan["sof_sha256"])]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Frozen file changed: {path}")
    for e in plan["inputs"]:
        stat = Path(e["path"]).stat()
        if stat.st_size != e["expected_bytes"] or stat.st_mtime_ns != e["mtime_ns"]:
            raise ValueError(f"Input changed: {e['path']}")
    if (run / "products").exists() or (run / "console.log").exists():
        raise FileExistsError("Do not overwrite a previous model attempt")
    products = run / "products"
    products.mkdir()
    command = [plan["esorex"], "--suppress-link=true", "--check-sof-exist=true",
               f"--recipe-config={plan['configuration']}", f"--output-dir={products}",
               f"--log-dir={run}", "--log-file=esorex.log", f"--products-sof={run / 'products.json'}",
               "muse_create_sky", *[f"--{k}={v}" for k, v in plan["parameters"].items()], str(run / "input.sof")]
    save(run / "command.json", command)
    before = time.monotonic()
    env = dict(os.environ, OMP_NUM_THREADS="8", OMP_DYNAMIC="FALSE", OPENBLAS_NUM_THREADS="1", MPLBACKEND="Agg")
    with (run / "console.log").open("w") as log:
        result = subprocess.run(command, cwd=run, env=env, stdout=log, stderr=subprocess.STDOUT)
    status = {"recipe_exit_code": result.returncode, "recipe_wall_seconds": time.monotonic() - before,
              "child_peak_rss_gib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024**2,
              "status": "recipe_complete_diagnostics_pending" if result.returncode == 0 else "recipe_failed"}
    save(run / "execution.json", status)
    if result.returncode:
        raise RuntimeError(f"muse_create_sky failed: {result.returncode}")
    diagnostics(run)
    status["status"] = "sky_model_complete_review_pending"
    save(run / "execution.json", status)
    print(status["status"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--pilot", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--esorex", required=True)
    parser.add_argument("--static-lines", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("_CONDOR_JOB_AD"):
        raise RuntimeError("Preparation and execution must run under HTCondor")
    if args.execute:
        with (args.run / "execution.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            execute(args.run.resolve())
    else:
        prepare(args)
