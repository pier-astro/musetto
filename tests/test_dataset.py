"""Check how a selection becomes a reviewable staging plan."""

import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from musetto.dataset import plan


class DatasetTests(unittest.TestCase):
    def test_selected_exposures_keep_only_their_associated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory = root / "inventory.json"
            entries = [
                ("object-a", "OBJECT", ["object-a"]),
                ("object-b", "OBJECT", ["object-b"]),
                ("sky", "SKY", ["sky"]),
                ("bias", "MASTER_BIAS", ["object-a", "object-b"]),
                ("lines", "SKY_LINES", ["sky"]),
                ("flat-b", "MASTER_FLAT", ["object-b"]),
            ]
            inventory.write_text(json.dumps({
                "files": [
                    dict(id=id, category=category, associated_with=links,
                         path=id + ".fits", size_bytes=12, url="https://example.test/file")
                    for id, category, links in entries
                ],
                "associations": [
                    {"science_id": "object-a", "flags": {"complete": "true", "certified": "true"}},
                    {"science_id": "sky", "flags": {"complete": "true", "certified": "true"},
                     "extended_matches": [{"match": "extended"}]},
                ],
            }))
            (root / "bias.fits").write_bytes(b"a" * 12)
            selected = pd.DataFrame([
                {"dataset_id": "object-a", "type": "OBJECT", "exposure_s": 500.},
                {"dataset_id": "sky", "type": "SKY", "exposure_s": 200.},
            ])
            result = plan(inventory, root=root, selected=selected)
            self.assertEqual([entry["id"] for entry in result["files"]],
                             ["object-a", "sky", "bias", "lines"])
            self.assertEqual(result["summary"]["object_exposure_s"], 500.)
            self.assertEqual(result["summary"]["download_bytes"], 36)
            self.assertEqual(result["summary"]["availability"], {"present": 1, "download": 3})
            self.assertEqual(result["summary"]["issues"], ["Review extended matches for sky."])

    def test_local_inventory_reports_missing_inputs_and_unknown_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inventory = root / "inventory.json"
            inventory.write_text(json.dumps({"files": [
                {"id": "local", "category": "OBJECT", "path": "object.fits", "size_bytes": 12},
                {"id": "flat", "category": "MASTER_FLAT", "path": "flat.fits", "size_bytes": 12},
            ]}))
            (root / "object.fits").write_bytes(b"a" * 12)
            result = plan(inventory, root=root)
            self.assertIsNone(result["summary"]["object_exposure_s"])
            self.assertEqual(result["summary"]["availability"], {"present": 1, "missing_local": 1})
            self.assertEqual(result["summary"]["download_bytes"], 0)
            self.assertFalse((root / "metadata").exists())
