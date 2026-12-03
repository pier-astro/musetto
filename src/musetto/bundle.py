"""Stage a reviewed native EDPS request and its worker on shared storage."""

import base64
import json
import math
from pathlib import Path, PurePosixPath

from .runs import _ssh


def prepare_bundle(*, plan, execution, request, dataset_root, center_deg,
                   window_angstrom=(8000, 8500), aperture_arcsec=(0.35, 1.3)):
    """Stage the validated four-OBJECT, dedicated-SKY MUSE worker over SSH.

    Parameters
    ----------
    plan : ReductionPlan
        Approved selection with an explicit remote job directory.
    execution : SSH
        Cluster workspace and the environment that provides EDPS and EsoRex.
    request : path-like
        Reviewed native EDPS request JSON for the same staged files.
    dataset_root : str
        Absolute cluster directory containing the manifest's FITS files.
    center_deg : pair of float
        ICRS right ascension and declination for the QA extraction, in degrees.
    window_angstrom : pair of float, optional
        Half-open air wavelength interval for coverage QA. Defaults to 8000–8500 Å.
    aperture_arcsec : pair of float, optional
        Inner and outer radii of the QA annulus. Defaults to 0.35–1.3 arcsec.

    Returns
    -------
    str
        Remote directory ready for ``run``. Repeating the call checks the
        exact staged files. A different bundle requires a different directory.
    """
    if not plan.job_dir or not execution.scheduler or not execution.environment:
        raise ValueError("Set the remote job directory, HTCondor resources and ESO environment")
    if execution.scheduler.cpus not in {16, 32}:
        raise ValueError("Request 16 or 32 CPUs for worker processes with eight threads each")
    workspace, job_dir, dataset = map(PurePosixPath, (execution.work_dir, plan.job_dir, dataset_root))
    if (any(not path.is_absolute() or ".." in path.parts for path in (workspace, job_dir, dataset))
            or job_dir == workspace or not job_dir.is_relative_to(workspace)):
        raise ValueError("Use absolute dataset and workspace paths and a job directory inside the workspace")

    files = _worker_files(plan=plan, request=request, dataset=dataset, host=execution.host,
                          cpus=execution.scheduler.cpus, center_deg=center_deg,
                          window_angstrom=window_angstrom, aperture_arcsec=aperture_arcsec)
    payload = json.dumps({name: base64.b64encode(data).decode("ascii") for name, data in files.items()})

    # Publish only a complete directory. A repeat compares the worker inputs
    # byte for byte and leaves any scheduler state and scientific output alone.
    publish = """
import base64
import json
from pathlib import Path
import sys
import tempfile

workspace = Path(sys.argv[1]).resolve(strict=True)
job = Path(sys.argv[2])
parent = job.parent.resolve(strict=True)
if not parent.is_relative_to(workspace) or job.is_symlink():
    sys.exit("Job directory must be inside the resolved execution workspace")
files = {name: base64.b64decode(data) for name, data in json.load(sys.stdin).items()}
with tempfile.TemporaryDirectory(prefix=".musetto-stage-", dir=parent) as temp:
    candidate = Path(temp) / "bundle"
    candidate.mkdir()
    for name, data in files.items():
        (candidate / name).write_bytes(data)
    (candidate / "worker.sh").chmod(0o700)
    if not job.exists():
        try:
            candidate.rename(job)
        except OSError:
            if not job.is_dir():
                raise
    if job.is_symlink() or any((job / name).is_symlink() or not (job / name).is_file()
                               or (job / name).read_bytes() != data for name, data in files.items()):
        sys.exit("Existing job directory has a different or incomplete bundle")
"""
    _ssh(execution, ["python3", "-c", publish, str(workspace), str(job_dir)], script=payload)
    return str(job_dir)


def _worker_files(*, plan, request, dataset, host, cpus, center_deg,
                  window_angstrom=(8000, 8500), aperture_arcsec=(0.35, 1.3)):
    """Validate the native request and collect its worker files for staging."""
    ra, dec = center_deg
    low, high = window_angstrom
    inner, outer = aperture_arcsec
    if (not all(map(math.isfinite, (ra, dec, low, high, inner, outer)))
            or not 0 <= ra < 360 or not -90 <= dec <= 90
            or not 0 < low < high or not 0 <= inner < outer):
        raise ValueError("Use a valid ICRS center and increasing wavelength and aperture intervals")
    manifest = plan.manifest.read_bytes()
    inventory = json.loads(manifest)
    objects = tuple(row["id"] for row in inventory["files"] if row["category"] == "OBJECT")
    sky_count = {"NFM-AO-N": 1, "WFM-NOAO-N": 2}.get(inventory["mode"])
    if (inventory["ob_id"] != plan.ob_id or sky_count is None
            or objects != plan.object_ids or len(objects) != 4
            or sum(row["category"] == "SKY" for row in inventory["files"]) != sky_count):
        raise ValueError("Expected four OBJECTs and the reviewed dedicated SKY count for this mode")
    request_bytes = Path(request).read_bytes()
    native = json.loads(request_bytes)
    expected_inputs = [str(dataset / row["path"]) for row in inventory["files"]]
    if (native.get("inputs") != expected_inputs or native.get("workflow") != "muse.muse_wkf"
            or native.get("targets") != ["object_combination"]
            or native.get("breakpoint_tasks") != ["alignment"]):
        raise ValueError("The reviewed EDPS request must match the staged files, target and alignment breakpoint")

    scripts = Path(__file__).resolve().parents[2] / "scripts"
    worker = b"""#!/bin/bash
set -euo pipefail
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=8 OMP_DYNAMIC=FALSE MPLBACKEND=Agg
export NO_PROXY=127.0.0.1,localhost
export XDG_RUNTIME_DIR="$_CONDOR_SCRATCH_DIR/adari"
mkdir -m 700 "$XDG_RUNTIME_DIR"
exec python -Bu edps_ob.py "$@"
"""
    files = {"manifest.json": manifest, "approved-request.json": request_bytes, "worker.sh": worker}
    files["bundle.json"] = json.dumps(
        dict(host=host, dataset_root=str(dataset), center_deg=center_deg,
             window_angstrom=window_angstrom, aperture_arcsec=aperture_arcsec,
             cpus=cpus, retain_exposures=inventory["mode"] == "WFM-NOAO-N"),
        allow_nan=False,
    ).encode()
    for name in ("edps_ob.py", "classify.py", "cube_qa.py", "scipost_first.py", "sky_model.py"):
        files[name] = (scripts / name).read_bytes()
    return files
