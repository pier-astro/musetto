"""Exercise the handoff from a completed EDPS SKY parent to EsoRex."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1] / "scripts"
with patch.object(sys, "path", [str(scripts), *sys.path]):
    from sky import plan


class SkyPlanTests(unittest.TestCase):
    def setUp(self):
        self.calibrations = [
            {"name": f"/calib/{category}.fits", "category": category}
            for category in ("EXTINCT_TABLE", "STD_RESPONSE", "LSF_PROFILE", "SKY_LINES")
        ]
        self.sky = {
            "job_id": "sky", "task_name": "sky", "command": "muse_create_sky",
            "complete": True, "input_job_ids": ["preprocess"], "associated_job_ids": [],
            "input_files": [], "input_filter": [], "input_map": {},
            "associated_files": self.calibrations,
            "parameters": {"recipe_parameters": {
                "muse.muse_create_sky.lambdamin": "4000.0",
                "muse.muse_create_sky.lambdamax": "10000.0",
            }},
        }
        self.organization = {"jobs": [
            self.sky,
            {"job_id": "preprocess", "task_name": "preprocess_sky", "complete": True},
        ]}
        self.products = [
            {"path": f"/work/PIXTABLE_SKY_{ifu:02d}.fits", "category": "PIXTABLE_SKY"}
            for ifu in range(1, 25)
        ]
        self.previous = {"job_id": "preprocess", "status": "succeeded",
                         "products": self.products + [
                             {"path": "/work/SKY_RED.fits", "category": "SKY_RED"}]}

    def test_keeps_pixel_tables_calibrations_and_recipe_settings(self):
        previous = self.previous | {"products": self.previous["products"][::-1]}
        result = plan(self.organization, "sky", previous)
        self.assertEqual((result["recipe"], result["parent_job_id"]), ("muse_create_sky", "preprocess"))
        self.assertEqual(result["inputs"][:24], self.products)
        self.assertEqual(result["inputs"][24:], [
            {"path": item["name"], "category": item["category"]} for item in self.calibrations
        ])
        self.assertEqual(result["parameters"], {
            "fraction": 0.75, "ignore": 0.05, "lambdamin": 4000.0,
            "lambdamax": 10000.0, "lambdaref": 7000.0,
        })

    def test_rejects_another_or_failed_predecessor(self):
        for changes in ({"job_id": "different"}, {"status": "failed"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "preprocessing job"):
                plan(self.organization, "sky", self.previous | changes)

    def test_rejects_missing_and_duplicate_frames(self):
        for products in (self.products[:-1], self.products[:-1] + self.products[:1]):
            with self.subTest(count=len(products)), self.assertRaisesRegex(ValueError, "24 distinct"):
                plan(self.organization, "sky", self.previous | {"products": products})

    def test_rejects_missing_calibration(self):
        self.calibrations.pop()
        with self.assertRaisesRegex(ValueError, "LSF_PROFILE"):
            plan(self.organization, "sky", self.previous)
