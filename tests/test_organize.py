"""Exercise the EDPS planning report with simulated association results."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1] / "scripts"
with patch.object(sys, "path", [str(scripts), *sys.path]):
    import organize


class OrganizeTests(unittest.TestCase):
    def test_counts_target_jobs_and_keeps_incomplete_association_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "object.fits"
            path.write_bytes(b"dummy")
            manifest = root / "inventory.json"
            manifest.write_text(json.dumps({"files": [
                dict(id="object", path=path.name, category="OBJECT", size_bytes=5),
            ]}))
            config = root / "application.properties"
            associations = [{"task_name": "bias", "complete": False, "optional": False}]
            cases = [
                ([{"task_name": "preprocess_science"}, {"task_name": "object"}], [], "organized"),
                ([{"task_name": "preprocess_science"}],
                 [{"task_name": "object", "association_details": associations}], "review"),
                ([], [], "review"),
            ]
            for jobs, incomplete, expected in cases:
                with self.subTest(status=expected, jobs=jobs):
                    result = dict(jobs=jobs, incomplete_jobs=incomplete,
                                  incomplete_groups=[], files_with_no_jobs=["unused.fits"])
                    with patch.object(organize, "_organize", return_value=result) as edps:
                        report = organize.organize(manifest, root=root, config=config)
                    self.assertEqual(report["summary"]["status"], expected)
                    self.assertEqual(report["summary"]["target_jobs"], int(expected == "organized"))
                    self.assertEqual(report["summary"]["files_with_no_jobs"], 1)
                    self.assertEqual(report["incomplete_jobs"], incomplete)
                    edps.assert_called_once_with([path], config, "object")

    def test_missing_file_prevents_organization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "inventory.json"
            manifest.write_text(json.dumps({"files": [
                dict(id="object", path="missing.fits", category="OBJECT", size_bytes=5),
            ]}))
            with patch.object(organize, "_organize") as edps:
                with self.assertRaises(FileNotFoundError):
                    organize.organize(manifest, root=root, config=root / "application.properties")
                edps.assert_not_called()
