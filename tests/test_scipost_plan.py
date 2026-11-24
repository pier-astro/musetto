"""Check that scipost takes the products of the two selected EDPS jobs."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1] / "scripts"
with patch.object(sys, "path", [str(scripts), *sys.path]):
    from scipost import CALIBRATIONS, plan


class ScipostPlanTests(unittest.TestCase):
    def setUp(self):
        overrides = {"save": "cube,individual,autocal", "format": "sdpCube",
                     "skymodel_fraction": 0.2, "skymethod": "model", "autocalib": "none",
                     "lambdamin": "4000.0", "lambdamax": "10000.0"}
        self.job = {
            "job_id": "object", "task_name": "object", "command": "muse_scipost",
            "complete": True, "setup": {"ins.mode": "NFM-AO-N"},
            "input_job_ids": ["basic"], "associated_job_ids": ["sky"],
            "input_files": [], "input_filter": [], "input_map": {},
            "associated_files": [{"category": name, "name": f"/calib/{name}.fits"}
                                 for name in CALIBRATIONS],
            "parameters": {"recipe_parameters": {
                f"muse.muse_scipost.{name}": value for name, value in overrides.items()
            }},
        }
        self.organization = {"jobs": [self.job,
            {"job_id": "basic", "task_name": "preprocess_science", "complete": True},
            {"job_id": "sky", "task_name": "sky", "complete": True},
        ]}
        self.object = {"job_id": "basic", "recipe": "muse_scibasic", "status": "succeeded",
                       "products": [{"category": "PIXTABLE_OBJECT", "path": f"/basic/{i:02d}.fits"}
                                    for i in range(24, 0, -1)]}
        self.sky = {"job_id": "sky", "recipe": "muse_create_sky", "status": "succeeded",
                    "products": [{"category": category, "path": f"/sky/{category}.fits"}
                                 for category in ("SKY_MASK", "SKY_CONTINUUM", "SKY_LINES")]}

    def test_uses_two_receipts_and_keeps_sky_diagnostics(self):
        result = plan(self.organization, "object", self.object, self.sky)
        self.assertEqual((result["object_job_id"], result["sky_job_id"]), ("basic", "sky"))
        self.assertEqual(len(result["inputs"]), 32)
        self.assertEqual([item["category"] for item in result["inputs"][6:8]],
                         ["SKY_LINES", "SKY_CONTINUUM"])
        self.assertEqual(result["inputs"][8:], self.object["products"][::-1])
        self.assertEqual(result["parameters"]["save"], "cube,individual,skymodel")
        self.assertEqual(result["parameters"]["dx"], 0.025)

    def test_rejects_another_object_or_failed_sky(self):
        with self.assertRaisesRegex(ValueError, "preprocess_science receipt"):
            plan(self.organization, "object", self.object | {"job_id": "other"}, self.sky)
        with self.assertRaisesRegex(ValueError, "sky receipt"):
            plan(self.organization, "object", self.object, self.sky | {"status": "failed"})

    def test_rejects_missing_sky_product_and_duplicate_pixel_table(self):
        self.sky["products"].pop()
        with self.assertRaisesRegex(ValueError, "SKY_LINES"):
            plan(self.organization, "object", self.object, self.sky)
        self.sky["products"].append({"category": "SKY_LINES", "path": "/sky/SKY_LINES.fits"})
        self.object["products"][0] = self.object["products"][1]
        with self.assertRaisesRegex(ValueError, "Duplicate FITS paths"):
            plan(self.organization, "object", self.object, self.sky)

    def test_wfm_cannot_use_nfm_sampling(self):
        self.job["setup"]["ins.mode"] = "WFM-NOAO-N"
        with self.assertRaisesRegex(ValueError, "NFM-AO-N"):
            plan(self.organization, "object", self.object, self.sky)
