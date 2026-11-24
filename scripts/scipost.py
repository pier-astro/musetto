"""Prepare one NFM OBJECT recipe with a dedicated SKY model."""

import argparse
import json
import math
from pathlib import Path

from scipost_first import CALIBRATIONS, PARAMETERS


def plan(organization, job_id, object_result, sky_result):
    """Combine the two EDPS predecessor results into a scipost input plan.

    Parameters
    ----------
    organization : dict
        EDPS organization report for the NFM observation.
    job_id : str
        EDPS job ID of the individual OBJECT task.
    object_result, sky_result : dict
        Successful recipe receipts with the EDPS job ID, status and
        categorized product paths for OBJECT preprocessing and SKY modelling.

    Returns
    -------
    dict
        Recipe, EDPS job IDs, reviewed input paths with their ESO categories,
        and explicit recipe parameters for the dedicated SKY route.

    Raises
    ------
    ValueError
        The selected job is outside the NFM baseline or its dependencies,
        settings or required products are missing or inconsistent.
    """
    jobs = organization["jobs"]
    selected = [job for job in jobs if job["job_id"] == job_id]
    if len(selected) != 1:
        raise ValueError(f"Expected one EDPS job for {job_id}")
    job = selected[0]
    recipe = "muse_scipost"
    if (not job["complete"] or job["task_name"] != "object" or job["command"] != recipe
            or job["setup"].get("ins.mode") != "NFM-AO-N"):
        raise ValueError(f"Expected a complete NFM-AO-N OBJECT task: {job_id}")
    if job["input_files"] or job["input_filter"] or job["input_map"]:
        raise ValueError("Unexpected EDPS input rules for the OBJECT task")

    # Bind each receipt to the upstream job EDPS selected for this exposure.
    predecessors = (
        (object_result, "input_job_ids", "preprocess_science", "muse_scibasic"),
        (sky_result, "associated_job_ids", "sky", "muse_create_sky"),
    )
    for result, dependency, task, command in predecessors:
        parent_id = result["job_id"]
        parents = [parent for parent in jobs if parent["job_id"] == parent_id]
        if (job[dependency] != [parent_id] or result["status"] != "succeeded"
                or result["recipe"] != command or len(parents) != 1
                or parents[0]["task_name"] != task or not parents[0]["complete"]):
            raise ValueError(f"The OBJECT requires its successful EDPS {task} receipt")

    calibs = job["associated_files"]
    if sorted(frame["category"] for frame in calibs) != sorted(CALIBRATIONS):
        raise ValueError("Expected one of each scipost calibration in the EDPS plan")
    calibrations = {frame["category"]: frame["name"] for frame in calibs}
    sky_categories = ("SKY_LINES", "SKY_CONTINUUM")
    model = [item for item in sky_result["products"] if item["category"] in sky_categories]
    if sorted(item["category"] for item in model) != sorted(sky_categories):
        raise ValueError("Expected one SKY_LINES and one SKY_CONTINUUM product")
    skies = {item["category"]: item["path"] for item in model}
    tables = [item for item in object_result["products"] if item["category"] == "PIXTABLE_OBJECT"]
    if len(tables) != 24:
        raise ValueError("Expected 24 OBJECT pixel tables")

    inputs = [{"path": calibrations[category], "category": category} for category in CALIBRATIONS]
    inputs.extend({"path": skies[category], "category": category} for category in sky_categories)
    inputs.extend(sorted(tables, key=lambda item: item["path"]))
    if len({Path(item["path"]).resolve() for item in inputs}) != len(inputs):
        raise ValueError("Duplicate FITS paths across the scipost input list")

    # Preserve the reviewed NFM sampling and save the SKY diagnostics for QA.
    prefix = f"muse.{recipe}."
    raw = job["parameters"]["recipe_parameters"]
    expected = {"save", "format", "skymodel_fraction", "skymethod", "lambdamin", "lambdamax", "autocalib"}
    if set(raw) != {prefix + name for name in expected}:
        raise ValueError(f"Unexpected EDPS scipost recipe settings: {raw}")
    overrides = {name.removeprefix(prefix): value for name, value in raw.items()}
    for name in ("format", "skymethod", "autocalib"):
        if overrides[name] != PARAMETERS[name]:
            raise ValueError(f"Unexpected EDPS scipost setting: {name}={overrides[name]}")
    low, high = float(overrides["lambdamin"]), float(overrides["lambdamax"])
    if not math.isfinite(low) or not math.isfinite(high) or not 0 < low < high:
        raise ValueError("Expected increasing finite scipost wavelength limits")
    fraction = float(overrides["skymodel_fraction"])
    if not 0 < fraction <= 1:
        raise ValueError("Expected a scipost sky fraction between 0 and 1")
    parameters = PARAMETERS | overrides | {"save": PARAMETERS["save"], "skymodel_fraction": fraction}
    return {"recipe": recipe, "job_id": job_id, "object_job_id": object_result["job_id"],
            "sky_job_id": sky_result["job_id"], "inputs": inputs, "parameters": parameters,
            "edps_overrides": overrides}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("organization", type=Path)
    parser.add_argument("job_id")
    parser.add_argument("object_result", type=Path)
    parser.add_argument("sky_result", type=Path)
    args = parser.parse_args()
    report = plan(json.loads(args.organization.read_text()), args.job_id,
                  json.loads(args.object_result.read_text()), json.loads(args.sky_result.read_text()))
    print(json.dumps(report, indent=2, allow_nan=False))
