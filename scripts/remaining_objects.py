"""Exploratory sequential reduction of the three remaining OBJECTs, OB 4246996.

Reuse the first-exposure baseline and existing checks; no workflow/API design.
Run only as an 8 CPU/64 GiB HTCondor job. Never overwrite an attempted batch.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from astropy.io import fits

import scibasic_pilot as basic
import scipost_first as post
import sky_model

IDS = ["MUSE.2025-04-27T02:07:10.408", "MUSE.2025-04-27T02:22:39.091",
       "MUSE.2025-04-27T02:33:43.233"]


def run(root, dataset):
    if not os.environ.get("_CONDOR_JOB_AD"):
        raise RuntimeError("HTCondor worker required")
    if root.exists():
        raise FileExistsError("Refusing to overwrite an existing batch")
    if shutil.disk_usage(root.parent).free < 130 * 1024**3:
        raise OSError("Need 130 GiB free for all three exposures")
    parent = root.parent
    first = json.loads((parent / "scipost-001/plan.json").read_text())
    pilot = json.loads((parent / "scibasic-001/plan.json").read_text())
    manifest = json.loads((dataset / "metadata/server-manifest.json").read_text())
    acquired = json.loads((dataset / "metadata/server-manifest.downloads.json").read_text())
    if manifest["ob_id"] != 4246996 or manifest["mode"] != "NFM-AO-N":
        raise ValueError("Wrong dataset")
    calibrations = [e for e in manifest["files"] if e["category"] in basic.CALIBRATIONS]
    if sorted(e["category"] for e in calibrations) != sorted(basic.CALIBRATIONS):
        raise ValueError("Ambiguous scibasic calibrations")
    objects = [next(e for e in manifest["files"] if e["id"] == ident) for ident in IDS]
    optical = [e for e in manifest["files"] if e["category"] in post.CALIBRATIONS]
    # Verify all acquisition hashes before any new scientific execution.
    headers = {}
    for entry in objects + calibrations + optical:
        path = (dataset / entry["path"]).resolve()
        if not path.is_relative_to(dataset) or path.stat().st_size != entry["size_bytes"]:
            raise ValueError(f"Invalid input: {path}")
        if post.digest(path) != acquired[entry["path"]]["sha256"]:
            raise ValueError(f"Acquisition hash changed: {path}")
        headers[entry["id"]] = fits.getheader(path)
    for item in first["inputs"]:
        if item["category"] != "PIXTABLE_OBJECT" and post.digest(Path(item["path"])) != item["sha256"]:
            raise ValueError(f"First-baseline auxiliary changed: {item['path']}")
    for entry in objects:
        h = headers[entry["id"]]
        if (entry["category"], h.get("ESO DPR TYPE"), h.get("ESO OBS ID"),
            h.get("ESO INS MODE"), h.get("EXPTIME")) != ("OBJECT", "OBJECT", 4246996, "NFM-AO-N", 500.):
            raise ValueError(f"Wrong science identity: {entry['id']}")
        for cal in calibrations + optical:
            if entry["id"] not in cal["associated_with"]:
                raise ValueError(f"Calibration not associated with {entry['id']}: {cal['id']}")
        for cal in calibrations:
            basic.calibration_check(h, headers[cal["id"]], cal["category"])
    for path, sha in [(Path(pilot["recipe_configuration"]), pilot["configuration_sha256"]),
                      (Path(first["configuration"]), first["config_sha256"])]:
        if post.digest(path) != sha:
            raise ValueError("Baseline configuration changed")
    root.mkdir()
    sources = {str(Path(module.__file__).resolve()): post.digest(Path(module.__file__))
               for module in [basic, post, sky_model]}
    sources[str(Path(__file__).resolve())] = post.digest(Path(__file__))
    status = {"status": "preflight_passed", "ids": IDS, "sources": sources, "exposures": [],
              "note": "Exploratory baseline; no new alignment, combination, MCP or decision graph"}
    sky_model.save(root / "batch.json", status)
    print("ALL_THREE_PREFLIGHT_PASSED", flush=True)
    try:
        for entry in objects:
            directory = root / entry["id"]
            directory.mkdir()
            products = directory / "products"
            products.mkdir()
            sof = directory / "input.sof"
            sof.write_text(f"{dataset / entry['path']} OBJECT\n" + "".join(
                f"{dataset / e['path']} {e['category']}\n" for e in calibrations))
            command = [pilot["esorex"], "--check-sof-exist=true", "--suppress-link=true",
                       f"--recipe-config={pilot['recipe_configuration']}", f"--output-dir={products}",
                       f"--log-dir={directory}", "--log-file=esorex.log",
                       f"--products-sof={directory / 'products.json'}", "muse_scibasic",
                       *[f"--{k}={v}" for k, v in pilot["parameters"].items()], str(sof)]
            sky_model.save(directory / "command.json", command)
            record = {"id": entry["id"], "status": "scibasic_running"}
            status["exposures"].append(record)
            status["status"] = "running"
            sky_model.save(root / "batch.json", status)
            print(f"SCIBASIC_START {entry['id']}", flush=True)
            before = time.monotonic()
            with (directory / "console.log").open("w") as log:
                result = subprocess.run(command, cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                                        env=dict(os.environ, OMP_NUM_THREADS="8", OMP_DYNAMIC="FALSE",
                                                 OPENBLAS_NUM_THREADS="1", MPLBACKEND="Agg"))
            record.update(scibasic_exit_code=result.returncode, scibasic_seconds=time.monotonic()-before)
            if result.returncode:
                raise RuntimeError(f"scibasic failed: {entry['id']}")
            qa = basic.product_check(directory, "OBJECT")
            postrun = directory / "scipost"
            postrun.mkdir()
            plan = copy.deepcopy(first)
            plan.update(object=entry["id"], sources=sources,
                        inputs=[e for e in first["inputs"] if e["category"] != "PIXTABLE_OBJECT"])
            for item in qa["pixel_tables"]:
                path = products / item["file"]
                plan["inputs"].append({"path": str(path), "category": "PIXTABLE_OBJECT",
                    "size_bytes": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns,
                    "sha256": post.digest(path)})
            postsof = postrun / "input.sof"
            postsof.write_text("".join(f"{e['path']} {e['category']}\n" for e in plan["inputs"]))
            plan["sof_sha256"] = post.digest(postsof)
            plan["notes"] = first["notes"] + ["Approved remaining OBJECT; same first-exposure baseline"]
            sky_model.save(postrun / "plan.json", plan)
            record["status"] = "scipost_running"
            sky_model.save(root / "batch.json", status)
            print(f"SCIPOST_START {entry['id']}", flush=True)
            post.execute(postrun)
            post.diagnostics(postrun)
            record["status"] = "complete_review_pending"
            sky_model.save(root / "batch.json", status)
            print(f"EXPOSURE_COMPLETE {entry['id']}", flush=True)
        status["status"] = "three_objects_complete_review_pending"
    except Exception as error:
        status.update(status="stopped", error=str(error))
        raise
    finally:
        sky_model.save(root / "batch.json", status)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    args = parser.parse_args()
    run(args.run.resolve(), args.dataset.resolve())
