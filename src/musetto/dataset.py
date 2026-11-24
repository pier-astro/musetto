"""Prepare a reviewable MUSE file inventory from an explicit selection."""

from collections import Counter
import json
import math
from pathlib import Path

import pandas as pd


def plan(inventory, *, root, selected=None):
    """Show which files a selected reduction needs and where they will live.

    Parameters
    ----------
    inventory : path-like
        JSON file inventory with IDs, categories, relative paths and sizes in
        bytes. Archive inventories include per-exposure associations and URLs.
        An inventory of user-supplied files can omit URLs for local inputs.
    root : path-like
        Directory containing the files or their planned destinations. For a new
        archive dataset this is typically the target/proposal directory.
    selected : pandas.DataFrame, optional
        Explicit selection from the archive table, with dataset ID, exposure
        type and nominal exposure time in seconds. Include any chosen SKY rows.
        When omitted, use the inventory as supplied.

    Returns
    -------
    dict
        Serializable manifest with retained association evidence, per-file
        availability and a summary of exposures, times and remaining transfers.
        A file present at the expected size still requires transfer verification.

    Raises
    ------
    ValueError
        An ID or destination conflicts, or the selection is absent from the inventory.
    """
    source = json.loads(Path(inventory).read_text())
    root = Path(root).resolve()
    files = source["files"]
    selected_ids = None
    durations = {}
    # Carry forward the selected exposures and their recorded calibrations.
    if selected is not None:
        if selected.empty:
            raise ValueError("Select at least one OBJECT exposure.")
        rows = selected[["dataset_id", "type", "exposure_s"]]
        if rows["dataset_id"].isna().any() or rows["dataset_id"].duplicated().any():
            raise ValueError("Selected exposures need distinct dataset IDs.")
        roles = dict(zip(rows["dataset_id"], rows["type"].fillna("")))
        by_id = {entry["id"]: entry["category"] for entry in files}
        for id, role in roles.items():
            if by_id.get(id) != role or role not in ("OBJECT", "SKY"):
                raise ValueError(f"Selection does not match an OBJECT or SKY in the inventory: {id}")
        if "OBJECT" not in roles.values():
            raise ValueError("Select at least one OBJECT exposure.")
        selected_ids = set(roles)
        durations = dict(zip(rows["dataset_id"], rows["exposure_s"]))
        files = [
            entry for entry in files
            if entry["id"] in selected_ids
            or (entry["category"] not in ("OBJECT", "SKY")
                and selected_ids.intersection(entry.get("associated_with", [])))
        ]

    # Keep the relative destination for transfer; inspect its actual location now.
    entries = []
    ids, paths = set(), set()
    for entry in files:
        id = entry["id"]
        relative = Path(entry["path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or path == root or not path.is_relative_to(root):
            raise ValueError(f"Destination outside dataset: {path}")
        if id in ids or path in paths:
            raise ValueError(f"Duplicate dataset ID or destination: {id}")
        ids.add(id)
        paths.add(path)
        size = entry["size_bytes"]
        if type(size) is not int or size <= 0:
            raise ValueError(f"Invalid file size: {id}")
        if path.exists():
            status = "present" if path.is_file() and path.stat().st_size == size else "conflict"
        else:
            status = "download" if entry.get("url") else "missing_local"
        entries.append(dict(entry, availability=status))

    # Summarize time on target and flag transfer or association issues for review.
    objects = [entry for entry in entries if entry["category"] == "OBJECT"]
    times = [durations.get(entry["id"], entry.get("exposure_s")) for entry in objects]
    known = pd.to_numeric(pd.Series(times, dtype=object), errors="raise").tolist()
    total = sum(known) if known and all(math.isfinite(value) and value >= 0 for value in known) else None
    associations = source.get("associations", [])
    if selected_ids is not None:
        associations = [item for item in associations if item["science_id"] in selected_ids]
    issues = []
    associated = {item["science_id"] for item in associations}
    for entry in entries:
        if entry["category"] in ("OBJECT", "SKY") and entry.get("url") and entry["id"] not in associated:
            issues.append(f"No recorded association for {entry['id']}.")
        if entry["availability"] in ("conflict", "missing_local"):
            issues.append(f"{entry['availability']}: {entry['path']}")
    for item in associations:
        flags = item.get("flags", {})
        if flags.get("complete") != "true" or flags.get("certified") != "true":
            issues.append(f"Review completeness or certification for {item['science_id']}.")
        if item.get("extended_matches"):
            issues.append(f"Review extended matches for {item['science_id']}.")
        if any(branch.get("flags", branch).get("certified") == "false"
               for branch in item.get("branches", [])):
            issues.append(f"Review uncertified association branches for {item['science_id']}.")

    return dict(source, files=entries, associations=associations, summary={
        "object_ids": [entry["id"] for entry in objects],
        "object_exposure_s": total,
        "categories": dict(Counter(entry["category"] for entry in entries)),
        "availability": dict(Counter(entry["availability"] for entry in entries)),
        "download_bytes": sum(entry["size_bytes"] for entry in entries
                              if entry["availability"] == "download"),
        "issues": issues,
    })
