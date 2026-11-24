"""Known-input recovery of separate global/local spectral descriptions."""
import sys
from pathlib import Path
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import scipost_first as scipost


class MonitorChecks(unittest.TestCase):
    def test_continuum_and_signed_narrow_features(self):
        wave = np.arange(5000., 5500., 1.25)
        monitor = np.full_like(wave, 3.)
        monitor[40] += 10
        monitor[160] -= 20
        result, slow = scipost.spectral_summary(wave, monitor)
        self.assertEqual(result["bands"][0]["median"], 3.)
        self.assertEqual(result["largest_signed_local_excursions"][0]["signed_excursion"], -20.)
        self.assertEqual(result["largest_signed_local_excursions"][1]["signed_excursion"], 10.)
        np.testing.assert_allclose(slow, 3.)

    def test_missing_values_remain_missing_and_empty_input_fails(self):
        wave = np.arange(5000., 5500., 1.25)
        monitor = np.ones_like(wave)
        monitor[20] = np.nan
        result, slow = scipost.spectral_summary(wave, monitor)
        self.assertLess(result["finite_fraction"], 1.)
        np.testing.assert_allclose(slow, 1.)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            scipost.spectral_summary(wave, np.full_like(wave, np.nan))


if __name__ == "__main__":
    unittest.main()
