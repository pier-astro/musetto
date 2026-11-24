"""Prepare, then run the agreed first-OB MUSE scibasic pilot on an HTCondor worker.

The default mode validates inputs and writes SOFs/configuration/plan only.
--execute consumes that immutable plan and stops after one OBJECT and one SKY.
"""

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import re
import shutil
import subprocess
import time

from astropy.io import fits


PARAMETERS = {
    "nifu": -1, "merge": "true", "saveimage": "true", "resample": "false",
    "overscan": "vpoly", "ovscreject": "dcr", "ovscsigma": 30, "ovscignore": 3,
    "cr": "none", "crop": "true", "skylines": "5577.339,6300.304",
}
CALIBRATIONS = ["MASTER_BIAS", "MASTER_FLAT", "TRACE_TABLE", "WAVECAL_TABLE",
                "GEOMETRY_TABLE", "TWILIGHT_CUBE", "ILLUM"]
READOUT = ["ESO DET READ CURID", "ESO DET BINX", "ESO DET BINY"]
MODE_DEPENDENT = {"MASTER_FLAT", "TRACE_TABLE", "WAVECAL_TABLE", "TWILIGHT_CUBE", "ILLUM"}
SPACE_BUDGET = 100 * 1024**3


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def calibration_check(science, calibration, category):
    """Detector calibrations match readout; optical ones also match INS.MODE."""
    for key in READOUT:
        if key not in science or key not in calibration or science[key] != calibration[key]:
            raise ValueError(f"{category}: incompatible/missing {key}")
    if category in MODE_DEPENDENT and calibration.get("ESO INS MODE") != science["ESO INS MODE"]:
        raise ValueError(f"{category}: incompatible instrument mode")
    if category == "ILLUM":
        if calibration.get("ESO DPR TYPE") != "FLAT,LAMP,ILLUM":
            raise ValueError("ILLUM: wrong exposure type")
        delta_hours = abs(science["MJD-OBS"] - calibration["MJD-OBS"]) * 24
        if delta_hours > 2:
            raise ValueError("ILLUM outside the primary two-hour association window")
    elif calibration.get("ESO PRO CATG") != category:
        raise ValueError(f"{category}: wrong product category")
    if category in {"MASTER_BIAS", "MASTER_FLAT", "TRACE_TABLE", "WAVECAL_TABLE", "TWILIGHT_CUBE"}:
        recorded = {}
        for key in calibration:
            if key.startswith("ESO PRO REC1 PARAM") and key.endswith(" NAME"):
                name = str(calibration[key]).rsplit(".", 1)[-1]
                recorded[name] = calibration.get(key[:-5] + " VALUE")
        for name in ["overscan", "ovscreject", "ovscsigma", "ovscignore"]:
            value = recorded.get(name)
            expected = PARAMETERS[name]
            equal = float(value) == expected if isinstance(expected, (int, float)) and value is not None else value == expected
            if not equal:
                raise ValueError(f"{category}: {name}={value!r}, expected {expected!r}")


def prepare(dataset, run, esorex):
    # Use the first OB as a controlled check of the detector preprocessing.
    manifest_path = dataset / "metadata/server-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest["ob_id"] != 4246996 or manifest["mode"] != "NFM-AO-N":
        raise ValueError("This pilot is restricted to OB 4246996, NFM-AO-N")
    if run.exists():
        raise FileExistsError(f"Use a fresh run directory; refusing to overwrite {run}")
    if shutil.disk_usage(run.parent).free < SPACE_BUDGET:
        raise OSError("Pilot requires a conservative 100 GiB workspace budget")
    if not os.environ.get("_CONDOR_JOB_AD"):
        raise RuntimeError("Run this preparation as an HTCondor job, not on the front-end")
    records = json.loads((dataset / "metadata/server-manifest.downloads.json").read_text())
    selected = [min((e for e in manifest["files"] if e["group"] == "raw" and e["category"] == role),
                    key=lambda e: e["id"]) for role in ["OBJECT", "SKY"]]
    calibrations = []
    for category in CALIBRATIONS:
        candidates = [e for e in manifest["files"] if e["category"] == category]
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one {category}, got {len(candidates)}")
        calibrations.append(candidates[0])

    inputs, headers = {}, {}
    for entry in selected + calibrations:
        path = (dataset / entry["path"]).resolve()
        if not path.is_relative_to(dataset) or not path.is_file():
            raise ValueError(f"Missing or escaping input: {entry['path']}")
        stat = path.stat()
        previous = records[entry["path"]]
        if stat.st_size != entry["size_bytes"] or previous["id"] != entry["id"]:
            raise ValueError(f"Inventory mismatch: {path}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != previous["sha256"]:
            raise ValueError(f"Acquisition checksum changed: {path}")
        with fits.open(path, memmap=True) as hdus:
            hdus.verify("exception")
            headers[entry["id"]] = hdus[0].header.copy()
            if entry["group"] == "raw" or entry["category"] == "ILLUM":
                channels = {h.name for h in hdus if h.name.startswith("CHAN")}
                if channels != {f"CHAN{i:02d}" for i in range(1, 25)}:
                    raise ValueError(f"Missing/extra IFU channels: {path}")
        inputs[entry["id"]] = dict(entry, path=str(path), sha256=digest,
                                   mtime_ns=stat.st_mtime_ns)

    for entry in selected:
        header = headers[entry["id"]]
        if (header.get("ESO OBS ID") != 4246996 or header.get("ESO INS MODE") != "NFM-AO-N"
                or header.get("ESO DPR TYPE") != entry["category"]):
            raise ValueError(f"Science identity mismatch: {entry['id']}")
        for calibration in calibrations:
            calibration_check(header, headers[calibration["id"]], calibration["category"])

    run.mkdir()
    version = subprocess.run([esorex, "--man-page", "muse_scibasic"], cwd=run,
                             check=True, capture_output=True, text=True).stdout
    if "muse_scibasic -- version 2.11.6" not in version:
        raise ValueError("Expected MUSE 2.11.6")
    (run / "recipe-help.txt").write_text(version)
    configuration = run / "scibasic.rc"
    subprocess.run([esorex, f"--create-config={configuration}", "muse_scibasic"],
                   cwd=run, check=True, capture_output=True, text=True)
    if not configuration.is_file():
        raise RuntimeError("EsoRex did not write the requested recipe configuration")

    # Write a separate EsoRex input list for each exposure and its calibrations.
    exposures = []
    for entry in selected:
        directory = run / entry["id"]
        directory.mkdir()
        sof = directory / "input.sof"
        entries = [entry] + calibrations
        sof.write_text("".join(f"{inputs[e['id']]['path']} {e['category']}\n" for e in entries))
        exposures.append({"id": entry["id"], "role": entry["category"], "sof": str(sof),
                          "directory": str(directory), "sof_sha256": hashlib.sha256(sof.read_bytes()).hexdigest()})
    plan = {"status": "preflight_passed", "ob_id": 4246996, "dataset": str(dataset),
            "run": str(run), "esorex": esorex, "threads": 8, "requested_memory_gib": 64,
            "workspace_budget_bytes": SPACE_BUDGET, "parameters": PARAMETERS,
            "recipe_configuration": str(configuration),
            "configuration_sha256": hashlib.sha256(configuration.read_bytes()).hexdigest(),
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "inputs": inputs, "exposures": exposures,
            "notes": ["MASTER_DARK excluded following the ESO default workflow",
                      "No BADPIX_TABLE supplied by the archive association; it is optional",
                      "ILLUM included as agreed; its raw auxiliary branch is uncertified",
                      "SKY_LINES match=extended is deferred: this recipe does not take that file",
                      "100 GiB is a scoped pilot budget, not the manual's full-workflow disk recommendation",
                      "Stop after pilot output QA, before sky subtraction/flux calibration/cube construction"]}
    write_json(run / "plan.json", plan)
    print(json.dumps(plan, indent=2), flush=True)


def product_check(directory, role):
    """Check completeness and expose native QC; plots change display only."""
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    products = directory / "products"
    expected = [products / f"PIXTABLE_{role}_0001-{i:02d}.fits" for i in range(1, 25)]
    actual = set(products.glob(f"PIXTABLE_{role}_*.fits"))
    if actual != set(expected):
        raise ValueError(f"Expected exactly 24 {role} pixel tables, found {len(actual)}")
    tables = []
    for path in expected:
        with fits.open(path, memmap=True) as hdus:
            hdus.verify("exception")
            header = hdus[0].header
            if header.get("ESO PRO CATG") != f"PIXTABLE_{role}":
                raise ValueError(f"Wrong pixel-table product category: {path}")
            qc = {key: (None if isinstance(header[key], float) and not math.isfinite(header[key]) else header[key])
                  for key in header if "QC SCIBASIC" in key}
            tables.append({"file": path.name, "size_bytes": path.stat().st_size, "qc": qc})

    reduced = products / f"{role}_RED_0001.fits"
    fig, axes = plt.subplots(4, 6, figsize=(15, 10), layout="constrained")
    try:
        with fits.open(reduced, memmap=True) as hdus:
            hdus.verify("exception")
            images = sorted([h for h in hdus if h.name.startswith("CHAN") and h.name.endswith(".DATA")],
                            key=lambda h: h.name)
            if len(images) != 24:
                raise ValueError(f"Expected 24 reduced CCD DATA extensions, found {len(images)}")
            for axis, image in zip(axes.flat, images):
                # Decimate for display, without altering any scientific product.
                sample = image.section[::16, ::16]
                finite = sample[np.isfinite(sample)]
                if finite.size == 0:
                    raise ValueError(f"No finite displayed CCD samples: {image.name}")
                low, high = np.percentile(finite, [1, 99])
                axis.imshow(sample, origin="lower", cmap="gray", vmin=low, vmax=high)
                axis.set_title(image.name, fontsize=9)
                axis.set_xticks([])
                axis.set_yticks([])
        fig.suptitle(f"{role}: reduced detector images; 1/16 sampling; per-panel 1–99% display clipping")
        fig.savefig(directory / "detector-overview.png", dpi=120)
    finally:
        plt.close(fig)
    log = (directory / "console.log").read_text(errors="replace")
    warnings = [line for line in log.splitlines() if "[WARNING]" in line or "[ WARNING ]" in line]
    result = {"status": "products_complete_review_pending", "role": role,
              "pixel_tables": tables, "native_warning_lines": warnings,
              "total_product_bytes": sum(p.stat().st_size for p in products.glob("*.fits")),
              "limitations": "Header/structure/native QC and decimated detector display only; no full pixel-table numerical QA"}
    write_json(directory / "qa.json", result)
    return result


def execute(run):
    if not os.environ.get("_CONDOR_JOB_AD"):
        raise RuntimeError("Scientific execution must run as an HTCondor job")
    plan = json.loads((run / "plan.json").read_text())
    job_ad = Path(os.environ["_CONDOR_JOB_AD"]).read_text()
    for name, minimum in [("RequestCpus", plan["threads"]), ("RequestMemory", 64 * 1024)]:
        match = re.search(rf"^{name}\s*=\s*(\d+)", job_ad, re.MULTILINE | re.IGNORECASE)
        if match is None or int(match.group(1)) < minimum:
            raise RuntimeError(f"HTCondor allocation requires {name} >= {minimum}")
    # Confirm that the recipe, its inputs, and the reviewed settings are still current.
    if plan["status"] != "preflight_passed" or plan["parameters"] != PARAMETERS:
        raise ValueError("Invalid or changed preflight plan")
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != plan["script_sha256"]:
        raise ValueError("Pilot script changed since preflight")
    if shutil.disk_usage(run).free < plan["workspace_budget_bytes"]:
        raise OSError("Insufficient pilot workspace space")
    config = Path(plan["recipe_configuration"])
    if hashlib.sha256(config.read_bytes()).hexdigest() != plan["configuration_sha256"]:
        raise ValueError("Recipe configuration changed since preflight")
    for entry in plan["inputs"].values():
        path = Path(entry["path"])
        stat = path.stat()
        if stat.st_size != entry["size_bytes"] or stat.st_mtime_ns != entry["mtime_ns"]:
            raise ValueError(f"Input changed since preflight: {path}")
    for exposure in plan["exposures"]:
        directory = Path(exposure["directory"])
        if (directory / "products").exists() or (directory / "console.log").exists():
            raise FileExistsError(f"Refusing to overwrite an attempted exposure: {directory}")
        if hashlib.sha256(Path(exposure["sof"]).read_bytes()).hexdigest() != exposure["sof_sha256"]:
            raise ValueError(f"SOF changed since preflight: {exposure['sof']}")

    env = dict(os.environ, OMP_NUM_THREADS=str(plan["threads"]), OMP_DYNAMIC="FALSE",
               OPENBLAS_NUM_THREADS="1", MPLBACKEND="Agg")
    summary = {"status": "running", "worker": os.uname().nodename, "threads": plan["threads"],
               "exposures": [], "scientific_acceptance": "pending user review"}
    started = time.monotonic()
    write_json(run / "execution.json", summary)
    try:
        for exposure in plan["exposures"]:
            directory = Path(exposure["directory"])
            products = directory / "products"
            products.mkdir()
            command = [plan["esorex"], "--check-sof-exist=true", "--suppress-link=true",
                       f"--recipe-config={config}", f"--output-dir={products}",
                       f"--log-dir={directory}", "--log-file=esorex.log",
                       f"--products-sof={directory / 'products.json'}", "muse_scibasic"]
            command += [f"--{name}={value}" for name, value in plan["parameters"].items()]
            command.append(exposure["sof"])
            write_json(directory / "command.json", command)
            print(f"START {exposure['id']} {exposure['role']}", flush=True)
            before = time.monotonic()
            with (directory / "console.log").open("w") as log:
                result = subprocess.run(command, cwd=directory, env=env, stdout=log, stderr=subprocess.STDOUT)
            record = {"id": exposure["id"], "role": exposure["role"], "exit_code": result.returncode,
                      "wall_seconds": time.monotonic() - before,
                      "child_peak_rss_gib_so_far": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024**2}
            summary["exposures"].append(record)
            write_json(run / "execution.json", summary)
            if result.returncode:
                raise RuntimeError(f"muse_scibasic failed for {exposure['id']}: {result.returncode}")
            qa = product_check(directory, exposure["role"])
            record["product_bytes"] = qa["total_product_bytes"]
            print(f"COMPLETE {exposure['id']}: 24 pixel tables and detector overview", flush=True)
        summary["status"] = "pilot_complete_review_pending"
    except Exception as error:
        summary["status"] = "stopped"
        summary["error"] = str(error)
        raise
    finally:
        summary["wall_seconds"] = time.monotonic() - started
        write_json(run / "execution.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--esorex", required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.execute:
        with (args.run.resolve() / "execution.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            execute(args.run.resolve())
    else:
        prepare(args.dataset.resolve(), args.run.resolve(), args.esorex)
