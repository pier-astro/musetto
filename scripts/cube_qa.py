"""Measure and plot routine spectral QA directly from a retained MUSE cube."""

import argparse
import json
from pathlib import Path

from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
import numpy as np

from scipost_first import spectral_summary


def assess(cube, image, center, output, window, aperture):
    """Extract a fixed sky aperture, check coverage, and save a QA overview.

    Parameters
    ----------
    cube, image : path-like
        Retained MUSE cube with DATA/STAT and its matching white-light image.
    center : astropy.coordinates.SkyCoord
        Aperture center in the celestial frame.
    output : path-like
        Directory for the JSON evidence and overview PNG.
    window : pair of float
        Half-open science window in the cube's air-wavelength frame, in Å.
    aperture : pair of float
        Inner and outer aperture radii in arcseconds.

    Returns
    -------
    dict
        Spectral coverage, measured band median, residual monitor and outcome.
    """
    if not (0 <= aperture[0] < aperture[1] and 0 < window[0] < window[1]):
        raise ValueError("Expected an increasing positive window and nonnegative aperture radii")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    cube, image, output = map(Path, (cube, image, output))
    with fits.open(cube, memmap=True) as hdus, fits.open(image, memmap=True) as fov:
        data, stat = hdus["DATA"].data, hdus["STAT"].data
        h = hdus["DATA"].header
        white = fov["DATA"].data
        wcs = WCS(h).celestial
        if (data.ndim != 3 or data.shape != stat.shape or data.shape[1:] != white.shape
                or h["CTYPE3"] != "AWAV" or h["CUNIT3"].lower() != "angstrom"
                or not wcs.wcs.compare(WCS(fov["DATA"].header).celestial.wcs, tolerance=1e-10)):
            raise ValueError("Expected matching DATA/STAT and white-light grids in air angstroms")
        nz, ny, nx = data.shape
        wave = h["CRVAL3"] + (np.arange(nz) + 1 - h["CRPIX3"]) * h.get("CD3_3", h.get("CDELT3"))
        if not np.all(np.diff(wave) > 0):
            raise ValueError("Expected strictly increasing wavelengths")
        y, x = np.indices((ny, nx))
        radius = wcs.pixel_to_world(x, y).separation(center).arcsec
        region = np.isfinite(white) & (aperture[0] <= radius) & (radius < aperture[1])
        if not region.any():
            raise ValueError("No white-light coverage in the selected aperture")
        eligible = int(region.sum())
        spectrum = np.full(nz, np.nan)
        channel_coverage = np.empty(nz)
        finite_voxels = positive_variance_voxels = 0
        for i, (plane, variance) in enumerate(zip(data, stat)):
            finite = np.isfinite(plane)
            good = finite & np.isfinite(variance) & (variance > 0)
            finite_voxels += int(finite.sum())
            positive_variance_voxels += int(good.sum())
            selected = region & good
            channel_coverage[i] = selected.sum() / eligible
            if channel_coverage[i] >= 0.98:
                spectrum[i] = plane[selected].mean(dtype=float)
        frame = h.get("SPECSYS", hdus[0].header.get("SPECSYS"))
        unit = h["BUNIT"]
        progenitors = [str(hdus[0].header[k]) for k in hdus[0].header if k.startswith("PROV") and k[4:].isdigit()]
        white = np.array(white)

    residual = np.full(nz, np.nan)
    if np.isfinite(spectrum).sum() >= 31:
        _, baseline = spectral_summary(wave, spectrum)
        residual = spectrum - baseline
    in_window = (window[0] <= wave) & (wave < window[1])
    valid = in_window & np.isfinite(spectrum)
    channel_count, valid_count = int(in_window.sum()), int(valid.sum())
    covered = channel_count > 0 and valid_count / channel_count >= 0.98
    report = {
        "cube": str(cube), "image": str(image), "shape": [nz, ny, nx], "spectral_frame": frame,
        "flux_density_unit_per_spaxel": unit, "progenitors": progenitors,
        "finite_data_fraction": finite_voxels / (nz * ny * nx),
        "positive_stat_and_finite_data_fraction": positive_variance_voxels / (nz * ny * nx),
        "aperture_arcsec": list(aperture), "eligible_spaxels": eligible,
        "window_air_angstrom": list(window), "valid_channels": valid_count,
        "window_channels": channel_count, "window_median": float(np.median(spectrum[valid])) if covered else None,
        "status": "coverage_passed" if covered else "insufficient_coverage",
        "residual_definition": "Aperture mean minus 31-channel running median; includes source and atmospheric structure.",
        "wavelength_air_angstrom": wave.tolist(),
        "spectrum": [float(v) if np.isfinite(v) else None for v in spectrum],
        "residual": [float(v) if np.isfinite(v) else None for v in residual],
        "aperture_coverage": channel_coverage.tolist(),
    }
    output.mkdir(parents=True, exist_ok=True)
    fig = plt.figure(figsize=(11, 4.6), layout="constrained")
    grid = fig.add_gridspec(2, 2, width_ratios=[1, 3])
    spatial = fig.add_subplot(grid[:, 0])
    top = fig.add_subplot(grid[0, 1])
    bottom = fig.add_subplot(grid[1, 1], sharex=top, sharey=top)
    lo, hi = np.nanpercentile(white, [5, 99.5])
    spatial.imshow(white, origin="lower", cmap="gray", vmin=lo, vmax=hi)
    spatial.contour(region, levels=[0.5], colors=["#178193"], linewidths=0.8)
    spatial.set_title("White-light aperture")
    spatial.set_axis_off()
    top.plot(wave, spectrum, lw=0.75, color="#176873")
    bottom.plot(wave, residual, lw=0.75, color="#34586c")
    bottom.axhline(0, color="0.6", lw=0.65)
    for ax in (top, bottom):
        ax.axvspan(*window, color="#cda15c", alpha=0.25)
        ax.set_yscale("symlog", linthresh=3)
    top.tick_params(labelbottom=False)
    top.set_ylabel("Mean flux density")
    bottom.set_ylabel("Local deviation")
    bottom.set_xlabel(f"Air wavelength (Å) · {frame or 'frame unavailable'}")
    fig.savefig(output / "overview.png", dpi=150)
    plt.close(fig)
    temp = output / "qa.json.tmp"
    temp.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    temp.replace(output / "qa.json")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cube", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--center", type=float, nargs=2, required=True, metavar=("RA", "DEC"))
    parser.add_argument("--window", type=float, nargs=2, required=True)
    parser.add_argument("--aperture", type=float, nargs=2, required=True)
    args = parser.parse_args()
    assess(args.cube, args.image, SkyCoord(*args.center, unit="deg"), args.output, args.window, args.aperture)
