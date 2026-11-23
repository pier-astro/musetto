# Read-only MUSE archive discovery

The first working increment has two operations in `musetto.archive`:

```python
import astropy.units as u
from musetto.archive import query, recap

files = query("NGC 4748", radius=5 * u.arcmin)
groups = recap(files)

# Alternative: ICRS coordinates in decimal degrees.
files = query(ra=193.0522, dec=-13.4152, radius=5 * u.arcmin)
```

## Setup and use

From the repository root:

```sh
source scripts/environment.sh
uv sync --locked --group notebook --python-preference only-system --no-python-downloads
source .venv/bin/activate
```

Open `notebooks/01_archive.ipynb` in your notebook editor and choose the project's
`.venv/bin/python` interpreter. The notebook group supplies the kernel; no global
kernel registration or Jupyter server installation is needed for an editor with
notebook support. `uv sync --locked` without the notebook group installs only
the package and its runtime dependencies. The local package is installed in
editable mode, so source changes are available without copying code into the
notebook or modifying `sys.path`.

## Search contract

- Supply a non-empty name, or both RA and Dec in ICRS decimal degrees.
- Names are resolved through Astropy's Sesame resolver; resolved coordinates and
  search provenance are available in `files.attrs`.
- `radius` must be an angular Astropy quantity. The default is 5 arcmin; the
  initial adapter accepts radii up to 1 degree and excludes near-pole searches.
- The MUSE-specific Astroquery ESO client returns raw SCIENCE metadata, including
  OBJECT, SKY, and any other types supplied by the archive. No FITS, login,
  reduction, or LLM request is performed.
- The ESO form uses an FK5/J2000 search box. The adapter transforms the ICRS
  centre, requests a conservative enclosing square, then applies an exact angular
  separation filter in ICRS. Results refer to exposure pointing centres, not
  intersections with the instrument field footprint.
- The original archive columns are retained alongside normalized working fields.
  `date_obs` is parsed from the UTC timestamp in each original MUSE dataset ID.
- Network failures, unresolved names, changed required columns and possible
  truncation at `row_limit` raise explicit errors. An empty search returns an
  empty DataFrame with the expected schema. Exceptions retain their original
  causes; unexpected failures are not converted to misleading empty results.

`timeout` bounds each network request, including name-resolution endpoints; it
is not a wall-clock deadline for the complete multi-request search.

The search may include unrelated targets inside the cone and omit associated
SKY exposures outside it. Neither zero SKY rows nor a populated group establishes
association completeness. Calibration association and DataLink discovery are a
separate next increment. Do not interpret this table as a reduction-ready set.

## Recap contract

Groups use the archive target (`OBS TARG NAME`, falling back to `Object`),
programme ID and complete instrument mode. The entered name is not used to
merge different archive target labels silently. An observing programme can span
multiple years without being split automatically.

`recap` removes identical duplicate dataset IDs and rejects conflicting copies.
It counts distinct OB IDs (`n_obs`) and distinct `(OB ID, OBS START)` executions
(`n_executions`) separately. Missing identifiers make their counts unknown.
Dates describe OBJECT exposures only. Original sequences and file identifiers
remain available in the detail table.

OBJECT durations are summed individually from nominal archive EXPTIME. The
numeric `object_exposure_s` is retained for calculations, while the notebook
shows only its readable `object_time`, such as `1 h 13 min 20 s`. If any OBJECT
duration is missing, the total is unknown. SKY is shown as `2 × 300 s`, or a
distribution for unequal exposures, without an additional total. Other exposure
types are counted and flagged for inspection.

These groups are descriptive. They do not automatically select exposures to
combine, establish scientific adequacy, or claim that nominal raw time equals
effective exposure in a final cube.

## Validation

```sh
source .venv/bin/activate
python -m unittest discover -s tests -v
```

The offline tests use a small public metadata fixture from 2026-11-23 and
controlled service responses. They cover the NGC 4748 counts/times, missing
information, duplicate safety, mixed durations, repeated OB executions, cone
filtering, input errors, empty results, truncation and network failure.

Live archive checks are separate: counts can change as observations are added.
For NGC 4748, the reference groups are WFM-NOAO-N / 111.24SR.001 (8 OBJECT,
2 SKY, 4400 s nominal OBJECT) and NFM-AO-N / 114.27MY.001 (12 OBJECT, 3 SKY,
6000 s nominal OBJECT).

Consult [the official references](references.md) when extending classification,
association, reduction and QA behaviour.
