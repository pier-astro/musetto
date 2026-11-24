"""Metadata invariants for the first scibasic pilot; no ESO installation needed."""

import importlib.util
from pathlib import Path
import unittest

from astropy.io import fits

spec = importlib.util.spec_from_file_location(
    "scibasic_pilot", Path(__file__).parents[1] / "scripts/scibasic_pilot.py")
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.science = fits.Header({"ESO INS MODE": "NFM-AO-N", "ESO DET READ CURID": 1,
                                    "ESO DET BINX": 1, "ESO DET BINY": 1, "MJD-OBS": 60000.0})
        self.bias = self.science.copy()
        self.bias["ESO INS MODE"] = "WFM-AO-N"
        self.bias["ESO PRO CATG"] = "MASTER_BIAS"
        for index, name in enumerate(["overscan", "ovscreject", "ovscsigma", "ovscignore"], 1):
            self.bias[f"ESO PRO REC1 PARAM{index} NAME"] = name
            self.bias[f"ESO PRO REC1 PARAM{index} VALUE"] = str(pilot.PARAMETERS[name])

    def test_bias_can_have_wfm_label_with_same_detector(self):
        pilot.calibration_check(self.science, self.bias, "MASTER_BIAS")

    def test_optical_flat_must_match_field_mode(self):
        flat = self.bias.copy()
        flat["ESO PRO CATG"] = "MASTER_FLAT"
        with self.assertRaisesRegex(ValueError, "instrument mode"):
            pilot.calibration_check(self.science, flat, "MASTER_FLAT")
        flat["ESO INS MODE"] = "NFM-AO-N"
        pilot.calibration_check(self.science, flat, "MASTER_FLAT")

    def test_readout_and_overscan_mismatch_stop(self):
        changed = self.bias.copy()
        changed["ESO DET READ CURID"] = 2
        with self.assertRaisesRegex(ValueError, "CURID"):
            pilot.calibration_check(self.science, changed, "MASTER_BIAS")
        changed = self.bias.copy()
        changed["ESO PRO REC1 PARAM1 VALUE"] = "offset"
        with self.assertRaisesRegex(ValueError, "overscan"):
            pilot.calibration_check(self.science, changed, "MASTER_BIAS")

    def test_illum_role_and_time_window(self):
        illum = self.science.copy()
        illum["ESO DPR TYPE"] = "FLAT,LAMP,ILLUM"
        illum["MJD-OBS"] -= 0.5 / 24
        pilot.calibration_check(self.science, illum, "ILLUM")
        illum["MJD-OBS"] -= 2 / 24
        with self.assertRaisesRegex(ValueError, "two-hour"):
            pilot.calibration_check(self.science, illum, "ILLUM")
        illum["MJD-OBS"] = self.science["MJD-OBS"]
        illum["ESO DPR TYPE"] = "OBJECT"
        with self.assertRaisesRegex(ValueError, "wrong exposure type"):
            pilot.calibration_check(self.science, illum, "ILLUM")

    def test_refuse_scientific_execution_outside_scheduler(self):
        from unittest.mock import patch
        with patch.dict(pilot.os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "HTCondor"):
                pilot.execute(Path("unused"))


if __name__ == "__main__":
    unittest.main()
