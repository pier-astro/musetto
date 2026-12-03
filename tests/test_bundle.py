"""Check that preparing a worker preserves the approved remote bundle."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from musetto.bundle import prepare_bundle
from musetto.runs import HTCondor, SSH, prepare_reduction


class BundleTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        job = root / "job"
        self.manifest = root / "selection.json"
        dataset = root / "data"
        files = [dict(id=f"OBJECT-{i}", path=f"raw/{i}.fits", category="OBJECT") for i in range(4)]
        files.append(dict(id="SKY", path="raw/sky.fits", category="SKY"))
        self.manifest.write_text(json.dumps(dict(ob_id=1, mode="NFM-AO-N", files=files)))
        self.request = root / "request.json"
        self.request.write_text(json.dumps(dict(
            inputs=[str(dataset / row["path"]) for row in files],
            workflow="muse.muse_wkf", targets=["object_combination"], breakpoint_tasks=["alignment"],
        )))
        plan = prepare_reduction(manifest=self.manifest, ob_id=1, product="combined_cube", job_dir=str(job))
        execution = SSH(host="cluster", work_dir=str(root), environment="/eso/environment.sh",
                        scheduler=HTCondor(cpus=32, memory="160GB", disk="180GB"))
        self.options = dict(plan=plan, execution=execution, request=self.request,
                            dataset_root=str(dataset), center_deg=(193, -13))
        self.job = job

    def test_repeat_preserves_worker_and_rejects_changed_bundle(self):
        def local_ssh(execution, command, *, script):
            result = subprocess.run([sys.executable, *command[1:]], input=script,
                                    capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError(result.stderr.strip())
            return result.stdout

        with patch("musetto.bundle._ssh", side_effect=local_ssh):
            self.assertEqual(prepare_bundle(**self.options), str(self.job))
            self.assertEqual((self.job / "manifest.json").read_bytes(), self.manifest.read_bytes())
            self.assertTrue((self.job / "worker.sh").stat().st_mode & 0o100)
            scheduler_record = self.job / "job-id"
            scheduler_record.write_text("123.0")
            self.assertEqual(prepare_bundle(**self.options), str(self.job))
            with self.assertRaisesRegex(RuntimeError, "different or incomplete bundle"):
                prepare_bundle(**self.options, window_angstrom=(8001, 8500))
            self.assertEqual(scheduler_record.read_text(), "123.0")
            self.assertEqual(json.loads((self.job / "bundle.json").read_text())["window_angstrom"], [8000, 8500])

    def test_mismatched_request_does_not_contact_cluster(self):
        request = json.loads(self.request.read_text())
        request["inputs"].pop()
        self.request.write_text(json.dumps(request))
        with patch("musetto.bundle._ssh") as ssh:
            with self.assertRaisesRegex(ValueError, "match the staged files"):
                prepare_bundle(**self.options)
            ssh.assert_not_called()
