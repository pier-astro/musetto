"""Translate one EDPS SKY task into a reviewed EsoRex input plan."""

import argparse
import json
from pathlib import Path

from sky_model import CATEGORIES, PARAMETERS


def plan(organization, job_id, previous):
    """Build a `muse_create_sky` plan from EDPS and the SKY preprocessing result.

    Parameters
    ----------
    organization : dict
        EDPS organization report containing the selected job and its parent.
    job_id : str
        EDPS job ID for the dedicated SKY model.
    previous : dict
        Successful preprocessing result with its EDPS job ID, status, and
        product paths and ESO categories.

    Returns
    -------
    dict
        Recipe, EDPS job IDs, explicitly categorized inputs, and ESO recipe
        settings. Paths refer to the execution machine.

    Raises
    ------
    ValueError
        A required job, calibration or SKY pixel table is missing or ambiguous.
    """
    jobs = organization["jobs"]
    selected = [job for job in jobs if job["job_id"] == job_id]
    if len(selected) != 1:
        raise ValueError(f"Expected one EDPS job for {job_id}")
    job = selected[0]
    recipe = "muse_create_sky"
    if not job["complete"] or job["task_name"] != "sky" or job["command"] != recipe:
        raise ValueError(f"Expected a complete EDPS SKY model job: {job_id}")

    # Identify the exact preprocessing job whose pixel tables belong to this SKY.
    parent_id = previous["job_id"]
    parents = [parent for parent in jobs if parent["job_id"] == parent_id]
    if (job["input_job_ids"] != [parent_id] or job["associated_job_ids"]
            or len(parents) != 1 or parents[0]["task_name"] != "preprocess_sky"
            or not parents[0]["complete"] or previous["status"] != "succeeded"):
        raise ValueError("The SKY model requires its successful EDPS preprocessing job")
    if job["input_files"] or job["input_filter"] or job["input_map"]:
        raise ValueError("Unexpected EDPS input rules for the dedicated SKY model")
    tables = [product for product in previous["products"] if product["category"] == "PIXTABLE_SKY"]
    if len(tables) != 24 or len({Path(product["path"]).resolve() for product in tables}) != 24:
        raise ValueError("Expected 24 distinct SKY pixel tables")
    # EsoRex can report IFUs in completion order. Use a stable order for the next recipe.
    tables.sort(key=lambda product: product["path"])

    # Check the direct calibrations, then carry over the EDPS recipe overrides.
    calibrations = [{"path": entry["name"], "category": entry["category"]}
                    for entry in job["associated_files"]]
    if sorted(entry["category"] for entry in calibrations) != sorted(CATEGORIES):
        raise ValueError("Expected one EXTINCT_TABLE, STD_RESPONSE, LSF_PROFILE and SKY_LINES")
    overrides = job["parameters"]["recipe_parameters"]
    prefix = f"muse.{recipe}."
    if set(overrides) != {prefix + "lambdamin", prefix + "lambdamax"}:
        raise ValueError(f"Unexpected EDPS SKY recipe settings: {overrides}")
    parameters = PARAMETERS | {name.removeprefix(prefix): float(value)
                              for name, value in overrides.items()}
    return {"recipe": recipe, "job_id": job_id, "parent_job_id": parent_id,
            "inputs": tables + calibrations, "parameters": parameters}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("organization", type=Path)
    parser.add_argument("job_id")
    parser.add_argument("previous", type=Path, help="Verified SKY preprocessing result")
    args = parser.parse_args()
    report = plan(json.loads(args.organization.read_text()), args.job_id,
                  json.loads(args.previous.read_text()))
    print(json.dumps(report, indent=2, allow_nan=False))
