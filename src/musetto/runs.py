"""Find an existing reduction for a reviewed staged observation selection."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess

from .jobs import status

_ACTIVE_STATES = {"queued", "running", "transferring_output", "held", "suspended"}


class NoMatchingRun(LookupError):
    """Indicate that the supplied handoffs do not match the approved selection."""


@dataclass(frozen=True)
class HTCondor:
    """Set worker CPU, memory, disk and optional ClassAd requirements."""

    cpus: int
    memory: str
    disk: str
    requirements: str | None = None


@dataclass(frozen=True)
class SSH:
    """Identify the SSH host and absolute workspace that retain a reduction."""

    host: str
    work_dir: str
    environment: str | None = None
    scheduler: HTCondor | None = None


@dataclass(frozen=True)
class ReductionPlan:
    """Identify a combined product from a reviewed staged inventory."""

    manifest: Path
    ob_id: int
    object_ids: tuple[str, ...]
    receipts: tuple[Path, ...]
    job_dir: str | None = None


@dataclass(frozen=True)
class RunResult:
    """Expose the action, scheduler job and product paths to the notebook."""

    action: str
    status: str
    job_id: str
    cube_path: str | None
    qa_path: str | None
    figure: str | None


def prepare_reduction(*, manifest, ob_id, product, receipts=(), job_dir=None):
    """Prepare a combined-cube plan from one staged observation block.

    Parameters
    ----------
    manifest : path-like
        Reviewed staged inventory for this OB, including OBJECT exposure IDs.
    ob_id : int
        ESO observation block approved for processing.
    product : str
        Requested product. This prototype supports ``"combined_cube"``.
    receipts : iterable of path-like
        Candidate handoffs for retained products.
    job_dir : str, optional
        Remote directory containing the approved manifest and worker script.

    Returns
    -------
    ReductionPlan
        The manifest, approved OB, selected OBJECT IDs, and receipt paths.
    """
    manifest = Path(manifest).resolve()
    inventory = json.loads(manifest.read_text())
    if inventory.get("ob_id") != ob_id:
        raise ValueError("The approved OB does not match the staged manifest")
    if product != "combined_cube":
        raise ValueError("This prototype supports a combined cube")
    objects = tuple(entry["id"] for entry in inventory["files"] if entry["category"] == "OBJECT")
    if len(objects) < 2 or len(set(objects)) != len(objects):
        raise ValueError("Select at least two unique OBJECT exposures to combine")
    return ReductionPlan(manifest, ob_id, objects, tuple(Path(path).resolve() for path in receipts), job_dir)


def run(*, plan, execution, reopen=True):
    """Open an existing reduction or submit an approved staged HTCondor job.

    Parameters
    ----------
    plan : ReductionPlan
        Selection returned by ``prepare_reduction``.
    execution : SSH
        Host and workspace holding the reduction, with resources for submission.
    reopen : bool, optional
        Attach to an active run or reuse a completed run. Defaults to True.

    Returns
    -------
    RunResult
        The scheduler job and status, with product paths once the handoff is ready.
    """
    if not reopen:
        raise NotImplementedError("Use a separate approved job directory to start an independent run")
    try:
        receipt = _reopen(plan.manifest, plan.object_ids, plan.receipts, job_status=status,
                          execution=execution, target="object_combination", allow_active=True)
    except NoMatchingRun:
        if plan.job_dir is None or execution.scheduler is None:
            raise
        job, submitted = _submit_staged(plan, execution)
        if submitted:
            return RunResult("submitted", "submitted", job, None, None, None)
        scheduler = status(job, host=execution.host)
        if scheduler["state"] in _ACTIVE_STATES:
            return RunResult("attached", scheduler["state"], job, None, None, None)
        if scheduler["state"] != "succeeded" or scheduler["exit_code"] != 0:
            raise RuntimeError(f"HTCondor job {job} is {scheduler['state']}; QA is blocked")
        return _staged_handoff(plan, execution, job)
    state = receipt["scheduler"]["state"]
    job = receipt["condor_job_id"]
    if state in _ACTIVE_STATES:
        return RunResult(action="attached", status=state, job_id=job,
                         cube_path=None, qa_path=None, figure=None)
    if receipt["status"] == "submitted":
        return RunResult(action="attached", status="awaiting_handoff", job_id=job,
                         cube_path=None, qa_path=None, figure=None)
    return RunResult(action="reused", status="succeeded", job_id=job,
                     cube_path=receipt["cube_path"], qa_path=receipt.get("qa_path"),
                     figure=receipt.get("figure"))


def _ssh(execution, command, *, script=None):
    try:
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "--", execution.host, shlex.join(command)],
                                input=script, capture_output=True, text=True, timeout=30, check=True)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(error.stderr.strip() or "Remote job operation failed") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Could not confirm the remote job operation in {execution.work_dir}") from error
    return result.stdout


def _submit_staged(plan, execution):
    workspace, job_dir = map(PurePosixPath, (execution.work_dir, plan.job_dir))
    if (not workspace.is_absolute() or ".." in workspace.parts or ".." in job_dir.parts
            or not job_dir.is_relative_to(workspace) or job_dir == workspace):
        raise ValueError("Job directory must be inside the absolute execution workspace")
    resources = execution.scheduler
    if type(resources.cpus) is not int or resources.cpus <= 0:
        raise ValueError("Expected a positive HTCondor CPU count")
    if any(not re.fullmatch(r"[1-9][0-9]*(?:KB|MB|GB|TB)", value, re.I)
           for value in (resources.memory, resources.disk)):
        raise ValueError("Specify positive memory and disk sizes, such as 64GB")
    requirement = resources.requirements
    if requirement and any(char in requirement for char in "\r\n"):
        raise ValueError("HTCondor requirements must be on one line")
    launcher = "#!/bin/bash\nset -euo pipefail\n"
    if execution.environment:
        if not PurePosixPath(execution.environment).is_absolute():
            raise ValueError("The remote environment script needs an absolute path")
        launcher += f"source {shlex.quote(execution.environment)}\n"
    launcher += "exec ./worker.sh\n"
    description = f"""universe = vanilla
executable = .musetto-submit/launcher.sh
output = worker.$(Cluster).$(Process).out
error = worker.$(Cluster).$(Process).err
log = worker.$(Cluster).log
request_cpus = {resources.cpus}
request_memory = {resources.memory}
request_disk = {resources.disk}
should_transfer_files = NO
getenv = false
environment = "PATH=/usr/local/bin:/usr/bin:/bin MUSETTO_CONDOR_ID=$(Cluster).$(Process)"
"""
    if requirement:
        description += f"requirements = {requirement}\n"
    description += "queue 1\n"
    fingerprint = hashlib.sha256(plan.manifest.read_bytes()).hexdigest()
    # Claim the remote run directory before calling the scheduler. An empty
    # reservation after an interrupted submission blocks a blind second submit.
    script = """set -eu
cd "$1"
if ! test -f manifest.json || ! test -x worker.sh; then
    echo "Expected staged manifest.json and executable worker.sh in $1" >&2
    exit 1
fi
checksum=$(sha256sum < manifest.json)
if [ "${checksum%% *}" != "$2" ]; then
    echo "Staged manifest differs from the approved inventory" >&2
    exit 1
fi
if test -s .musetto-submit/job-id; then
    if ! test -f .musetto-submit/manifest-sha256 || [ "$(cat .musetto-submit/manifest-sha256)" != "$2" ]; then
        echo "This job directory is reserved for a different or unconfirmed manifest" >&2
        exit 1
    fi
    printf 'attached '
    cat .musetto-submit/job-id
    exit 0
fi
if ! mkdir .musetto-submit 2>/dev/null; then
    echo "Submission is in progress or unconfirmed in $1/.musetto-submit" >&2
    exit 1
fi
printf '%s\\n' "$2" > .musetto-submit/manifest-sha256
printf '%s' "$3" > .musetto-submit/launcher.sh
chmod u+x .musetto-submit/launcher.sh
printf '%s' "$4" > .musetto-submit/job.sub
condor_submit -terse .musetto-submit/job.sub > .musetto-submit/submission.txt
mv .musetto-submit/submission.txt .musetto-submit/job-id
printf 'submitted '
cat .musetto-submit/job-id
"""
    output = _ssh(execution, ["/bin/sh", "-s", "--", str(job_dir), fingerprint, launcher, description], script=script)
    match = re.fullmatch(r"(attached|submitted) ([1-9][0-9]*\.0)\s+-\s+\2", output.strip())
    if not match:
        raise RuntimeError(f"Unexpected scheduler receipt in {job_dir}/.musetto-submit/job-id")
    return match[2], match[1] == "submitted"


def _validate_handoff_identity(handoff, job, object_ids):
    ids = handoff.get("object_exposure_ids")
    if (not isinstance(ids, list) or not all(isinstance(eid, str) for eid in ids)
            or handoff.get("condor_job_id") != job
            or handoff.get("target") != "object_combination"
            or sorted(ids) != sorted(object_ids)):
        raise ValueError(f"Completed handoff does not match the approved plan for job {job}")


def _staged_handoff(plan, execution, job):
    job_dir = PurePosixPath(plan.job_dir)
    path = shlex.quote(str(job_dir / "handoff.json"))
    raw = _ssh(execution, ["/bin/sh", "-c", f"if test -f {path}; then cat {path}; fi"])
    if not raw:
        return RunResult("attached", "awaiting_handoff", job, None, None, None)
    handoff = json.loads(raw)
    _validate_handoff_identity(handoff, job, plan.object_ids)
    if handoff.get("status") == "needs_review":
        cubes = handoff.get("cube_paths") or []
        if not cubes:
            raise ValueError(f"Pending review handoff lacks retained cubes for job {job}")
        for value in (*cubes, handoff.get("offset_table"), handoff.get("figure")):
            if value:
                product = PurePosixPath(value)
                if ".." in product.parts or product == job_dir or not product.is_relative_to(job_dir):
                    raise ValueError("Handoff product lies outside the approved job directory")
        return RunResult("attached", "needs_review", job, None, None, None)
    if handoff.get("status") != "succeeded" or not handoff.get("cube_path"):
        raise ValueError(f"Completed handoff does not match the approved plan for job {job}")
    for field in ("cube_path", "qa_path", "figure"):
        if value := handoff.get(field):
            product = PurePosixPath(value)
            if ".." in product.parts or product == job_dir or not product.is_relative_to(job_dir):
                raise ValueError(f"Handoff {field} lies outside the approved job directory")
    return RunResult("reused", "succeeded", job, handoff["cube_path"], handoff.get("qa_path"), handoff.get("figure"))


def reopen(manifest, object_ids, receipts, *, job_status=status):
    """Return the retained products for a matching successful scheduler job.

    Parameters
    ----------
    manifest : path-like
        Reviewed inventory with archive IDs and science categories.
    object_ids : iterable of str
        Unique OBJECT archive IDs selected for this product.
    receipts : iterable of path-like
        Candidate native reduction handoffs with the SHA256 of the manifest.
    job_status : callable, optional
        Scheduler lookup accepting a job ID and host. Defaults to HTCondor.

    Returns
    -------
    dict
        Matching handoff with current scheduler status.

    Raises
    ------
    ValueError
        The selection is invalid, ambiguous, or lacks a cube in its handoff.
    LookupError
        There is no matching handoff.
    RuntimeError
        The scheduler job failed or has not completed successfully.
    """
    return _reopen(manifest, object_ids, receipts, job_status=job_status)


def _reopen(manifest, object_ids, receipts, *, job_status, execution=None, target=None,
            allow_active=False):
    manifest_bytes = Path(manifest).read_bytes()
    files = json.loads(manifest_bytes)["files"]
    fingerprint = hashlib.sha256(manifest_bytes).hexdigest()
    allowed = {entry["id"] for entry in files if entry["category"] == "OBJECT"}
    selected = tuple(object_ids)
    if not selected or len(set(selected)) != len(selected) or set(selected) - allowed:
        raise ValueError("Select unique OBJECT IDs from the reviewed manifest")
    workspace = None if execution is None else PurePosixPath(execution.work_dir)
    if workspace is not None and (not workspace.is_absolute() or ".." in workspace.parts):
        raise ValueError("Execution work_dir must be an absolute workspace path")
    candidates = []
    for path in receipts:
        receipt = json.loads(Path(path).read_text())
        recorded = receipt.get("object_exposure_ids") or [receipt.get("object_exposure_id")]
        if target is not None and receipt.get("target") != target:
            continue
        if execution is not None:
            location = PurePosixPath(receipt.get("cube_path") or receipt.get("run_dir") or ".")
            if (receipt.get("execution_host") != execution.host or ".." in location.parts
                    or not location.is_relative_to(workspace) or location == workspace):
                continue
        if receipt.get("manifest_sha256") == fingerprint and set(recorded) == set(selected):
            candidates.append(receipt)
    if not candidates:
        raise NoMatchingRun("No existing reduction matches the reviewed manifest and selected OBJECT IDs")
    if len(candidates) != 1:
        raise ValueError("More than one reduction matches; select a specific handoff")
    receipt, = candidates
    complete = receipt["status"] == "succeeded" and receipt.get("cube_path")
    registered = allow_active and receipt["status"] == "submitted"
    if not (complete or registered):
        raise ValueError("The matching handoff has no successful retained cube")
    job = receipt["condor_job_id"]
    scheduler = job_status(job, host=receipt["execution_host"])
    active = allow_active and scheduler["state"] in _ACTIVE_STATES
    succeeded = scheduler["state"] == "succeeded" and scheduler["exit_code"] == 0
    if scheduler["job"] != job or not (active or succeeded):
        raise RuntimeError(f"HTCondor job {job} is {scheduler['state']}; QA is blocked")
    return receipt | {"scheduler": scheduler}
