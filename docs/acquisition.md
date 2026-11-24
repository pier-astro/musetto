# Acquisition of the first dataset

Download science inputs and associated calibrations directly on the reduction
machine. Keep the independently reduced ESO comparison cube on the local SSD.
Preserve original archive filenames; deduplicate calibrations by archive ID,
not by category or approximate date.

## Review a dataset plan

`musetto.dataset.plan` turns an explicit selection and a previously collected
inventory into a transfer plan. Pass the selected OBJECT and SKY rows from the
archive table, or omit the selection to use a supplied inventory in full:

```python
from musetto.dataset import plan

dataset = plan(inventory, root=dataset_root, selected=selected)
print(dataset["summary"])
```

The inventory can list local FITS files without URLs. Their paths are relative
to the dataset root. For new archive downloads, use a target/proposal directory
with the original archive filenames. OB IDs and programme information belong in
the inventory and remain available for grouping later runs.

The returned manifest retains association evidence and lists the nominal OBJECT
time and bytes still to transfer. A file marked `present` exists at the expected
size. Run the downloader's verification before using the FITS in a reduction.
Missing local files, conflicting destinations, and association concerns are
listed for review. The plan reads saved associations. Collecting new
CalSelector responses remains a separate discovery step.

## Inventory before transfer

The first case is NGC 4748, programme `114.27MY.001`, mode `NFM-AO-N`, OB
`4246996`: four OBJECT exposures at nominal 500 s and one SKY at 200 s.
Acquisition completed on 2026-11-23: all 22 remote input files and the single
local comparison cube passed transfer checks. Science-header and reference
progenitor audits also passed; no reduction has been run.
Query [ESO calSelector](https://archive.eso.org/cms/application_support/calselectorInfo.html)
for **each** science file, using `Raw2Master` for this first reduction. Preserve
both the VOTable and the association-tree XML. Check completeness, certification,
the mode actually returned and all nested validity flags. A complete, certified
top-level response does not guarantee every branch is unqualified.

For this OB the union is 22 unique files, 16,255,676,160 bytes: five science
exposures and 17 associated files, including an auxiliary raw ILLUM exposure.
All five requests returned complete, certified Raw2Master associations. Their
trees nevertheless mark `SKY_LINES` as `match=extended`; the auxiliary ILLUM is
uncertified. Preserve these facts for scientific review before reduction.
Downloading a calibration does not approve its use or settle recipe parameters.

CalSelector labels the SKY science file as OBJECT in its response. Keep the
original science inventory's OBJECT/SKY distinction and retain calSelector's
label separately; do not overwrite the observed exposure type.

Use a separate manifest for each destination. Each contains a `files` list with
`id`, `url`, `category`, `size_bytes` and relative destination `path`. Additional
provenance fields can retain association flags, science IDs and progenitors.
Confirm download filenames and lengths against HTTP headers before execution.

```text
<dataset>/
├── metadata/          # Manifests, responses, association trees, verification records
├── raw/              # OBJECT and SKY, on the reduction machine
├── calib/            # Associated files, on the reduction machine
└── reference/eso/    # Comparison product, on the local SSD
```

## Transfer and verification

`scripts/download_files.py` consumes an already inspected inventory. It does
not search the archive, choose calibrations, submit jobs or run a reduction.
Use the destination machine's Python environment with Astropy and installed
`curl`:

```sh
python /path/to/musetto/scripts/download_files.py \
    /path/to/dataset/metadata/server-manifest.json --root /path/to/dataset
```

This prints the inventory only. Add `--execute` to transfer. On the Mac, use
`reference-manifest.json` and the SSD dataset directory instead. The first remote
execution uses a bounded HTCondor job on Ubuntu 24; logs and the submission
description live in the remote workspace's setup directory.

### Submit a server download

Copy `download.sh`, `download.sub` and `download_files.py` to the same
shared job directory on the cluster. Make `download.sh` executable. Set the
four values below to absolute paths visible from the access node and worker,
then run from the access node:

```sh
condor_submit -dry-run "$jobdir/download.ads" \
    "jobdir=$jobdir" "eso_env=$eso_env" \
    "inventory_path=$inventory_path" "dataset_root=$dataset_root" \
    "$jobdir/download.sub"
```

`eso_env` is the server's environment script. `inventory_path` is the
reviewed manifest, and `dataset_root` is the destination for its relative file
paths. The dry-run writes the resolved job description. Remove
`-dry-run "$jobdir/download.ads"` to submit the transfer. HTCondor records
output and errors under the job directory, and the downloader records
verified files under the dataset's `metadata/` directory.

Read the outcome from the Mac using the job ID returned by HTCondor:

```python
from musetto.jobs import status

job = status("104052.0", host="htc-fe")
print(job)
```

`status` checks the queue first and then history. The result includes the
scheduler state, exit information and known log paths. Jobs submitted with the
current template also carry the expected receipt path. Read the receipt to
verify which files are staged. A connection or query error raises an exception,
while an ID absent from both scheduler sources returns `not_found`.

Transfers run sequentially, with at most three attempts per file and a 30-minute
limit per attempt. `.part` files can resume using HTTP Range; a server that does
not support resuming will cause failure rather than silently append a full file.
A dataset lock prevents concurrent writers. Failed downloads retain partial
files and do not get promoted to final filenames.

Before promotion, verify the exact expected byte count and FITS header/HDU
structure, including data extents, then compute SHA256. Records under `metadata/`
are written atomically after each completed file. Repeating the command verifies
existing final files and compares previously recorded hashes before skipping
their transfer. It checks the recorded file ID and, when supplied by the archive
FITS header, `ARCFILE`. A mismatch stops execution before overwriting the file
or changing its receipt. User-supplied local inputs can omit a URL.
These are **local** hashes, not checksums supplied independently by ESO. The
checks do not validate scientific pixel values or all embedded FITS checksums.

## Comparison provenance

The selected ESO cube is `ADP.2025-05-26T13:53:57.525`, 3,304,935,360 bytes.
Its DataLink progenitors exactly match the four OBJECT exposures of OB 4246996.
The original product name is
`MU_SCBC_4246996_2025-04-27T01:56:26.818_NFM-AO-N_OBJ.fits`.

Its primary header identifies `muse/2.8.8`; the new remote installation is
MUSE 2.11.6. The downloaded master bias, dark and flat identify `muse/2.10.14`.
Record these provenance differences when comparing products; matching science
progenitors alone does not establish identical calibration inputs. The reference
also distinguishes `TEXPTIME=2000 s` from `EXPTIME≈1675.589 s`; do not substitute
one for the other without checking their definitions and the intended metric.

Acquisition is separate from reduction. Before the first scientific job, review
calibration compatibility and flagged associations, prepare explicit recipe
inputs and parameters, and size compute resources for actual processing.
