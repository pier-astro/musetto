"""Read-only MUSE archive discovery and observation summaries.

Only metadata are queried. No login, FITS download, reduction, or model call is
performed. Archive columns are retained alongside the normalized working fields.
"""

from datetime import datetime, timezone
from functools import partial
import math
import warnings

import astropy.units as u
from astropy.coordinates import Angle, FK5, SkyCoord
from astropy.coordinates.name_resolve import NameResolveError
from astropy.utils import data as astropy_data
from astroquery.eso import Eso
from astroquery.exceptions import NoResultsWarning
import pandas as pd
from requests.exceptions import RequestException

__all__ = ["query", "recap"]

_FIELDS = {
    "dataset_id": "DP.ID",
    "program_id": "Program ID",
    "mode": "INS MODE",
    "category": "DPR CATG",
    "type": "DPR TYPE",
    "exposure_s": "EXPTIME [s]",
    "ob_id": "OB ID",
    "obs_start": "OBS START",
    "template_id": "TPL ID",
    "template_start": "TPL START",
    "template_expno": "TPL EXPNO",
    "template_nexp": "TPL NEXP",
    "ra_deg": "RA",
    "dec_deg": "DEC",
    "target": "OBS TARG NAME",
}
_FILE_COLUMNS = [*_FIELDS, "date_obs", "separation_arcsec"]
_GROUPS = ["target",
           "program_id",
           "mode"]
_RECAP_COLUMNS = [
    *_GROUPS,
    "date_start",
    "date_end",
    "n_obs",
    "n_executions",
    "n_object",
    "object_exposures",
    "object_exposure_s",
    "object_time",
    "n_sky",
    "sky_exposures",
    "n_other",
    "issues",
]


def query(name=None, *, ra=None, dec=None, radius=5 * u.arcmin,
          timeout=30, row_limit=10000):
    """Find raw MUSE SCIENCE metadata by name or ICRS coordinates.

    Give either ``name`` or both ``ra`` and ``dec`` in decimal degrees. ``radius``
    must be an angular Astropy Quantity, for example ``2 * u.arcmin``. The
    default is 5 arcmin. Names are resolved by Astropy's Sesame service.

    Return a DataFrame with original ESO columns and normalized fields from
    ``dataset_id`` through ``separation_arcsec``. Times are UTC; exposure_s is
    nominal archive EXPTIME in seconds. Missing metadata remain missing.
    Query centre, radius, timestamp and limits are recorded in ``frame.attrs``.

    The result is a pointing-centre cone search, not a field-footprint search or
    a complete calibration/sky association. Unrelated nearby targets may appear.
    Reaching the row limit raises an error rather than returning a partial recap.
    """
    if (name is not None) == (ra is not None or dec is not None):
        raise ValueError("Give a target name OR both ra and dec in ICRS degrees.")
    if not isinstance(radius, u.Quantity) or not radius.isscalar or not radius.unit.is_equivalent(u.deg):
        raise ValueError("radius must be an angular quantity, e.g. 5 * u.arcmin.")
    radius_deg = radius.to_value(u.deg)
    if not math.isfinite(radius_deg) or not 0 < radius_deg <= 1:
        raise ValueError("Use a finite radius greater than zero and at most 1 degree.")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds.")
    if isinstance(row_limit, bool) or not isinstance(row_limit, int) or row_limit < 1:
        raise ValueError("row_limit must be a positive integer.")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("The target name must be a non-empty string.")
        try:
            with astropy_data.conf.set_temp("remote_timeout", timeout):
                centre = SkyCoord.from_name(name.strip()).icrs
        except NameResolveError as error:
            raise ValueError(
                f"Could not resolve {name!r}. Check the name or supply ra and dec; "
                "the name resolver may also be unavailable."
            ) from error
    else:
        if ra is None or dec is None:
            raise ValueError("Both ra and dec are required, in ICRS degrees.")
        if not all(math.isfinite(value) for value in (ra, dec)) or not 0 <= ra < 360 or not -90 <= dec <= 90:
            raise ValueError("Require finite 0 <= ra < 360 and -90 <= dec <= 90 degrees.")
        centre = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")

    # The ESO instrument form uses FK5/J2000. Request a conservative enclosing
    # square (including RA convergence), then enforce the ICRS cone locally.
    pointing = centre.transform_to(FK5(equinox="J2000"))
    extreme_dec = abs(pointing.dec.deg) + radius_deg
    if extreme_dec >= 89:
        raise ValueError("This first WDB adapter does not support cones near the poles.")
    box_width = 2 * radius_deg / math.cos(math.radians(extreme_dec))
    filters = {
        "coord_sys": "eq", "coord1": str(pointing.ra.deg),
        "coord2": str(pointing.dec.deg), "resolver": "none", "format": "decimal",
        "box": Angle(box_width, u.deg).to_string(unit=u.deg, sep=" ", precision=6),
        "dp_cat": "SCIENCE",
    }
    client = Eso()
    # ESO's form adapter does not forward a TIMEOUT attribute. Bind the timeout
    # on this client's transport only, including the form GET and query POST.
    client._request = partial(client._request, timeout=timeout)
    client.ROW_LIMIT = row_limit
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", NoResultsWarning)
            table = client.query_instrument(
                "muse", column_filters=filters,
                columns=["ins_mode", "ob_id", "obs_start", "tpl_id", "tpl_start",
                         "tpl_expno", "tpl_nexp", "obs_targ_name"], cache=False,
            )
    except RequestException as error:
        raise RuntimeError(
            "ESO metadata query failed. Check the connection or try again later. "
            "No files were downloaded."
        ) from error
    if table is not None and len(table) >= row_limit:
        raise RuntimeError("ESO reached row_limit; narrow the search or increase the limit before summarizing.")
    metadata = {
        "query_name": name, "centre_icrs_deg": [float(centre.ra.deg), float(centre.dec.deg)],
        "radius_arcmin": float(radius.to_value(u.arcmin)),
        "queried_at_utc": datetime.now(timezone.utc).isoformat(),
        "row_limit": row_limit, "service": "ESO MUSE WDB via astroquery.eso",
        "scope": "SCIENCE pointing centres inside cone; associations outside cone not included",
    }
    if table is None or len(table) == 0:
        result = pd.DataFrame(columns=_FILE_COLUMNS)
        result.attrs = metadata
        return result
    required = ["DP.ID", "Program ID", "INS MODE", "DPR CATG", "DPR TYPE", "EXPTIME [s]", "RA", "DEC"]
    missing = set(required) - set(table.colnames)
    if missing:
        raise RuntimeError(f"Unexpected ESO response: missing columns {sorted(missing)}.")
    result = table.to_pandas()
    for field, original in _FIELDS.items():
        result[field] = result[original] if original in result else pd.NA
    if "Object" in result:
        result["target"] = result["target"].astype("string").str.strip().replace("", pd.NA).fillna(result["Object"])
    for column in ["dataset_id", "target", "program_id", "mode", "category", "type"]:
        result[column] = result[column].astype("string").str.strip().replace("", pd.NA)
    for column in ["exposure_s", "ra_deg", "dec_deg"]:
        result[column] = pd.to_numeric(result[column], errors="raise")
    result["ob_id"] = pd.to_numeric(result["ob_id"], errors="raise").astype("Int64")
    result["obs_start"] = pd.to_datetime(result["obs_start"], utc=True, errors="raise")
    if result[["ra_deg", "dec_deg"]].isna().any().any():
        raise RuntimeError("ESO returned missing pointing coordinates; cannot apply the requested cone.")
    archive_pointings = SkyCoord(
        ra=result["ra_deg"].to_numpy(dtype=float) * u.deg,
        dec=result["dec_deg"].to_numpy(dtype=float) * u.deg,
        frame=FK5(equinox="J2000"),
    ).icrs
    result["separation_arcsec"] = centre.separation(archive_pointings).arcsec
    # MUSE archive IDs contain the UTC exposure start; retain the original ID.
    timestamps = result["dataset_id"].str.removeprefix("MUSE.")
    result["date_obs"] = pd.to_datetime(timestamps, utc=True, errors="raise", format="ISO8601")
    result = result.loc[result["separation_arcsec"] <= radius.to_value(u.arcsec)].copy()
    result = result.sort_values(["date_obs", "dataset_id"]).reset_index(drop=True)
    result.attrs = metadata
    return result


def _exposures(seconds):
    """Compact exposure distribution; missing durations remain explicit."""
    parts = [f"{count} × {duration:g} s" for duration, count in
             seconds.dropna().value_counts().sort_index().items()]
    missing = int(seconds.isna().sum())
    if missing:
        parts.append(f"{missing} × unknown")
    return " + ".join(parts) if parts else "—"


def _duration(seconds):
    if pd.isna(seconds):
        return "unknown"
    seconds = round(float(seconds), 6)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    remainder = round(seconds % 60, 6)
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes else [])
    if remainder or not parts:
        parts.append(f"{remainder:g} s")
    return " ".join(parts)


def recap(files):
    """Group query metadata by archive target, programme and full instrument mode.

    Deduplicate by dataset_id, rejecting conflicting copies. Count OB IDs and
    distinct (OB ID, OBS START) executions separately. Missing IDs/start times
    make the respective count unknown. Dates describe OBJECT exposures only.

    object_exposure_s is numeric nominal exposure in seconds; object_time is its
    single readable representation. If any OBJECT duration is missing, the total
    is unknown rather than a misleading partial sum. SKY has an exposure
    distribution but deliberately no redundant total. See issues for missing
    metadata and unclassified files. Groups do not imply approval to combine.
    """
    required = [*_GROUPS, "dataset_id", "category", "type", "exposure_s",
                "date_obs", "ob_id", "obs_start"]
    missing = set(required) - set(files.columns)
    if missing:
        raise ValueError(f"Missing query fields: {sorted(missing)}.")
    if files.empty:
        result = pd.DataFrame(columns=_RECAP_COLUMNS)
        result.attrs = files.attrs.copy()
        return result
    rows = files[required].copy()
    if rows["dataset_id"].isna().any() or rows["dataset_id"].astype(str).str.strip().eq("").any():
        raise ValueError("Missing dataset_id: cannot deduplicate exposures safely.")
    rows["exposure_s"] = pd.to_numeric(rows["exposure_s"], errors="raise")
    known = rows["exposure_s"].dropna()
    if not known.map(math.isfinite).all() or (known < 0).any():
        raise ValueError("Exposure durations must be finite and non-negative, or missing.")
    rows["date_obs"] = pd.to_datetime(rows["date_obs"], utc=True, errors="raise")
    rows["obs_start"] = pd.to_datetime(rows["obs_start"], utc=True, errors="raise")
    conflicts = rows.groupby("dataset_id").nunique(dropna=False).gt(1).any(axis=1)
    if conflicts.any():
        raise ValueError(f"Conflicting metadata for dataset IDs: {list(conflicts[conflicts].index)}.")
    rows = rows.drop_duplicates("dataset_id")
    if not rows["category"].eq("SCIENCE").fillna(False).all():
        raise ValueError("recap expects SCIENCE category rows, including OBJECT and SKY types.")
    records = []
    for keys, group in rows.groupby(_GROUPS, dropna=False, sort=True):
        objects = group.loc[group["type"].eq("OBJECT").fillna(False)]
        skies = group.loc[group["type"].eq("SKY").fillna(False)]
        total = objects["exposure_s"].sum(min_count=len(objects))
        complete_obs = group["ob_id"].notna().all()
        complete_execution = complete_obs and group["obs_start"].notna().all()
        complete_dates = not objects.empty and objects["date_obs"].notna().all()
        issues = []
        if any(pd.isna(key) for key in keys):
            issues.append("missing grouping metadata")
        if not complete_obs:
            issues.append("unknown OB count")
        if not complete_execution:
            issues.append("unknown execution count")
        if objects["exposure_s"].isna().any():
            issues.append("incomplete OBJECT exposure times")
        if skies["exposure_s"].isna().any():
            issues.append("incomplete SKY exposure times")
        if not complete_dates:
            issues.append("OBJECT date range unavailable")
        other = len(group) - len(objects) - len(skies)
        if other:
            issues.append("other or missing exposure types: inspect file details")
        records.append(dict(zip(_GROUPS, keys)) | {
            "date_start": objects["date_obs"].min() if complete_dates else pd.NaT,
            "date_end": objects["date_obs"].max() if complete_dates else pd.NaT,
            "n_obs": group["ob_id"].nunique() if complete_obs else pd.NA,
            "n_executions": len(group[["ob_id", "obs_start"]].drop_duplicates()) if complete_execution else pd.NA,
            "n_object": len(objects), "object_exposures": _exposures(objects["exposure_s"]),
            "object_exposure_s": total, "object_time": _duration(total),
            "n_sky": len(skies), "sky_exposures": _exposures(skies["exposure_s"]),
            "n_other": other, "issues": "; ".join(issues),
        })
    result = pd.DataFrame.from_records(records, columns=_RECAP_COLUMNS)
    result.attrs = files.attrs.copy()
    return result
