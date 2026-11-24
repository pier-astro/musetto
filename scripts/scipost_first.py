"""Frozen HTCondor-only muse_scipost baseline for the first OBJECT of OB 4246996.

Prepare by default; --execute runs once; --qa reads existing successful products.
This concrete prototype does not submit jobs or process other exposures.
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
import warnings

import numpy as np
from astropy.io import fits

import sky_model

PARAMETERS = {"save": "cube,individual,skymodel", "format": "sdpCube",
              "filter": "white", "skymethod": "model", "skymodel_fraction": .2,
              "skymodel_ignore": .05, "autocalib": "none", "rvcorr": "bary",
              "astrometry": "true", "lambdamin": 4750., "lambdamax": 9350.,
              "resample": "drizzle", "dx": .025, "dy": .025, "dlambda": 1.25}
CALIBRATIONS = ["EXTINCT_TABLE", "STD_RESPONSE", "STD_TELLURIC", "LSF_PROFILE",
                "ASTROMETRY_WCS", "FILTER_LIST"]
save = sky_model.save


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(args):
    run = args.run.resolve()
    if run.exists():
        raise FileExistsError(run)
    if shutil.disk_usage(run.parent).free < 80 * 1024**3:
        raise OSError("Need 80 GiB free for this single-exposure stage")
    manifest = json.loads((args.dataset / "metadata/server-manifest.json").read_text())
    acquired = json.loads((args.dataset / "metadata/server-manifest.downloads.json").read_text())
    parent = json.loads((args.pilot / "plan.json").read_text())
    if manifest["ob_id"] != 4246996:
        raise ValueError("Only OB 4246996 is supported")
    if json.loads((args.sky / "execution.json").read_text())["recipe_exit_code"] != 0:
        raise ValueError("Need successful dedicated SKY recipe")
    exposure = next(e for e in parent["exposures"] if e["role"] == "OBJECT")
    if exposure["id"] != "MUSE.2025-04-27T01:56:26.818":
        raise ValueError("Only the approved first OBJECT is supported")
    qa = json.loads((Path(exposure["directory"]) / "qa.json").read_text())
    # Pair the OBJECT pixel tables with their calibrations and the dedicated SKY model.
    inputs = []
    for category in CALIBRATIONS:
        item, = [f for f in manifest["files"] if f["category"] == category]
        path = (args.dataset / item["path"]).resolve()
        if not path.is_relative_to(args.dataset.resolve()):
            raise ValueError("Calibration outside dataset")
        inputs.append({"path": str(path), "category": category,
                       "expected_sha256": acquired[item["path"]]["sha256"]})
    for category in ["SKY_LINES", "SKY_CONTINUUM"]:
        inputs.append({"path": str((args.sky / "products" / (category + ".fits")).resolve()),
                       "category": category})
    for item in qa["pixel_tables"]:
        inputs.append({"path": str(Path(exposure["directory"]) / "products" / item["file"]),
                       "category": "PIXTABLE_OBJECT"})
    if len(qa["pixel_tables"]) != 24:
        raise ValueError("Need all 24 OBJECT pixel tables")
    for item in inputs:
        path = Path(item["path"])
        sha = digest(path)
        if item.get("expected_sha256", sha) != sha:
            raise ValueError(f"Acquisition hash mismatch: {path}")
        with fits.open(path, memmap=True) as f:
            f.verify("exception")
            h = f[0].header
            if h.get("ESO PRO CATG") != item["category"]:
                raise ValueError(f"Wrong category: {path}")
            if item["category"] in ["PIXTABLE_OBJECT", "STD_RESPONSE", "STD_TELLURIC", "ASTROMETRY_WCS", "LSF_PROFILE"]:
                if h.get("ESO INS MODE") != "NFM-AO-N":
                    raise ValueError(f"Mode mismatch: {path}")
            item["pipeline"] = h.get("ESO PRO REC1 PIPE ID")
        item.update(sha256=sha, size_bytes=path.stat().st_size, mtime_ns=path.stat().st_mtime_ns)
    run.mkdir()
    config = run / "scipost.rc"
    help_text = subprocess.run([args.esorex, "--man-page", "muse_scipost"], cwd=run,
                               check=True, capture_output=True, text=True).stdout
    if "muse_scipost -- version 2.11.6" not in help_text:
        raise ValueError("Expected MUSE 2.11.6")
    (run / "recipe-help.txt").write_text(help_text)
    subprocess.run([args.esorex, f"--create-config={config}", "muse_scipost"], cwd=run,
                   check=True, capture_output=True)
    sof = run / "input.sof"
    sof.write_text("".join(f"{e['path']} {e['category']}\n" for e in inputs))
    sources = [Path(__file__).resolve(), Path(sky_model.__file__).resolve()]
    save(run / "plan.json", {"status": "preflight_passed", "object": exposure["id"],
         "inputs": inputs, "esorex": args.esorex, "parameters": PARAMETERS, "threads": 8,
         "configuration": str(config), "config_sha256": digest(config), "sof_sha256": digest(sof),
         "sources": {str(p): digest(p) for p in sources},
         "notes": ["Dedicated SKY continuum; line groups refitted on OBJECT darkest fraction 0.2",
                   "ILLUM already applied by scibasic; no deepfield self-calibration on galaxy-filled NFM",
                   "RAMAN_LINES omitted as in installed workflow use_raman=no",
                   "One exposure only; no alignment/combination or target-line catalogue veto"]})
    print("SCIPOST_PREFLIGHT_PASSED", flush=True)


def execute(run):
    plan = json.loads((run / "plan.json").read_text())
    ad = Path(os.environ["_CONDOR_JOB_AD"]).read_text()
    for key, minimum in [("RequestCpus", 8), ("RequestMemory", 65536)]:
        match = re.search(rf"^{key}\s*=\s*(\d+)", ad, re.MULTILINE | re.I)
        if match is None or int(match[1]) < minimum:
            raise RuntimeError(f"Need {key} >= {minimum}")
    # Confirm the worker will execute the same plan that passed preparation.
    frozen = {**plan["sources"], plan["configuration"]: plan["config_sha256"],
              str(run / "input.sof"): plan["sof_sha256"]}
    for path, sha in frozen.items():
        if digest(Path(path)) != sha:
            raise ValueError(f"Frozen file changed: {path}")
    for item in plan["inputs"]:
        stat = Path(item["path"]).stat()
        if (stat.st_size, stat.st_mtime_ns) != (item["size_bytes"], item["mtime_ns"]):
            raise ValueError(f"Input changed: {item['path']}")
    products = run / "products"
    if products.exists() or (run / "console.log").exists():
        raise FileExistsError("Refusing to overwrite a prior execution")
    products.mkdir()
    command = [plan["esorex"], "--suppress-link=true", "--check-sof-exist=true",
               f"--recipe-config={plan['configuration']}", f"--output-dir={products}",
               f"--log-dir={run}", "--log-file=esorex.log", f"--products-sof={run / 'products.json'}",
               "muse_scipost", *[f"--{k}={v}" for k, v in plan["parameters"].items()], str(run / "input.sof")]
    save(run / "command.json", command)
    before = time.monotonic()
    env = dict(os.environ, OMP_NUM_THREADS="8", OMP_DYNAMIC="FALSE", OPENBLAS_NUM_THREADS="1")
    with (run / "console.log").open("w") as log:
        result = subprocess.run(command, cwd=run, env=env, stdout=log, stderr=subprocess.STDOUT)
    save(run / "execution.json", {"status": "recipe_complete_qa_pending" if result.returncode == 0 else "recipe_failed",
         "recipe_exit_code": result.returncode, "recipe_wall_seconds": time.monotonic() - before,
         "child_peak_rss_gib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024**2})
    if result.returncode:
        raise RuntimeError(f"muse_scipost failed: {result.returncode}")
    print("SCIPOST_RECIPE_COMPLETE_QA_PENDING", flush=True)


def spectral_summary(wave, monitor):
    """Separate a slowly changing monitor from signed local excursions.

    This changes diagnostic curves only. Galaxies/tellurics can contribute; the
    monitor is not presumed blank sky and this is not a significance test.
    """
    finite = np.isfinite(monitor)
    if finite.sum() < 31:
        raise ValueError("Insufficient finite spectral monitor")
    filled = np.interp(wave, wave[finite], monitor[finite])
    slow = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(filled, 15, mode="edge"), 31), axis=1)
    local = monitor - slow
    peaks = []
    for index in np.argsort(np.where(finite, np.abs(local), -np.inf))[::-1]:
        if any(abs(wave[index] - p["wavelength_angstrom"]) < 5 for p in peaks):
            continue
        peaks.append({"wavelength_angstrom": float(wave[index]), "signed_excursion": float(local[index])})
        if len(peaks) == 5:
            break
    bands = []
    for low, high in [(5000, 5500), (6500, 6800), (8000, 8500)]:
        sample = monitor[finite & (wave >= low) & (wave < high)]
        median = float(np.median(sample)) if sample.size else None
        bands.append({"wavelength_range_angstrom": [low, high], "median": median,
                      "mad": float(np.median(abs(sample - median))) if sample.size else None})
    return {"bands": bands, "largest_signed_local_excursions": peaks,
            "finite_fraction": float(finite.mean()), "smoothing_samples": 31}, slow


def diagnostics(run):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    execution = json.loads((run / "execution.json").read_text())
    if execution["recipe_exit_code"] != 0:
        raise ValueError("Cannot assess unsuccessful native execution")
    inventory = []
    by_category = {}
    for path in (run / "products").glob("*.fits"):
        with fits.open(path, memmap=True) as f:
            f.verify("exception")
            category = f[0].header.get("ESO PRO CATG")
        inventory.append({"file": path.name, "category": category, "bytes": path.stat().st_size})
        by_category.setdefault(category, []).append(path)
    # An external continuum is reused, not emitted again as a new product.
    required = ["DATACUBE_FINAL", "PIXTABLE_REDUCED", "IMAGE_FOV", "SKY_IMAGE", "SKY_MASK",
                "SKY_SPECTRUM", "SKY_LINES"]
    missing = set(required) - set(by_category)
    if missing:
        raise ValueError(f"Missing products: {missing}")
    cube, = by_category["DATACUBE_FINAL"]
    with fits.open(cube, memmap=True) as f:
        data, variance = f["DATA"].data, f["STAT"].data
        h = f["DATA"].header
        if data.shape != variance.shape or data.ndim != 3 or h["CTYPE3"] != "AWAV":
            raise ValueError("Expected matching DATA/STAT and linear air-wavelength cube")
        nz, ny, nx = data.shape
        wave = h["CRVAL3"] + (np.arange(nz) + 1 - h["CRPIX3"]) * h.get("CD3_3", h.get("CDELT3"))
        if not np.all(np.diff(wave) > 0):
            raise ValueError("Non-increasing cube wavelength")
        yy, xx = np.indices((ny, nx))
        radius = np.hypot(xx - (nx - 1)/2, yy - (ny - 1)/2)
        # Outer field is an explicitly geometric monitor, not a blank-sky claim.
        available = np.isfinite(data[nz//2])
        outer = available & (radius >= np.percentile(radius[available], 75))
        # Measure coverage across the cube and track the outer field at each wavelength.
        monitor, normalized = [], []
        finite_count = 0
        positive_variance_count = 0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for plane, var in zip(data, variance):
                good = np.isfinite(plane) & np.isfinite(var) & (var > 0)
                finite_count += int(np.isfinite(plane).sum())
                positive_variance_count += int(good.sum())
                region = outer & good
                monitor.append(float(np.nanmedian(plane[region])))
                normalized.append(float(np.nanmedian(plane[region] / np.sqrt(var[region]))))
            maps = [np.nanmean(data[::20], axis=0)]
            for lo, hi in [(5000, 5500), (8000, 8500)]:
                indices = np.flatnonzero((wave >= lo) & (wave < hi))
                maps.append(np.nanmean(data[indices[::8]], axis=0))
        primary = f[0].header
        native_qc = {k: primary[k] for k in primary if k.startswith("ESO QC")}
        metadata = {"shape": list(data.shape), "unit": h.get("BUNIT"),
                    "wavelength_unit": h.get("CUNIT3"), "spectral_frame": h.get("SPECSYS", primary.get("SPECSYS")),
                    "wavelength_bounds_angstrom": [float(wave[0]), float(wave[-1])],
                    "finite_data_fraction": finite_count/data.size,
                    "positive_variance_and_finite_data_fraction": positive_variance_count/data.size,
                    "outer_monitor_pixels": int(outer.sum())}
    monitor = np.array(monitor)
    spectral, slow = spectral_summary(wave, monitor)
    native_warnings = [line for line in (run / "console.log").read_text().splitlines()
                       if re.search(r"\[\s*WARNING\s*\]", line)]
    # QC dictionaries can contain undefined/non-finite header values.
    native_qc = {k: None if isinstance(v, float) and not np.isfinite(v) else v for k, v in native_qc.items()}
    report = {"status": "first_cube_complete_review_pending", "products": inventory,
              "cube": metadata, "outer_field_spectral_monitor": spectral,
              "external_sky_continuum": next(i for i in json.loads((run / "plan.json").read_text())["inputs"]
                                             if i["category"] == "SKY_CONTINUUM"),
              "native_qc": native_qc, "native_warning_lines": native_warnings,
              "limitations": ["Outer field can contain galaxy emission; neither zero continuum nor zero line flux is expected",
                              "Local excursions can be target lines, tellurics or sky residuals; no automatic classification/veto",
                              "Median flux/sqrt(pixel variance) is descriptive, not significance of the median; resampling correlates pixels",
                              "Maps use sparse spectral samples for inspection, not precision photometry",
                              "No slice-level illumination correction, target-line matching, or parameter optimization added"]}
    save(run / "qa.json", report)
    save(run / "spectral-monitor.json", {"wavelength_angstrom": wave.tolist(),
         "outer_median": [float(v) if np.isfinite(v) else None for v in monitor],
         "outer_median_pixel_normalized_flux": [float(v) if np.isfinite(v) else None for v in normalized]})
    fig, axes = plt.subplots(1, 3, figsize=(13, 4), layout="constrained")
    for ax, image, title in zip(axes, maps, ["Sampled white-light mean", "5000–5500 Å sampled mean", "8000–8500 Å sampled mean"]):
        low, high = np.nanpercentile(image, [2, 98])
        ax.imshow(image, origin="lower", cmap="gray", vmin=low, vmax=high)
        ax.set_title(title)
    fig.savefig(run / "cube-overview.png", dpi=130)
    plt.close(fig)
    fig, axes = plt.subplots(2, 1, figsize=(12, 6), layout="constrained", sharex=True)
    axes[0].plot(wave, monitor, lw=.6, label="Outer-field median (may include galaxy)")
    axes[0].plot(wave, slow, lw=.7, label="31-sample running median")
    axes[0].legend()
    axes[0].set_ylabel("Cube flux units")
    axes[1].plot(wave, monitor-slow, lw=.6)
    axes[1].set_ylabel("Local signed excursion")
    axes[1].set_xlabel(f"Air wavelength [Å]; cube frame: {metadata['spectral_frame']}")
    fig.savefig(run / "outer-spectrum.png", dpi=130)
    plt.close(fig)
    execution["status"] = "first_cube_complete_review_pending"
    execution["diagnostics_script_sha256"] = digest(Path(__file__))
    save(run / "execution.json", execution)
    print(execution["status"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["dataset", "pilot", "sky", "run"]:
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--esorex", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--qa", action="store_true")
    args = parser.parse_args()
    if not os.environ.get("_CONDOR_JOB_AD"):
        raise RuntimeError("All stages must run under HTCondor")
    if args.execute or args.qa:
        with (args.run / "execution.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (diagnostics if args.qa else execute)(args.run.resolve())
    else:
        prepare(args)
