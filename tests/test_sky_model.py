"""Focused catalogue identity and quantitative diagnostic checks."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

import numpy as np
from astropy.io import fits

spec = importlib.util.spec_from_file_location("sky_model", Path(__file__).parents[1] / "scripts/sky_model.py")
sky = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sky)


class SkyChecks(unittest.TestCase):
    def test_native_spectral_schemas_and_quality_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            spectrum = fits.BinTableHDU.from_columns([
                fits.Column(name="lambda", format="D", array=[5000., 5001.]),
                fits.Column(name="data", format="D", unit="10**(-20)*erg/s/cm**2/Angstrom", array=[2., 3.]),
                fits.Column(name="stat", format="D", array=[4., 4.]),
                fits.Column(name="dq", format="J", array=[0, 1])])
            spectrum.writeto(path / "SKY_SPECTRUM.fits")
            continuum = fits.BinTableHDU.from_columns([
                fits.Column(name="lambda", format="D", array=[5000., 5001.]),
                fits.Column(name="flux", format="D", unit="erg/(s cm^2 arcsec^2)", array=[1., 1.])])
            continuum.writeto(path / "SKY_CONTINUUM.fits")
            wave, observed, cw, flux, metadata = sky.read_sky_spectra(path)
            self.assertEqual(observed[0], 2.)
            self.assertTrue(np.isnan(observed[1]))
            self.assertTrue(np.all(flux == 1.))
            self.assertNotEqual(metadata["spectrum_data_tunit"], metadata["continuum_flux_tunit"])

    def test_catalogue_ignores_provenance_but_not_line_flux(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / n for n in ["archive.fits", "installed.fits"]]
            for path, date in zip(paths, ["2023-01-01", "2026-01-01"]):
                table = fits.BinTableHDU.from_columns([
                    fits.Column(name="lambda", format="D", unit="Angstrom", array=[5577.339]),
                    fits.Column(name="flux", format="D", array=[10.]),
                    fits.Column(name="group", format="J", array=[1])], name="LINES")
                primary = fits.PrimaryHDU()
                primary.header["DATE"] = date
                fits.HDUList([primary, table]).writeto(path)
            self.assertTrue(sky.same_line_catalogue(*paths))
            with fits.open(paths[1], mode="update") as f:
                f[1].data["flux"][0] = 11.
            self.assertFalse(sky.same_line_catalogue(*paths))

    def test_local_feature_survives_global_summary(self):
        wave = np.arange(5000., 5100., .1)
        continuum = np.full(wave.shape, 2.)
        observed = continuum + 100 * np.exp(-.5 * ((wave - 5050.) / .7)**2)
        metrics, smooth = sky.spectral_metrics(wave, observed, wave, continuum)
        self.assertAlmostEqual(metrics["continuum_bands"][0]["continuum_median"], 2.)
        self.assertAlmostEqual(metrics["strongest_observed_features"][0]["air_wavelength_angstrom"], 5050.)
        self.assertTrue(np.all(smooth == 2.))

    def test_spatial_contrast_separate_from_fixed_mask_fraction(self):
        rng = np.random.default_rng(14)
        image = rng.normal(10, 1, (100, 100))
        image[20:23, 20:23] += 100
        mask = np.ones_like(image, dtype=int)
        metrics, bright = sky.spatial_metrics(image, mask)
        self.assertEqual(metrics["selected_fraction_of_valid"], 1.)
        self.assertGreaterEqual(metrics["bright_contrast_pixels_selected"], 9)
        self.assertTrue(bright[21, 21])
        with self.assertRaisesRegex(ValueError, "No valid"):
            sky.spatial_metrics(image, np.zeros_like(mask))


if __name__ == "__main__":
    unittest.main()
