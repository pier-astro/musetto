"""Read HTCondor job outcomes and locate their artifacts from the Mac."""

import json
from pathlib import PurePosixPath
import re
import shlex
import subprocess

_FIELDS = (
    "ClusterId", "ProcId", "JobStatus", "ExitCode", "ExitBySignal", "ExitSignal",
    "HoldReason", "RemoveReason", "Iwd", "UserLog", "Out", "Err",
    "MusettoInventory", "MusettoDataset",
)
_STATES = {
    1: "queued",
    2: "running",
    3: "removed",
    4: "completed",
    5: "held",
    6: "transferring_output",
    7: "suspended",
}


def _read(command, job, host, timeout):
    args = [command, job, "-json", "-attributes", ",".join(_FIELDS)]
    if host is not None:
        args = ["ssh", "-o", "BatchMode=yes", "--", host, shlex.join(args)]
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True)
        records = json.loads(result.stdout) if result.stdout.strip() else []
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"{command} failed for job {job}: {error.stderr.strip()}") from error
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise RuntimeError(f"Could not read {command} for job {job}: {error}") from error
    if not isinstance(records, list):
        raise RuntimeError(f"Unexpected {command} response for job {job}.")
    if not records:
        return None
    cluster, process = map(int, job.split("."))
    if (len(records) != 1 or not isinstance(records[0], dict)
            or (records[0].get("ClusterId"), records[0].get("ProcId")) != (cluster, process)):
        raise RuntimeError(f"Unexpected job identity in {command} response for {job}.")
    return records[0]


def status(job, *, host="htc-fe", timeout=20):
    """Get the scheduler state and artifact paths for one HTCondor job.

    Parameters
    ----------
    job : str or int
        Job ID in cluster.process form. A cluster number alone means process 0.
    host : str or None, optional
        SSH destination for the access node. Use None where HTCondor commands
        can run directly. The default is "htc-fe".
    timeout : float, optional
        Maximum time in seconds per scheduler query. The default is 20.

    Returns
    -------
    dict
        Job ID, state, source (queue or history), exit details and paths to
        the job log, stdout, stderr and expected download receipt when known.
        Paths refer to the job filesystem. A job absent from both sources
        has state "not_found".

    Raises
    ------
    ValueError
        The job ID has an invalid format.
    RuntimeError
        A scheduler query failed or returned an unexpected response.
    """
    job = str(job)
    if not re.fullmatch(r"[1-9][0-9]*(?:\.(?:0|[1-9][0-9]*))?", job):
        raise ValueError("Use an HTCondor job ID such as 104052 or 104052.0.")
    if "." not in job:
        job += ".0"

    # The queue holds current jobs; finished jobs normally move to history.
    record = _read("condor_q", job, host, timeout)
    source = "queue"
    if record is None:
        record = _read("condor_history", job, host, timeout)
        source = "history"
    if record is None:
        return dict(job=job, state="not_found", source=None, exit_code=None,
                    exit_signal=None, reason=None, log=None, stdout=None,
                    stderr=None, receipt=None)

    # A completed scheduler record still needs an exit check.
    code = record.get("JobStatus")
    state = _STATES.get(code, "unknown")
    exit_code = None
    exit_signal = None
    if code == 4:
        if record.get("ExitBySignal"):
            state = "failed"
            exit_signal = record.get("ExitSignal")
        else:
            exit_code = record.get("ExitCode")
            if type(exit_code) is int:
                state = "succeeded" if exit_code == 0 else "failed"
    reason = record.get("HoldReason") if code == 5 else None
    if code == 3:
        reason = record.get("RemoveReason")

    # Resolve relative log paths against the submitted working directory.
    directory = record.get("Iwd")
    paths = {}
    for name, field in [("log", "UserLog"), ("stdout", "Out"), ("stderr", "Err")]:
        path = record.get(field)
        paths[name] = str(PurePosixPath(directory) / path) if directory and path else path
    inventory, dataset = record.get("MusettoInventory"), record.get("MusettoDataset")
    receipt = None
    if inventory and dataset:
        receipt = str(PurePosixPath(dataset) / "metadata"
                      / f"{PurePosixPath(inventory).stem}.downloads.json")
    return dict(job=job, state=state, source=source, exit_code=exit_code,
                exit_signal=exit_signal, reason=reason, receipt=receipt, **paths)
