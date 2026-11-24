"""Stage the FITS files in a reviewed inventory for reduction.

Preview: python scripts/download_files.py MANIFEST.json --root DATASET_DIRECTORY
Download: add --execute. Requires curl and the project's Astropy dependency.
"""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time

from astropy.io import fits


def verify(path, expected_bytes):
    """Check a staged FITS file and record its local checksum.

    Parameters
    ----------
    path : pathlib.Path
        Staged FITS file, including a completed partial transfer.
    expected_bytes : int
        Expected file size in bytes.

    Returns
    -------
    dict
        File size, SHA-256 checksum and selected primary-header keywords.

    Raises
    ------
    ValueError
        The size is wrong or an HDU extends beyond the end of the file.
    """
    if path.stat().st_size != expected_bytes:
        raise ValueError(f"Size mismatch: {path}")
    with fits.open(path, memmap=True) as hdus:
        hdus.verify("exception")
        for index in range(len(hdus)):
            info = hdus.fileinfo(index)
            if info["datLoc"] + info["datSpan"] > expected_bytes:
                raise ValueError(f"Truncated FITS HDU: {path}, {index}")
        header = hdus[0].header
        selected = {key: header[key] for key in
                    ["ARCFILE", "ORIGFILE", "EXPTIME", "ESO INS MODE",
                     "ESO DPR TYPE", "ESO PRO CATG", "ESO PRO REC1 PIPE ID"]
                    if key in header}
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return {"size_bytes": expected_bytes, "sha256": digest.hexdigest(),
            "header": selected}


def download(manifest_path, root):
    """Stage and verify the files listed in a reviewed manifest.

    Parameters
    ----------
    manifest_path : pathlib.Path
        JSON inventory with file IDs, relative paths and expected byte counts.
        Entries that need download also supply a URL.
    root : pathlib.Path
        Directory used to resolve destinations and store the receipt.

    Returns
    -------
    None
        Writes a JSON receipt under the dataset's metadata directory.

    Raises
    ------
    ValueError
        A destination, file identity, size or recorded checksum conflicts.
    RuntimeError
        A required local file is missing or transfer attempts are exhausted.
    """
    manifest = json.loads(manifest_path.read_text())
    root = root.resolve()
    entries = manifest["files"]
    # Check the destinations before writing the inventory or touching FITS files.
    paths = [(root / entry["path"]).resolve() for entry in entries]
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate destination paths")
    for path, entry in zip(paths, entries):
        if Path(entry["path"]).is_absolute() or not path.is_relative_to(root) or path == root:
            raise ValueError(f"Destination outside dataset: {path}")
        if type(entry["size_bytes"]) is not int or entry["size_bytes"] <= 0:
            raise ValueError(f"Invalid file size: {entry['id']}")
    metadata = root / "metadata"
    metadata.mkdir(parents=True, exist_ok=True)
    report_path = metadata / (manifest_path.stem + ".downloads.json")
    # One writer per dataset; prevents duplicate submissions writing the same .part.
    with (metadata / "download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = json.loads(report_path.read_text()) if report_path.exists() else {}
        for entry, path in zip(entries, paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(path.name + ".part")
            previous = report.get(entry["path"], {})
            if previous and previous.get("id") != entry["id"]:
                raise ValueError(f"Recorded dataset ID conflicts with the manifest: {path}")
            # Verify a staged FITS or resume the transfer into the partial file.
            if path.exists():
                record = verify(path, entry["size_bytes"])
                if previous.get("sha256") and previous["sha256"] != record["sha256"]:
                    raise ValueError(f"Local checksum changed: {path}")
                status = "verified_existing"
            else:
                if not entry.get("url"):
                    raise RuntimeError(f"Required local file is missing: {path}")
                remaining = entry["size_bytes"] - (part.stat().st_size if part.exists() else 0)
                if remaining < 0:
                    raise ValueError(f"Partial file larger than expected: {part}")
                if shutil.disk_usage(root).free < remaining + 1024**3:
                    raise OSError(f"Insufficient free disk space for {path}")
                if remaining:
                    print(f"DOWNLOAD {entry['id']} ({entry['size_bytes']} bytes)", flush=True)
                    for attempt in range(3):
                        result = subprocess.run([
                            "curl", "--ipv4", "--fail", "--location", "--silent",
                            "--show-error", "--connect-timeout", "20", "--max-time", "1800",
                            "--continue-at", "-", "--output", str(part), entry["url"]])
                        if result.returncode == 0:
                            break
                        if attempt == 2:
                            raise RuntimeError(f"Download failed ({result.returncode}): {entry['id']}")
                        time.sleep(2)
                record = verify(part, entry["size_bytes"])
                status = "downloaded"

            # Check archive identity before adopting or promoting a FITS file.
            arcfile = record["header"].get("ARCFILE")
            if entry.get("url") and arcfile:
                archive_id = str(arcfile).removesuffix(".fz").removesuffix(".fits")
                if archive_id != entry["id"]:
                    raise ValueError(f"FITS archive ID conflicts with the manifest: {path}")
            if status == "verified_existing" and entry.get("url") and not previous.get("sha256") and not arcfile:
                raise ValueError(f"Existing archive file has no identity evidence: {path}")
            if status == "downloaded":
                part.rename(path)
            # Publish the receipt after successful verification of each file.
            report[entry["path"]] = dict(record, id=entry["id"], url=entry.get("url"), status=status)
            temporary = report_path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(report, indent=2) + "\n")
            temporary.replace(report_path)
            print(f"VERIFIED {entry['id']} {record['sha256']}", flush=True)
    print(f"COMPLETE: {len(entries)} files verified; report: {report_path}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--execute", action="store_true", help="Download; otherwise only show the inventory")
    args = parser.parse_args()
    entries = json.loads(args.manifest.read_text())["files"]
    for entry in entries:
        print(f"{entry['category']:22} {entry['size_bytes']:12d} {entry['path']}")
    print(f"Total: {len(entries)} files, {sum(x['size_bytes'] for x in entries) / 1e9:.3f} GB", flush=True)
    if args.execute:
        download(args.manifest, args.root)
