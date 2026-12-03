"""Execute a reviewed EDPS reduction in a local run directory."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, mkdtemp

from .bundle import _worker_files


def run_local(*, plan, request, dataset_root, work_dir, environment, center_deg,
              cpus=8, preview=False):
    """Run the native worker synchronously and keep its published products.

    Parameters
    ----------
    plan : ReductionPlan
        Approved observation block from ``prepare_reduction``.
    request : path-like
        Reviewed native EDPS request with absolute local FITS paths.
    dataset_root : path-like
        Local directory containing the staged FITS inventory.
    work_dir : path-like
        Local parent directory for run products and temporary scratch.
    environment : path-like
        Bash script setting up EDPS, EsoRex, Python and EDPS_CONFIG_DIR.
    center_deg : pair of float
        ICRS right ascension and declination of the QA aperture, in degrees.
    cpus : int, optional
        Requested thread capacity, in multiples of eight. Defaults to eight,
        which runs one EDPS process at a time.
    preview : bool, optional
        Organize inputs without running scientific recipes. Defaults to False.

    Returns
    -------
    dict
        Local run directory, log path, status, and preview or product paths.

    Raises
    ------
    ValueError
        If the configuration or reviewed request is inconsistent.
    RuntimeError
        If the worker exits unsuccessfully or its result is missing.
    """
    if type(cpus) is not int or cpus < 8 or cpus % 8:
        raise ValueError("Set cpus to a positive multiple of eight")
    environment = Path(environment).expanduser().resolve(strict=True)
    if not environment.is_file():
        raise ValueError("The ESO environment must be a readable Bash script")
    dataset = Path(dataset_root).expanduser().resolve(strict=True)
    files = _worker_files(plan=plan, request=request, dataset=dataset, host="localhost",
                          cpus=cpus, center_deg=center_deg)
    workspace = Path(work_dir).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    run_dir = Path(mkdtemp(prefix=f"ob{plan.ob_id}-local-", dir=workspace))
    for name, content in files.items():
        (run_dir / name).write_bytes(content)

    log_path = run_dir / "worker.log"
    command = ["bash", "-c", 'source "$1" && exec bash ./worker.sh "${@:2}"',
               "musetto-local", str(environment)]
    if preview:
        command.append("--preview")
    with TemporaryDirectory(prefix=".scratch-", dir=run_dir) as scratch, log_path.open("w") as log:
        env = os.environ | {"_CONDOR_SCRATCH_DIR": scratch, "MUSETTO_CONDOR_ID": run_dir.name}
        result = subprocess.run(command, cwd=run_dir, env=env, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"Local EDPS worker exited with code {result.returncode}. See {log_path}")

    output = {"run_id": run_dir.name, "run_dir": str(run_dir), "log_path": str(log_path)}
    report = run_dir / ("preview.json" if preview else "handoff.json")
    if not report.is_file():
        raise RuntimeError(f"Missing local worker result {report}. See {log_path}")
    if preview:
        return output | {"status": "previewed", "preview_path": str(report)}
    return output | json.loads(report.read_text())
