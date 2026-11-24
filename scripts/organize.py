"""Inspect the reduction tasks and calibration associations EDPS would use."""

import argparse
from configparser import ConfigParser
from importlib import import_module
import json
from pathlib import Path

from classify import _inputs


def _organize(paths, config, target):
    # Use the EDPS generator alone so preparation cannot start the executor.
    from edps.client.ProcessingRequest import ProcessingRequest
    from edps.client.RequestParameters import RequestParameters
    from edps.config.configuration import Configuration
    from edps.generator.LocalJobGenerator import LocalJobGenerator
    from edps.generator.assoc_util import RequestType
    from edps.generator.fits import FitsFileFactory

    settings = ConfigParser()
    with config.open() as stream:
        settings.read_file(stream)
    breakpoints = config.with_name("breakpoints.json")
    if not breakpoints.is_file():
        raise FileNotFoundError(f"Missing EDPS breakpoint snapshot: {breakpoints}")
    settings.set("generator", "breakpoints_url", str(breakpoints))

    workflow = import_module("muse.muse_wkf")
    workflow_dir = Path(workflow.__file__).resolve().parent
    generator = LocalJobGenerator(
        Configuration(settings), FitsFileFactory(),
        {workflow.__name__: str(workflow_dir)}, [],
    )
    # Ask EDPS for the selected task and the jobs it depends on.
    request = ProcessingRequest(
        workflow=workflow.__name__, inputs=[str(path) for path in paths], targets=[target],
        parameters=RequestParameters(workflow_parameter_set="science_parameters",
                                     recipe_parameter_set="science_parameters"),
    )
    result, _, _ = generator.create_jobs(request, RequestType.ORGANIZATION)
    return {
        "jobs": [job.model_dump(mode="json") for job in result.jobs_as_info],
        "incomplete_jobs": [job.model_dump(mode="json") for job in result.incomplete_jobs],
        "incomplete_groups": result.incomplete_groups,
        "files_with_no_jobs": result.files_with_no_jobs,
    }


def organize(manifest, *, root, config, target="object"):
    """Build an EDPS organisation report for review before reduction.

    Parameters
    ----------
    manifest : path-like
        Reviewed JSON inventory of staged FITS files and expected sizes.
    root : path-like
        Dataset directory on the execution machine.
    config : path-like
        EDPS application.properties used to resolve associations. The
        breakpoints.json snapshot must be next to the configuration.
    target : str, optional
        MUSE workflow task to prepare. The default, "object", prepares
        individual science products.

    Returns
    -------
    dict
        EDPS job descriptions with input and associated files, parent job IDs
        and association details, plus incomplete jobs and incomplete groups.
        EDPS lists files that did not generate jobs in ``files_with_no_jobs``;
        they may still appear as associated calibrations. The summary counts
        the jobs at the requested target.

    Raises
    ------
    ValueError
        A manifest entry is unsafe or its staged size differs.
    FileNotFoundError
        A staged input, configuration or breakpoint snapshot is missing.
    """
    paths = _inputs(manifest, root)
    result = _organize(list(paths), Path(config).resolve(), target)

    # Count jobs at the requested task separately from its prerequisites.
    target_jobs = sum(job["task_name"] == target for job in result["jobs"])
    missing = result["incomplete_jobs"] or result["incomplete_groups"]
    result["summary"] = {
        "target": target,
        "target_jobs": target_jobs,
        "incomplete_jobs": len(result["incomplete_jobs"]),
        "incomplete_groups": len(result["incomplete_groups"]),
        "files_with_no_jobs": len(result["files_with_no_jobs"]),
        "status": "review" if not target_jobs or missing else "organized",
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--target", default="object")
    args = parser.parse_args()
    report = organize(args.manifest, root=args.root, config=args.config, target=args.target)
    print(json.dumps(report, indent=2, allow_nan=False))
