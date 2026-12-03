"""Check that reopening a retained reduction has predictable stop conditions."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from musetto.runs import HTCondor, SSH, prepare_reduction, reopen, run


class ReopenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.manifest = root / "manifest.json"
        self.manifest.write_text(json.dumps({"files": [{"id": "object", "category": "OBJECT"},
                                                       {"id": "sky", "category": "SKY"}]}))
        self.receipt = root / "handoff.json"
        self.receipt.write_text(json.dumps({"object_exposure_id": "object", "status": "succeeded",
                                           "manifest_sha256": hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
                                           "cube_path": "/worker/cube.fits", "condor_job_id": "42.0",
                                           "execution_host": "worker"}))

    def test_reopen_same_job(self):
        def lookup(job, *, host):
            self.assertEqual((job, host), ("42.0", "worker"))
            return {"job": job, "state": "succeeded", "exit_code": 0}

        a = reopen(self.manifest, ["object"], [self.receipt], job_status=lookup)
        b = reopen(self.manifest, ["object"], [self.receipt], job_status=lookup)
        self.assertEqual(a, b)
        self.assertEqual(a["cube_path"], "/worker/cube.fits")

    def test_bad_selection_stops_before_scheduler(self):
        def unexpected(*args, **kwargs):
            self.fail("Bad inputs reached scheduler")

        with self.assertRaisesRegex(ValueError, "unique OBJECT IDs"):
            reopen(self.manifest, ["sky"], [self.receipt], job_status=unexpected)
        with self.assertRaisesRegex(LookupError, "No existing reduction"):
            reopen(self.manifest, ["object"], [], job_status=unexpected)
        with self.assertRaises(FileNotFoundError):
            reopen(self.manifest, ["object"], [self.receipt.with_name("missing.json")],
                   job_status=unexpected)
        self.manifest.write_text(self.manifest.read_text() + "\n")
        with self.assertRaisesRegex(LookupError, "reviewed manifest"):
            reopen(self.manifest, ["object"], [self.receipt], job_status=unexpected)

    def test_failed_job_blocks_qa(self):
        def failed(job, *, host):
            return {"job": job, "state": "failed", "exit_code": 1}

        with self.assertRaisesRegex(RuntimeError, "failed; QA is blocked"):
            reopen(self.manifest, ["object"], [self.receipt], job_status=failed)

    def combined_plan(self, **receipt_fields):
        inventory = {"ob_id": 123, "files": [{"id": name, "category": "OBJECT"}
                                             for name in ("a", "b")]}
        self.manifest.write_text(json.dumps(inventory))
        registered = {
            "object_exposure_ids": ["b", "a"], "target": "object_combination",
            "manifest_sha256": hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
            "execution_host": "worker", "condor_job_id": "42.0",
        }
        self.receipt.write_text(json.dumps(registered | receipt_fields))
        return prepare_reduction(manifest=self.manifest,
                                 ob_id=123,
                                 product="combined_cube",
                                 receipts=[self.receipt])

    def test_combined_run_reuses_verified_workspace(self):
        plan = self.combined_plan(status="succeeded",
                                  cube_path="/cluster/work/123/cube.fits",
                                  qa_path="/cluster/work/123/qa.json")
        scheduler = {"job": "42.0", "state": "succeeded", "exit_code": 0}
        with patch("musetto.runs.status", return_value=scheduler) as lookup:
            with self.assertRaisesRegex(LookupError, "No existing reduction"):
                run(plan=plan, execution=SSH(host="worker", work_dir="/other/work"))
            lookup.assert_not_called()
            result = run(plan=plan, execution=SSH(host="worker", work_dir="/cluster/work"))
        lookup.assert_called_once_with("42.0", host="worker")
        self.assertEqual((result.action, result.job_id, result.qa_path),
                         ("reused", "42.0", "/cluster/work/123/qa.json"))

    def test_attach_until_completed_handoff(self):
        plan = self.combined_plan(status="submitted",
                                  run_dir="/cluster/work/123",
                                  qa_path="/cluster/work/123/qa.json")
        cluster = SSH(host="worker", work_dir="/cluster/work")
        with patch("musetto.runs.status") as lookup:
            for state, result_state in (("queued", "queued"), ("running", "running"),
                                        ("succeeded", "awaiting_handoff")):
                with self.subTest(state=state):
                    lookup.return_value = {"job": "42.0", "state": state,
                                           "exit_code": 0 if state == "succeeded" else None}
                    result = run(plan=plan, execution=cluster)
                    self.assertEqual((result.action, result.status, result.job_id),
                                     ("attached", result_state, "42.0"))
                    self.assertIsNone(result.cube_path)
                    self.assertIsNone(result.qa_path)
            receipt = json.loads(self.receipt.read_text())
            receipt.update(status="succeeded", cube_path="/cluster/work/123/cube.fits")
            self.receipt.write_text(json.dumps(receipt))
            result = run(plan=plan, execution=cluster)
            self.assertEqual(result.action, "reused")
            self.assertEqual(result.cube_path, receipt["cube_path"])
            self.assertEqual(result.qa_path, receipt["qa_path"])

    def test_submit_attach_and_open_published_handoff(self):
        previous = self.combined_plan(status="submitted", run_dir="/cluster/work/123")
        plan = prepare_reduction(manifest=previous.manifest,
                                 ob_id=123,
                                 product="combined_cube",
                                 job_dir="/cluster/work/new")
        resources = HTCondor(cpus=1, memory="128MB", disk="16MB")
        cluster = SSH(host="worker", work_dir="/cluster/work", scheduler=resources)
        published = json.dumps({"status": "succeeded", "condor_job_id": "43.0",
                                "target": "object_combination", "object_exposure_ids": ["a", "b"],
                                "cube_path": "/cluster/work/new/cube.fits"})
        states = [{"state": "running", "exit_code": None}, {"state": "succeeded", "exit_code": 0},
                  {"state": "succeeded", "exit_code": 0}]
        with patch("musetto.runs._ssh", side_effect=["submitted 43.0 - 43.0", "attached 43.0 - 43.0",
                                                   "attached 43.0 - 43.0", "", "attached 43.0 - 43.0",
                                                   published]), patch("musetto.runs.status", side_effect=states):
            submitted = run(plan=plan, execution=cluster)
            attached = run(plan=plan, execution=cluster)
            awaiting = run(plan=plan, execution=cluster)
            completed = run(plan=plan, execution=cluster)
        self.assertEqual([x.job_id for x in (submitted, attached, awaiting, completed)], ["43.0"] * 4)
        self.assertEqual((submitted.action, attached.action, awaiting.status, completed.action),
                         ("submitted", "attached", "awaiting_handoff", "reused"))
        self.assertEqual(completed.cube_path, "/cluster/work/new/cube.fits")

    def test_staged_directory_submits_once_and_keeps_its_approved_manifest(self):
        previous = self.combined_plan(status="submitted")
        workspace = self.manifest.parent
        bundle = workspace / "new"
        bundle.mkdir()
        manifest = bundle / "manifest.json"
        manifest.write_bytes(previous.manifest.read_bytes())
        worker = bundle / "worker.sh"
        worker.write_text("#!/bin/sh\nexit 0\n")
        worker.chmod(0o700)
        fake_bin = workspace / "bin"
        fake_bin.mkdir()
        fake_submit = fake_bin / "condor_submit"
        fake_submit.write_text("#!/bin/sh\nprintf 'submit\\n' >> submit-count\nprintf '43.0 - 43.0\\n'\n")
        fake_submit.chmod(0o700)
        plan = prepare_reduction(manifest=manifest,
                                 ob_id=123,
                                 product="combined_cube",
                                 job_dir=str(bundle))
        cluster = SSH(host="worker", work_dir=str(workspace),
                      scheduler=HTCondor(cpus=1, memory="128MB", disk="16MB"))

        def shell(execution, command, *, script=None):
            completed = subprocess.run(command, input=script, text=True, capture_output=True,
                                       env=os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"})
            if completed.returncode:
                raise RuntimeError(completed.stderr.strip())
            return completed.stdout

        with patch("musetto.runs._ssh", side_effect=shell), patch("musetto.runs.status", return_value={
            "state": "queued", "exit_code": None,
        }):
            self.assertEqual(run(plan=plan, execution=cluster).action, "submitted")
            self.assertEqual(run(plan=plan, execution=cluster).action, "attached")
            manifest.write_text(manifest.read_text() + "\n")
            with self.assertRaisesRegex(RuntimeError, "reserved for a different or unconfirmed manifest"):
                run(plan=plan, execution=cluster)
        self.assertEqual((bundle / "submit-count").read_text().splitlines(), ["submit"])

    def test_staged_handoff_attaches_to_pending_alignment_review_and_validates_paths(self):
        previous = self.combined_plan(status="submitted")
        plan = prepare_reduction(manifest=previous.manifest,
                                 ob_id=123,
                                 product="combined_cube",
                                 job_dir="/cluster/work/flagged")
        cluster = SSH(host="worker", work_dir="/cluster/work",
                      scheduler=HTCondor(cpus=1, memory="128MB", disk="16MB"))
        valid_review = json.dumps({
            "status": "needs_review",
            "condor_job_id": "44.0",
            "target": "object_combination",
            "object_exposure_ids": ["a", "b"],
            "cube_paths": ["/cluster/work/flagged/retained/a.fits",
                           "/cluster/work/flagged/retained/b.fits"],
            "offset_table": "/cluster/work/flagged/alignment/OFFSET_LIST.fits",
        })
        escaping_review = json.dumps({
            "status": "needs_review",
            "condor_job_id": "44.0",
            "target": "object_combination",
            "object_exposure_ids": ["a", "b"],
            "cube_paths": ["/cluster/work/other/a.fits"],
        })
        scheduler = {"state": "succeeded", "exit_code": 0}
        with patch("musetto.runs._ssh", side_effect=[
            "attached 44.0 - 44.0", valid_review,
            "attached 44.0 - 44.0", escaping_review,
        ]), patch("musetto.runs.status", return_value=scheduler):
            pending = run(plan=plan, execution=cluster)
            self.assertEqual((pending.action, pending.status, pending.job_id),
                             ("attached", "needs_review", "44.0"))
            self.assertIsNone(pending.cube_path)
            with self.assertRaisesRegex(ValueError, "outside the approved job directory"):
                run(plan=plan, execution=cluster)
