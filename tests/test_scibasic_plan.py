"""Exercise the EDPS preprocessing adapter with controlled FITS headers."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1] / "scripts"
with patch.object(sys, "path", [str(scripts), *sys.path]):
    from scibasic import CALIBRATIONS, PARAMETERS, plan


class ScibasicPlanTests(unittest.TestCase):
    def setUp(self):
        detector = {"ESO INS MODE": "NFM-AO-N", "ESO DET READ CURID": 1,
                    "ESO DET BINX": 1, "ESO DET BINY": 1, "MJD-OBS": 60000.0}
        self.headers = {"raw.fits": detector | {"ESO DPR TYPE": "SKY"}}
        calibrations = []
        for category in [*CALIBRATIONS, "BADPIX_TABLE"]:
            name = f"{category}.fits"
            calibrations.append({"name": name, "category": category})
            header = detector | {"ESO PRO CATG": category, "ESO DPR TYPE": "FLAT,LAMP,ILLUM"}
            for index, key in enumerate(("overscan", "ovscreject", "ovscsigma", "ovscignore"), 1):
                header[f"ESO PRO REC1 PARAM{index} NAME"] = key
                header[f"ESO PRO REC1 PARAM{index} VALUE"] = PARAMETERS[key]
            self.headers[name] = header
        self.job = {
            "job_id": "preprocess", "complete": True, "command": "muse_scibasic",
            "task_name": "preprocess_sky",
            "input_files": [{"name": "raw.fits", "category": "SKY"}],
            "associated_files": calibrations, "input_job_ids": [], "associated_job_ids": [],
            "input_map": {}, "input_filter": ["ARC_RED_LAMP"], "input_filter_mode": "REJECT",
            "parameters": {"recipe_parameters": {
                "muse.muse_scibasic.nifu": "-1", "muse.muse_scibasic.merge": "TRUE",
            }},
        }
        self.organization = {"jobs": [self.job]}
        reader = patch("scibasic.fits.getheader", side_effect=self.headers.__getitem__)
        reader.start()
        self.addCleanup(reader.stop)

    def test_passes_associations_and_settings_for_both_roles(self):
        for task, role in (("preprocess_sky", "SKY"), ("preprocess_science", "OBJECT")):
            with self.subTest(task=task):
                self.job["task_name"] = task
                self.job["input_files"][0]["category"] = role
                self.headers["raw.fits"]["ESO DPR TYPE"] = role
                result = plan(self.organization, "preprocess")
                self.assertEqual(result["job_id"], "preprocess")
                self.assertEqual(result["parameters"], PARAMETERS)
                self.assertEqual([frame["category"] for frame in result["inputs"]],
                                 [role, *CALIBRATIONS, "BADPIX_TABLE"])

    def test_rejects_master_with_different_overscan(self):
        self.headers["MASTER_BIAS.fits"]["ESO PRO REC1 PARAM1 VALUE"] = "offset"
        with self.assertRaisesRegex(ValueError, "overscan"):
            plan(self.organization, "preprocess")

    def test_rejects_unsupported_dependencies(self):
        self.job["associated_job_ids"] = ["another"]
        with self.assertRaisesRegex(ValueError, "staged calibrations"):
            plan(self.organization, "preprocess")
