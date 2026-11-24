"""Prepare one EDPS scibasic task that uses staged raw and master FITS inputs."""

import argparse
import json
from pathlib import Path

from astropy.io import fits

from scibasic_pilot import CALIBRATIONS, PARAMETERS, calibration_check


def plan(organization, job_id):
    """Check the selected EDPS task and prepare its scibasic recipe plan.

    Parameters
    ----------
    organization : dict
        EDPS organization report for files visible on the execution machine.
    job_id : str
        EDPS job ID for one OBJECT or SKY preprocessing task.

    Returns
    -------
    dict
        Recipe name, EDPS job ID, verified FITS paths and ESO categories,
        and explicit preprocessing parameters.

    Raises
    ------
    ValueError
        The task needs unsupported dependencies or has incompatible inputs
        or settings.
    FileNotFoundError
        A staged FITS input is missing.
    """
    selected = [job for job in organization["jobs"] if job["job_id"] == job_id]
    if len(selected) != 1:
        raise ValueError(f"Expected one EDPS job for {job_id}")
    job = selected[0]
    roles = {"preprocess_science": "OBJECT", "preprocess_sky": "SKY"}
    role = roles.get(job["task_name"])
    recipe = "muse_scibasic"
    if not job["complete"] or role is None or job["command"] != recipe:
        raise ValueError(f"Expected a complete EDPS scibasic job: {job_id}")
    if job["input_job_ids"] or job["associated_job_ids"] or job["input_map"]:
        raise ValueError("This scibasic plan requires staged calibrations")
    if job["input_filter_mode"] != "REJECT" or job["input_filter"] != ["ARC_RED_LAMP"]:
        raise ValueError("Unexpected EDPS scibasic input filter")
    if [frame["category"] for frame in job["input_files"]] != [role]:
        raise ValueError(f"Expected exactly one raw {role} input")

    calibrations = job["associated_files"]
    categories = sorted(frame["category"] for frame in calibrations)
    if categories not in (sorted(CALIBRATIONS), sorted(CALIBRATIONS + ["BADPIX_TABLE"])):
        raise ValueError("Expected the staged master calibrations and at most one BADPIX_TABLE")

    # Keep the reviewed overscan and require the EDPS settings for all 24 IFUs.
    prefix = f"muse.{recipe}."
    overrides = job["parameters"]["recipe_parameters"]
    if ({key: str(value).lower() for key, value in overrides.items()}
            != {prefix + "nifu": "-1", prefix + "merge": "true"}):
        raise ValueError(f"Unexpected EDPS scibasic settings: {overrides}")
    science = fits.getheader(job["input_files"][0]["name"])
    if science.get("ESO DPR TYPE") != role:
        raise ValueError(f"Expected a raw {role} FITS header")
    for frame in calibrations:
        category = frame["category"]
        header = fits.getheader(frame["name"])
        if category == "BADPIX_TABLE":
            if header.get("ESO PRO CATG") != category:
                raise ValueError(f"Expected a BADPIX_TABLE FITS header: {frame['name']}")
        else:
            calibration_check(science, header, category)
    frames = [{"path": frame["name"], "category": frame["category"]}
              for frame in job["input_files"] + calibrations]
    return {"recipe": recipe, "job_id": job_id, "inputs": frames,
            "parameters": PARAMETERS.copy()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("organization", type=Path)
    parser.add_argument("job_id")
    args = parser.parse_args()
    report = plan(json.loads(args.organization.read_text()), args.job_id)
    print(json.dumps(report, indent=2, allow_nan=False))
