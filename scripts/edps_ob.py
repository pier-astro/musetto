"""Run and audit the reviewed MUSE combined-cube workflow with native EDPS."""
import argparse
from configparser import ConfigParser
import hashlib
import json
import os
from pathlib import Path
from collections import Counter
from uuid import UUID
import shutil
import socket
import subprocess
import time

from astropy.coordinates import SkyCoord
from astropy.io import fits
import numpy as np
from cube_qa import assess

from classify import _inputs


def save(path, value):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def unwrap(result):
    if result.is_left():
        raise RuntimeError(str(result.get_left()))
    return result.get()


def main():
    """Validate the staged OB, then preview or process it with native EDPS."""
    from edps.client.EDPSClient import EDPSClient
    from edps.client.ProcessingRequest import ProcessingRequest

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Organize inputs without running recipes.")
    args = parser.parse_args()
    shared = Path.cwd()
    bundle = json.loads((shared / "bundle.json").read_text())
    # Load the reviewed native recipe parameters, then verify their input inventory.
    request = ProcessingRequest.model_validate_json((shared / "approved-request.json").read_text())
    SkyCoord(*bundle["center_deg"], unit="deg")
    manifest = _inputs(shared / "manifest.json", bundle["dataset_root"])
    if request.inputs != [str(path) for path in manifest]:
        raise ValueError("EDPS request inputs differ from the staged manifest")
    if request.workflow != "muse.muse_wkf" or request.targets != ["object_combination"]:
        raise ValueError("Expected the native MUSE combination request")
    if request.breakpoint_tasks != ["alignment"]:
        raise ValueError("Expected an alignment breakpoint before combination")
    scratch = Path(os.environ["_CONDOR_SCRATCH_DIR"]).resolve() / "native-edps"
    scratch.mkdir()
    if not args.preview:
        retained_gib = 60 if bundle.get("retain_exposures") else 10
        shared_scratch = scratch.stat().st_dev == shared.stat().st_dev
        scratch_gib = 175 + retained_gib if shared_scratch else 175
        if shutil.disk_usage(scratch).free < scratch_gib * 1024**3:
            raise RuntimeError(f"Insufficient worker scratch space (requires {scratch_gib} GiB)")
        if not shared_scratch and shutil.disk_usage(shared).free < retained_gib * 1024**3:
            raise RuntimeError(f"Insufficient shared space for retained products (requires {retained_gib} GiB)")

    config_root = Path(os.environ["EDPS_CONFIG_DIR"])
    config = ConfigParser(interpolation=None)
    config.read(config_root / "application.properties")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config["server"].update(host="127.0.0.1", port=str(port))
    cpus = bundle.get("cpus", 32)
    config["executor"].update(base_dir=str(scratch / "products"), processes=str(cpus // 8),
                              cores=str(cpus), default_omp_threads="8")
    config["repository"]["path"] = str(scratch / "db.json")
    config["generator"]["breakpoints_url"] = str(config_root / "breakpoints.json")
    with (scratch / "application.properties").open("w") as f:
        config.write(f)
    shutil.copy2(scratch / "application.properties", shared / "application.properties")
    shutil.copy2(config_root / "logging.yaml", scratch / "logging.yaml")

    save(shared / "request.json", request.model_dump(mode="json"))
    client = EDPSClient("127.0.0.1", port)

    with (shared / "server-console.log").open("w") as log:
        server = subprocess.Popen(["edps-server"], cwd=scratch, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(60):
                if server.poll() is not None:
                    raise RuntimeError("Native EDPS server exited during startup")
                try:
                    version = unwrap(client.get_edps_version())
                    break
                except Exception:
                    time.sleep(1)
            else:
                raise RuntimeError("EDPS server did not become ready")
            print("EDPS_VERSION", version, flush=True)
            preview = unwrap(client.submit_to_organise(request))
            save(shared / "preview.json", [job.model_dump(mode="json") for job in preview])
            skies = {row["id"] for row in manifest.values() if row["category"] == "SKY"}
            expected_tasks = Counter(preprocess_science=4, preprocess_sky=len(skies), sky=len(skies), object=4,
                                     source_detection=1, alignment=1, object_combination=1)
            if not (Counter(job.task_name for job in preview) == expected_tasks and all(job.complete for job in preview)):
                raise RuntimeError("EDPS did not organize the expected complete tasks")
            by_task = {task: [j for j in preview if j.task_name == task] for task in expected_tasks}
            raw = {j.job_id: j.input_files[0].name for j in by_task["preprocess_science"]}
            selected = {entry["id"] for entry in manifest.values() if entry["category"] == "OBJECT"}
            if not ({Path(path).name.removesuffix(".fits.fz") for path in raw.values()} == selected):
                raise RuntimeError("EDPS selected different OBJECT inputs from the approved inventory")
            if not (len(selected) == 4):
                raise RuntimeError("The validated workflow requires four OBJECT exposures")
            objects = {job.job_id for job in by_task["object"]}
            if not ({job.input_job_ids[0] for job in by_task["object"]} == set(raw)):
                raise RuntimeError("OBJECT processing does not depend on the selected preprocessing tasks")
            raw_skies = {j.job_id: Path(j.input_files[0].name).name.removesuffix(".fits.fz")
                         for j in by_task["preprocess_sky"]}
            sky_models = {j.job_id: raw_skies[j.input_job_ids[0]] for j in by_task["sky"]}
            associated = {raw[j.input_job_ids[0]]: sky_models[model]
                          for j in by_task["object"] for model in j.associated_job_ids}
            if (not all(len(j.associated_job_ids) == 1 for j in by_task["object"])
                    or set(associated.values()) != skies):
                raise RuntimeError("OBJECT processing does not use all approved dedicated SKY exposures")
            save(shared / "object-sky.json", associated)
            if not (set(by_task["alignment"][0].input_job_ids) == objects):
                raise RuntimeError("Alignment inputs do not match the OBJECT processing tasks")
            combine, = by_task["object_combination"]
            if not (set(combine.input_job_ids) == objects):
                raise RuntimeError("Combination inputs do not match the OBJECT processing tasks")
            if not (combine.associated_job_ids == [by_task["alignment"][0].job_id]):
                raise RuntimeError("Combination does not depend on the alignment task")
            print("PREVIEW_MATCHED", sorted(selected), flush=True)
            if args.preview:
                return
            submitted = unwrap(client.submit_processing_request(request))
            save(shared / "submission.json", submitted.model_dump(mode="json"))
            if not (not submitted.incomplete_jobs and not submitted.incomplete_groups):
                raise RuntimeError("EDPS submitted an incomplete workflow")
            if not (Counter(j.task_name for j in submitted.jobs) == expected_tasks):
                raise RuntimeError("The submitted workflow differs from the verified task counts")
            execute_workflow(
                client, submitted, shared=shared, scratch=scratch, bundle=bundle,
                selected=selected, version=version, condor_id=os.environ["MUSETTO_CONDOR_ID"],
            )
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=40)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
            print("EDPS_SERVER_EXIT", server.returncode, flush=True)


def _copy_atomic(source, destination):
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f".{destination.name}.tmp")
    shutil.copy2(source, tmp)
    tmp.replace(destination)
    return destination


def _retain_native_logs(details, jobs, shared):
    for job_id, detail in details.items():
        job_folder = shared / "native-logs" / f"{jobs[job_id]}-{job_id}"
        for directory in {Path(output.name).parent for output in detail.output_files}:
            if not directory.is_dir():
                continue
            for item in directory.rglob("*"):
                if (item.is_file()
                        and not item.name.endswith(".tmp")
                        and not item.name.lower().endswith((".fit", ".fits", ".fits.fz"))
                        and item.stat().st_size < 10 * 1024**2):
                    _copy_atomic(item, job_folder / item.relative_to(directory))


def _inspect_alignment(job_dir, diagnostic, expected_rows):
    """Retain native alignment diagnostics and evaluate the offset FITS check."""
    diagnostic.mkdir(parents=True, exist_ok=True)
    if job_dir.is_dir():
        for item in job_dir.rglob("*"):
            if (item.is_file()
                    and not item.name.endswith(".tmp")
                    and not item.name.lower().endswith((".fit", ".fits", ".fits.fz"))
                    and item.stat().st_size < 10 * 1024**2):
                _copy_atomic(item, diagnostic / item.relative_to(job_dir))

    retained_products, entries, inventory_error = [], [], None
    try:
        product_list = json.loads((job_dir / "products.json").read_text())
        entries = [(item["category"], job_dir / Path(item["name"]).name) for item in product_list]
    except (OSError, ValueError, KeyError, TypeError) as error:
        inventory_error = str(error)

    for category, product in entries:
        if product.is_file():
            copied = _copy_atomic(product, diagnostic / product.name)
            retained_products.append({"category": category, "file": str(copied)})

    fallback_offset = job_dir / "OFFSET_LIST.fits"
    if not any(item["category"] == "OFFSET_LIST" for item in retained_products) and fallback_offset.is_file():
        copied = _copy_atomic(fallback_offset, diagnostic / fallback_offset.name)
        retained_products.append({"category": "OFFSET_LIST", "file": str(copied)})

    save(diagnostic.parent / "alignment-products.json", retained_products)
    offsets = [Path(item["file"]) for item in retained_products if item["category"] == "OFFSET_LIST"]
    retained_offset = offsets[0] if offsets else None
    figures = sorted(diagnostic.rglob("*.png"))
    base = {
        "offset_table": str(retained_offset) if retained_offset else None,
        "diagnostic_dir": str(diagnostic),
        "report_figure": str(figures[0]) if figures else None,
        "products": retained_products,
    }
    if inventory_error is not None and retained_offset is None:
        reason = f"Alignment product inventory is missing or unreadable: {inventory_error}"
        return False, base | {"status": "review_alignment", "failed_check": "unreadable_alignment_inventory",
                              "failed_checks": ["unreadable_alignment_inventory"], "reason": reason, "error": inventory_error}
    if retained_offset is None:
        reason = "Native alignment emitted no OFFSET_LIST FITS table."
        return False, base | {"status": "review_alignment", "failed_check": "missing_offset_table",
                              "failed_checks": ["missing_offset_table"], "reason": reason, "error": reason}

    try:
        with fits.open(retained_offset, memmap=True) as hdus:
            header, table = hdus[0].header, hdus[1].data
            if table is None:
                raise ValueError("OFFSET_LIST table HDU contains no data")
            raw_flag = header.get("ESO QC ALIGNMENT FLAG")
            flag = int(raw_flag) if isinstance(raw_flag, (int, np.integer)) and not isinstance(raw_flag, bool) else raw_flag
            raw_ssim = header.get("ESO QC SSIM")
            ssim = (float(raw_ssim) if isinstance(raw_ssim, (int, float, np.number))
                    and not isinstance(raw_ssim, bool) and np.isfinite(raw_ssim) else None)
            columns = {key.lower(): key for key in table.names}
            finite_offsets = bool(all(np.isfinite(table[columns[k]]).all() for k in ("ra_offset", "dec_offset")))
            rows = int(len(table))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
        reason = f"Could not read native OFFSET_LIST FITS table: {error}"
        return False, base | {"status": "review_alignment", "failed_check": "unreadable_offset_table",
                              "failed_checks": ["unreadable_offset_table"], "reason": reason, "error": str(error)}

    failed_checks = []
    if inventory_error is not None:
        failed_checks.append(f"unreadable_alignment_inventory ({inventory_error})")
    if rows != expected_rows:
        failed_checks.append(f"offset_rows={rows} (expected {expected_rows})")
    if not finite_offsets:
        failed_checks.append("non_finite_offsets")
    if flag != 1:
        failed_checks.append(f"ESO QC ALIGNMENT FLAG={flag!r} (expected 1)")
    if ssim is None or ssim < 0.5:
        failed_checks.append(f"ESO QC SSIM={ssim!r} (required >= 0.5)")

    acceptable = not failed_checks
    metrics = base | {
        "status": "use_native_offsets" if acceptable else "review_alignment",
        "alignment_flag": flag if isinstance(flag, (int, str)) or flag is None else str(flag),
        "minimum_ssim": ssim, "offset_rows": rows, "finite_offsets": finite_offsets,
    }
    if not acceptable:
        summary = "; ".join(failed_checks)
        metrics.update(failed_check=summary, failed_checks=failed_checks,
                       reason=f"Native alignment check failed: {summary}")
    return acceptable, metrics


def execute_workflow(client, submitted, *, shared, scratch, bundle, selected, version,
                     condor_id, poll_seconds=10, budget_seconds=5400):
    """Run submitted EDPS tasks, retain products on flagged alignment, or combine."""
    shared, scratch = Path(shared), Path(scratch)
    center = SkyCoord(*bundle["center_deg"], unit="deg")
    manifest_sha256 = hashlib.sha256((shared / "manifest.json").read_bytes()).hexdigest()
    jobs = {j.job_id: j.task_name for j in submitted.jobs}
    submitted_raw = {j.job_id: Path(j.input_files[0].name).name.removesuffix(".fits.fz").removesuffix(".fits")
                     for j in submitted.jobs if j.task_name == "preprocess_science"}
    object_exposures = {j.job_id: submitted_raw[j.input_job_ids[0]]
                        for j in submitted.jobs if j.task_name == "object"}
    alignment, = [j for j, task in jobs.items() if task == "alignment"]
    alignment_id = UUID(alignment)
    last = {}
    allowed_to_combine = False
    deadline = time.monotonic() + budget_seconds

    while time.monotonic() < deadline:
        states = {j: unwrap(client.get_job_status(j)).status.value for j in jobs}
        if states != last:
            print("NATIVE_STATUS", {state: dict(Counter(jobs[j] for j in jobs if states[j] == state))
                                    for state in set(states.values())}, flush=True)
            save(shared / "statuses.json", states)
            last = states
        if any(state in {"FAILED", "MISSING"} for state in states.values()):
            details = {j: unwrap(client.get_job_details(j)) for j in jobs}
            save(shared / "jobs.json", {j: d.model_dump(mode="json") for j, d in details.items()})
            _retain_native_logs(details, jobs, shared)
            raise RuntimeError(f"EDPS did not complete: {states}")
        if not allowed_to_combine:
            breakpoints = unwrap(client.list_breakpoints_state()).breakpoints
            if any(b.job_id == alignment and b.state.value == "STOPPED_ON_BREAKPOINT" for b in breakpoints):
                # The EDPS 1.8.1 inspection endpoint cannot serialize two
                # native integer alignment parameters. Read the emitted inventory
                # while the recipe is paused and verify its actual FITS output.
                acceptable, metrics = _inspect_alignment(
                    scratch / "products/MUSE/alignment" / alignment,
                    shared / "alignment", expected_rows=len(selected),
                )
                if bundle.get("retain_exposures"):
                    exposure_products = {}
                    for job_id, exposure_id in object_exposures.items():
                        detail = unwrap(client.get_job_details(job_id))
                        products = {}
                        for category in ("PIXTABLE_REDUCED", "IMAGE_FOV"):
                            source, = [Path(f.name) for f in detail.output_files if f.category == category]
                            path = _copy_atomic(source, shared / "exposures" / exposure_id / source.name)
                            products[category] = {"path": str(path), "bytes": path.stat().st_size}
                        exposure_products[exposure_id] = products
                    save(shared / "exposure-products.json", exposure_products)
                if not acceptable:
                    details = {j: unwrap(client.get_job_details(j)) for j in jobs}
                    save(shared / "jobs.json", {j: d.model_dump(mode="json") for j, d in details.items()})
                    _retain_native_logs(details, jobs, shared)
                    retained_dir = shared / "retained"
                    individuals, exposures = [], []
                    for job_id in sorted(object_exposures, key=object_exposures.get):
                        exposure_id = object_exposures[job_id]
                        output, = [Path(f.name) for f in details[job_id].output_files
                                   if f.category == "DATACUBE_FINAL"]
                        individuals.append(_copy_atomic(output, retained_dir / f"{exposure_id}-DATACUBE_FINAL.fits"))
                        exposures.append(exposure_id)
                    if (len(individuals) != len(selected)
                            or any(not path.is_file() or path.stat().st_size == 0 for path in individuals)):
                        raise RuntimeError("Retained individual OBJECT cubes are incomplete on shared storage")
                    if metrics["offset_table"] and not Path(metrics["offset_table"]).is_file():
                        raise RuntimeError("Retained OFFSET_LIST is missing from shared storage")

                    # Publish the pending review only after all retained products exist on shared storage.
                    cube_paths = [str(path) for path in individuals]
                    decision = metrics | {"exposures": exposures, "cube_paths": cube_paths}
                    save(shared / "alignment-decision.json", decision)
                    receipt = {
                        "status": "needs_review", "review_stage": "alignment",
                        "object_exposure_ids": exposures, "execution_host": bundle["host"],
                        "condor_job_id": condor_id, "manifest_sha256": manifest_sha256,
                        "edps_version": version, "target": "object_combination",
                        "cube_path": None, "cube_paths": cube_paths,
                        "offset_table": decision["offset_table"],
                        "alignment_evidence": str(shared / "alignment-decision.json"),
                        "alignment_products": str(shared / "alignment-products.json"),
                        "diagnostic_dir": decision["diagnostic_dir"],
                        "qa_path": None, "figure": decision["report_figure"], "edps_jobs": jobs,
                    }
                    save(shared / "handoff.json", receipt)
                    print("ALIGNMENT_REVIEW_PUBLISHED", decision["failed_check"], flush=True)
                    return receipt

                save(shared / "alignment-decision.json", metrics)
                unwrap(client.continue_execution(alignment_id))
                allowed_to_combine = True
                print("ALIGNMENT_RELEASED", metrics, flush=True)
        if all(state == "COMPLETED" for state in states.values()):
            break
        time.sleep(poll_seconds)
    else:
        raise TimeoutError("Native OB run exceeded its processing budget")

    details = {j: unwrap(client.get_job_details(j)) for j in jobs}
    save(shared / "jobs.json", {j: d.model_dump(mode="json") for j, d in details.items()})
    combination, = [j for j, task in jobs.items() if task == "object_combination"]
    products = shared / "retained"
    retained = {}
    for item in details[combination].output_files:
        if item.category in {"DATACUBE_FINAL", "DATACUBE_COMBINED", "IMAGE_FOV", "IMAGE_FOV_COMBINED"}:
            retained[item.category] = _copy_atomic(item.name, products / Path(item.name).name)
    cube, = [p for category, p in retained.items() if category.startswith("DATACUBE")]
    image, = [p for category, p in retained.items() if category.startswith("IMAGE_FOV")]
    coverage = assess(cube=cube, image=image, center=center, output=shared / "combined-qa",
                      window=bundle["window_angstrom"], aperture=bundle["aperture_arcsec"])
    actual = {Path(p).name.removesuffix(".fz").removesuffix(".fits") for p in coverage["progenitors"]}
    if not (actual == selected):
        raise RuntimeError(f"Unexpected combined cube progenitors: {sorted(actual)}")
    if not (coverage["positive_stat_and_finite_data_fraction"] > 0):
        raise RuntimeError("The combined cube has no finite science data with positive variance")
    with fits.open(cube, memmap=True) as h:
        if not (h[0].header.get("SPECSYS") == "BARYCENT"):
            raise RuntimeError("The combined cube must use a barycentric spectral frame")
    _retain_native_logs(details, jobs, shared)
    receipt = {
        "status": "succeeded", "object_exposure_ids": sorted(selected),
        "execution_host": bundle["host"], "condor_job_id": condor_id,
        "manifest_sha256": manifest_sha256, "edps_version": version,
        "target": "object_combination", "cube_path": str(cube), "image_path": str(image),
        "alignment_evidence": str(shared / "alignment-decision.json"),
        "qa_path": str(shared / "combined-qa/qa.json"),
        "figure": str(shared / "combined-qa/overview.png"), "edps_jobs": jobs,
    }
    save(shared / "handoff.json", receipt)
    print("COMBINED_CUBE_READY", cube, flush=True)
    return receipt


if __name__ == "__main__":
    main()
