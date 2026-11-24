"""Exercise the inventory boundary with simulated EDPS classifications."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "classify", Path(__file__).parents[1] / "scripts/classify.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ClassifyTests(unittest.TestCase):
    def test_report_keeps_multiple_matches_and_distinguishes_missing_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "inventory.json"
            entries = []
            for name in ("sky", "flat", "unreadable"):
                path = root / f"{name}.fits"
                path.write_bytes(b"dummy")
                entries.append(dict(id=name, path=path.name, category=name.upper(), size_bytes=5))
            manifest.write_text(json.dumps({"files": entries}))
            matches = [(root / "sky.fits", "RAW_SKY"), (root / "sky.fits", "SCIENCE"),
                       (root / "flat.fits", None)]
            with patch.object(module, "_classify", return_value=matches) as edps:
                records = module.classify(manifest, root=root)

            self.assertEqual([item["status"] for item in records],
                             ["classified", "unclassified", "not_read"])
            self.assertEqual(records[0]["manifest_category"], "SKY")
            self.assertEqual(records[0]["edps_categories"], ["RAW_SKY", "SCIENCE"])
            edps.assert_called_once_with([(root / entry["path"]).resolve() for entry in entries])

    def test_missing_or_changed_file_stops_before_edps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "inventory.json"
            path = root / "object.fits"
            manifest.write_text(json.dumps({"files": [
                dict(id="object", path=path.name, category="OBJECT", size_bytes=5),
            ]}))
            with patch.object(module, "_classify") as edps:
                with self.assertRaises(FileNotFoundError):
                    module.classify(manifest, root=root)
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "size differs"):
                    module.classify(manifest, root=root)
                edps.assert_not_called()
