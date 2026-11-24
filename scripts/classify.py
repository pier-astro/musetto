"""Classify the reviewed FITS inventory with the installed ESO MUSE rules."""

import argparse
from collections import defaultdict
from configparser import ConfigParser
import json
from pathlib import Path


def _classify(paths):
    # Import EDPS on the machine that has the ESO workflow installed.
    from edps.config.configuration import Configuration
    from edps.generator.classifier import Classifier
    from edps.generator.fits import FitsFileFactory
    from edps.generator.workflow_manager import WorkflowManager

    workflow = WorkflowManager(Configuration(ConfigParser())).get_workflow("muse.muse_wkf")
    files = Classifier.parse_and_classify(
        FitsFileFactory(), paths, workflow.get_keywords(), workflow.classification_rules,
    )
    return [(file.get_path(), file.classification) for file in files]


def _inputs(manifest, root):
    """Validate staged paths before passing the requested inventory to EDPS."""
    root = Path(root).resolve()
    entries = json.loads(Path(manifest).read_text())["files"]
    if not entries:
        raise ValueError("The manifest has no files to classify.")

    # Restrict classification to explicit, staged inputs from the inventory.
    paths = {}
    for entry in entries:
        relative = Path(entry["path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or path == root or not path.is_relative_to(root):
            raise ValueError(f"Input outside dataset: {path}")
        if path in paths:
            raise ValueError(f"Duplicate input path: {path}")
        if not path.is_file():
            raise FileNotFoundError(f"Missing input FITS: {path}")
        if path.stat().st_size != entry["size_bytes"]:
            raise ValueError(f"Input size differs from manifest: {path}")
        paths[path] = entry
    return paths


def classify(manifest, *, root):
    """Show which categories EDPS assigns to the intended reduction inputs.

    Parameters
    ----------
    manifest : path-like
        Reviewed JSON file inventory. Each entry identifies a FITS file by ID,
        relative path, category and expected size in bytes.
    root : path-like
        Directory containing the staged FITS files on the execution machine.

    Returns
    -------
    list of dict
        One record per input with its archive ID, relative path, manifest
        category and EDPS categories. Status identifies classified files,
        files that match no rule, and files absent from the EDPS result.

    Raises
    ------
    ValueError
        The inventory is empty, a destination is invalid, or a file size differs.
    FileNotFoundError
        An input from the manifest is missing.
    RuntimeError
        EDPS returned a file outside the reviewed inventory.
    """
    paths = _inputs(manifest, root)

    # EDPS can return several rule matches for the same FITS file.
    categories = defaultdict(set)
    for filename, category in _classify(list(paths)):
        path = Path(filename).resolve()
        if path not in paths:
            raise RuntimeError(f"Unexpected EDPS input: {path}")
        matches = categories[path]
        if category is not None:
            matches.add(category)

    # Report every inventory entry, including those the classifier did not read.
    records = []
    for path, entry in paths.items():
        if path not in categories:
            status = "not_read"
        elif not categories[path]:
            status = "unclassified"
        else:
            status = "classified"
        records.append({
            "id": entry["id"],
            "path": entry["path"],
            "manifest_category": entry["category"],
            "edps_categories": sorted(categories.get(path, ())),
            "status": status,
        })
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(classify(args.manifest, root=args.root), indent=2))
