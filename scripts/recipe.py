"""Prepare and run one ESO recipe from a reviewed list of FITS inputs."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import time


def _save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def _products(receipt, output):
    """Check the product inventory reported by EsoRex."""
    entries = json.loads(receipt.read_text())
    if not isinstance(entries, list) or not entries:
        raise ValueError("EsoRex returned an empty or invalid product inventory")
    products = []
    seen = set()
    for entry in entries:
        name, category = entry["name"], entry["category"]
        path = (output / name).resolve()
        if not path.is_relative_to(output) or not path.is_file() or path in seen:
            raise ValueError(f"Invalid or duplicate EsoRex product: {name}")
        seen.add(path)
        products.append({"path": str(path), "category": category})
    return products


def run(recipe, inputs, parameters, directory, *, esorex="esorex",
        configuration=None, execute=False, job_id=None):
    """Prepare an inspectable EsoRex run and optionally execute it.

    Parameters
    ----------
    recipe : str
        Installed ESO recipe name, for example ``muse_create_sky``.
    inputs : iterable of dict
        Reviewed entries with ``path`` on the execution machine and ESO
        ``category``. Multiple files can share a category.
    parameters : mapping
        Recipe parameter names and values in ESO's native units.
    directory : path-like
        New run directory whose parent already exists.
    esorex : path-like, optional
        EsoRex executable on the execution machine. Defaults to ``esorex``
        from PATH.
    configuration : path-like, optional
        Existing EsoRex recipe configuration file, if supplied.
    execute : bool, optional
        Execute the recipe after preparation. Defaults to a dry-run.
    job_id : str, optional
        EDPS plan job ID to record in the result for downstream stages.

    Returns
    -------
    dict
        Status (``prepared``, ``succeeded`` or ``failed``), command, input list,
        log paths, exit code, elapsed seconds and reported product paths.
        The same result is saved as ``result.json`` in the run directory.
        It records ``running`` while EsoRex is active.

    Raises
    ------
    FileNotFoundError, FileExistsError, ValueError
        A required path is missing, the run directory is already in use, or
        an input cannot be represented in an EsoRex SOF.
    """
    directory = Path(directory).resolve()
    output = directory / "products"
    sof = directory / "input.sof"
    receipt = directory / "products.json"
    console = directory / "console.log"
    executable = shutil.which(str(esorex))
    if executable is None:
        raise FileNotFoundError(f"Cannot find EsoRex: {esorex}")
    if not re.fullmatch(r"[A-Za-z0-9_]+", recipe):
        raise ValueError(f"Invalid EsoRex recipe name: {recipe}")

    # Check the explicit inputs before creating anything in the run directory.
    frames = []
    for item in inputs:
        path = Path(item["path"]).absolute()
        category = item["category"]
        if any(char.isspace() for char in str(path)) or not re.fullmatch(r"[A-Za-z0-9_]+", category):
            raise ValueError(f"Cannot write this frame to an EsoRex SOF: {path} {category}")
        if not path.is_file():
            raise FileNotFoundError(f"Missing {category} input: {path}")
        frames.append({"path": str(path), "category": category})
    if not frames:
        raise ValueError("An EsoRex recipe needs at least one input frame")

    command = [str(Path(executable).absolute()), "--suppress-link=true", "--check-sof-exist=true"]
    if configuration is not None:
        config = Path(configuration).absolute()
        if not config.is_file():
            raise FileNotFoundError(f"Missing EsoRex recipe configuration: {config}")
        command.append(f"--recipe-config={config}")
    command.extend([f"--output-dir={output}", f"--log-dir={directory}",
                    "--log-file=esorex.log", f"--products-sof={receipt}", recipe])
    command.extend(f"--{name}={value}" for name, value in parameters.items())
    command.append(str(sof))

    # Claim a fresh directory so attempts cannot overwrite one another.
    directory.mkdir()
    sof.write_text("".join(f"{item['path']} {item['category']}\n" for item in frames))
    result = {
        "status": "prepared", "recipe": recipe, "directory": str(directory),
        "inputs": frames, "parameters": dict(parameters), "command": command,
        "sof": str(sof), "console_log": str(console), "esorex_log": str(directory / "esorex.log"),
        "exit_code": None, "wall_seconds": None, "products": [],
    }
    if job_id is not None:
        result["job_id"] = job_id
    report = directory / "result.json"
    _save(report, result)
    if not execute:
        return result

    output.mkdir()
    result["status"] = "running"
    _save(report, result)
    started = time.monotonic()
    try:
        with console.open("w") as log:
            process = subprocess.run(command, cwd=directory, stdout=log, stderr=subprocess.STDOUT)
        result["exit_code"] = process.returncode
        if process.returncode:
            result["error"] = f"EsoRex exited with code {process.returncode}"
        else:
            result["products"] = _products(receipt, output)
    except (OSError, ValueError, KeyError, TypeError) as error:
        result["error"] = str(error)
    result["status"] = "failed" if "error" in result else "succeeded"
    result["wall_seconds"] = time.monotonic() - started
    _save(report, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe")
    parser.add_argument("plan", type=Path, help="Reviewed JSON with inputs and parameters")
    parser.add_argument("directory", type=Path, help="New directory for this attempt")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    if plan.get("recipe", args.recipe) != args.recipe:
        parser.error("The requested recipe does not match the reviewed plan")
    result = run(args.recipe, plan["inputs"], plan["parameters"], args.directory,
                 esorex=plan.get("esorex", "esorex"), configuration=plan.get("configuration"),
                 execute=args.execute, job_id=plan.get("job_id"))
    print(json.dumps(result, indent=2))
    raise SystemExit(1 if result["status"] == "failed" else 0)
