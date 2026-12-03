"""Exercise notebook restart, idempotent submission, and bounded QA answers."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from musetto.review import assess, decide, review
from musetto.runs import RunResult
from musetto.workflow import prepare, run, status

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_edps_ob import (  # noqa: E402
    _FakeEDPSClient,
    _FileRef,
    _JobDetail,
    _Submitted,
    _SubmittedJob,
    _write_offset_table,
    edps_ob,
)


def _local_ssh(execution, command, *, script=None):
    if command[0] == "python3":
        cmd = [sys.executable, *command[1:]]
    else:
        cmd = command
    completed = subprocess.run(cmd, input=script, text=True, capture_output=True, check=False)
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or "local ssh shim failed")
    return completed.stdout


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, MUSETTO_WORKFLOW_DIR=str(self.store)))
        inventory = dict(ob_id=4, programme="P", mode="NFM-AO-N", files=[
            dict(id="one", category="OBJECT"), dict(id="two", category="OBJECT")])
        manifest = self.store / "manifest.json"
        manifest.write_text(json.dumps(inventory))
        request = self.store / "request.json"
        request.write_text("{}")
        self.work_dir = self.store / "cluster_work"
        self.work_dir.mkdir()
        profile = dict(manifest=str(manifest), request=str(request), dataset_root="/data",
                       center_deg=[1, 2], cluster=dict(host="cluster", work_dir=str(self.work_dir),
                       scheduler=dict(cpus=32, memory="160GB", disk="180GB")))
        (self.store / "4.json").write_text(json.dumps(profile))
        self.groups = pd.DataFrame(index=pd.MultiIndex.from_tuples([("P", "NFM-AO-N", 4)]))

    def test_new_plan_and_restart_attach_to_one_job(self):
        active = dict(job="123.0", state="running", reason=None)
        with patch("musetto.workflow.prepare_bundle") as stage, patch("musetto.workflow.run_job") as submit:
            submit.return_value = RunResult("submitted", "submitted", "123.0", None, None, None)
            plan = prepare(observations=self.groups, ob_id=4)
            receipt = run(plan=plan, reopen=False)
            with patch("musetto.workflow.scheduler_status", return_value=active), patch("musetto.workflow._ssh", return_value=""):
                self.assertEqual(status(run_id=receipt["run_id"])["status"], "running")
                second = prepare(observations=self.groups, ob_id=4)
                self.assertEqual(second.registered_run, receipt["run_id"])
                self.assertEqual(run(plan=second)["run_id"], receipt["run_id"])
                self.assertEqual(run(plan=plan, reopen=False)["job_id"], "123.0")
            stage.assert_called_once()
            submit.assert_called_once()

    def test_recover_prepared_run_after_staging_failure(self):
        plan = prepare(observations=self.groups, ob_id=4)
        with patch("musetto.workflow.prepare_bundle", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                run(plan=plan)
        with patch("musetto.workflow._ssh", return_value=""):
            self.assertEqual(status(run_id=plan.run_id)["status"], "submission_unconfirmed")
        with patch("musetto.workflow.prepare_bundle"), patch("musetto.workflow.run_job") as submit:
            submit.return_value = RunResult("submitted", "submitted", "123.0", None, None, None)
            new_plan = prepare(observations=self.groups, ob_id=4)
            self.assertEqual(run(plan=new_plan)["run_id"], plan.run_id)

    def test_answer_survives_graph_reconstruction(self):
        qa = dict(cube="/work/cube.fits", status="insufficient_coverage", window_channels=4,
                  valid_channels=2, window_median=None, aperture_arcsec=[0.3, 1.3],
                  window_air_angstrom=[9310, 9316])
        prompt = assess(run_id="flagged", qa=qa)
        self.assertEqual(review(run_id="flagged"), prompt)
        self.assertEqual(prompt["stage"], "measurement")
        self.assertIn("deliver_cube_with_coverage_flag", prompt["consequences"])
        with self.assertRaisesRegex(ValueError, "choices"):
            decide(run_id="flagged", choice="rerun")
        outcome = decide(run_id="flagged", choice="hold_measurement")
        self.assertEqual(assess(run_id="flagged", qa=qa), outcome)
        self.assertEqual(decide(run_id="flagged", choice="hold_measurement"), outcome)
        with self.assertRaisesRegex(ValueError, "already"):
            decide(run_id="flagged", choice="deliver_cube_with_coverage_flag")

    def test_sky_alternate_review_behavior_preserved(self):
        evidence_path = self.store / "runs/sky-case.evidence.json"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(json.dumps({
            "coverage": "coverage_passed",
            "flagged": True,
            "window_air_angstrom": [9310, 9316],
            "aperture_arcsec": [0.35, 1.3],
            "minimum_channels": 3,
            "channels_if_masked": 2,
            "alternate": {"refit": 16.960815241645385, "fixed": 23.19342926038079, "tolerance": 0.05},
        }))
        prompt = review(run_id="sky-case")
        self.assertEqual(prompt["status"], "needs_review")
        self.assertEqual(prompt["choices"], ["compare_saved_alternate", "hold_measurement"])
        self.assertIn("recommendation", prompt)
        outcome = decide(run_id="sky-case", choice="compare_saved_alternate")
        self.assertEqual(outcome["status"], "keep_baseline")
        self.assertTrue(outcome["sensitive_to_sky_treatment"])
        self.assertAlmostEqual(outcome["relative_change"], 0.36747137, places=6)
        self.assertEqual(decide(run_id="sky-case", choice="compare_saved_alternate"), outcome)

    def test_status_never_submits_and_reports_ready_product_and_measurement(self):
        run_id = "ob4-readycase"
        job_dir = self.work_dir / run_id
        (job_dir / "retained").mkdir(parents=True)
        (job_dir / "combined-qa").mkdir(parents=True)
        cube_path = job_dir / "retained/DATACUBE_COMBINED.fits"
        cube_path.write_bytes(b"CUBE")
        fig_path = job_dir / "combined-qa/overview.png"
        fig_path.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        ))
        qa_path = job_dir / "combined-qa/qa.json"
        qa_path.write_text(json.dumps({
            "cube": str(cube_path),
            "status": "coverage_passed",
            "aperture_arcsec": [0.35, 1.3],
            "window_air_angstrom": [8000, 8500],
            "valid_channels": 400,
            "window_channels": 400,
            "window_median": 18.458,
            "flux_density_unit_per_spaxel": "10**(-20)erg.s**(-1).cm**(-2).angstrom**(-1)",
            "spectral_frame": "BARYCENT",
        }))
        manifest = Path(json.loads((self.store / "4.json").read_text())["manifest"])
        handoff = {
            "status": "succeeded",
            "condor_job_id": "701.0",
            "target": "object_combination",
            "object_exposure_ids": ["one", "two"],
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "cube_path": str(cube_path),
            "qa_path": str(qa_path),
            "figure": str(fig_path),
        }
        (job_dir / "handoff.json").write_text(json.dumps(handoff))
        runs_dir = self.store / "runs"
        runs_dir.mkdir(exist_ok=True)
        profile = json.loads((self.store / "4.json").read_text())
        (runs_dir / f"{run_id}.json").write_text(json.dumps({
            "profile": profile,
            "ob_id": 4,
            "reopen": True,
            "sha256": handoff["manifest_sha256"],
            "request_sha256": hashlib.sha256((self.store / "request.json").read_bytes()).hexdigest(),
            "job_dir": str(job_dir),
            "job_id": "701.0",
            "object_ids": ["one", "two"],
        }))

        commands = []

        def tracked_ssh(execution, command, *, script=None):
            commands.append((command, script))
            self.assertNotIn("condor_submit", " ".join(command) + (script or ""))
            return _local_ssh(execution, command, script=script)

        sched = {"job": "701.0", "state": "succeeded", "exit_code": 0, "reason": None}
        with (patch("musetto.workflow.prepare_bundle") as stage,
              patch("musetto.workflow.run_job") as submit,
              patch("musetto.runs._submit_staged") as raw_submit,
              patch("musetto.workflow.scheduler_status", return_value=sched),
              patch("musetto.workflow._ssh", side_effect=tracked_ssh),
              patch("musetto.runs._ssh", side_effect=tracked_ssh),
              patch("IPython.display.display") as display_mock):
            out = status(run_id=run_id, show_qa=True)

            qa = json.loads(qa_path.read_text())
            qa.update(status="insufficient_coverage", valid_channels=2, window_median=None)
            qa_path.write_text(json.dumps(qa))
            self.assertEqual(status(run_id=run_id, show_qa=False)["status"], "needs_review")
            self.assertEqual(display_mock.call_count, 2)
            decide(run_id=run_id, choice="hold_measurement")
            self.assertEqual(status(run_id=run_id, show_qa=False)["status"], "hold_measurement")
            self.assertEqual(status(run_id=run_id)["status"], "hold_measurement")
            rendered = display_mock.call_args_list[-2].args[0].data
            self.assertIn("Measurement held", rendered)
            self.assertNotIn("Measurement passed", rendered)

            # A separate review can release the cube while preserving the flag.
            delivery_id = run_id + "-delivery"
            (runs_dir / f"{delivery_id}.json").write_bytes((runs_dir / f"{run_id}.json").read_bytes())
            status(run_id=delivery_id, show_qa=False)
            decide(run_id=delivery_id, choice="deliver_cube_with_coverage_flag")
            self.assertEqual(status(run_id=delivery_id)["status"], "deliver_cube_with_coverage_flag")
            self.assertIn("Cube delivered with coverage flag", display_mock.call_args_list[-2].args[0].data)

        stage.assert_not_called()
        submit.assert_not_called()
        raw_submit.assert_not_called()
        self.assertTrue(commands)
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(out["product"], {"kind": "combined_cube", "path": str(cube_path)})
        self.assertEqual(out["measurement"]["status"], "coverage_passed")
        self.assertEqual(out["measurement"]["valid_channels"], 400)
        self.assertAlmostEqual(out["measurement"]["window_median"], 18.458)
        self.assertEqual(display_mock.call_count, 6)

    def test_flagged_alignment_pending_question_and_decisions_across_fresh_processes(self):
        # Exercise worker retention/exit with injected flagged alignment, then test fresh processes.
        exposures = [f"MUSE.2025-04-27T02:0{i}:00.000" for i in range(4)]
        manifest = self.store / "manifest4.json"
        manifest.write_text(json.dumps({
            "ob_id": 4, "programme": "P", "mode": "NFM-AO-N",
            "files": [{"id": exp, "category": "OBJECT", "path": f"raw/{exp}.fits.fz"} for exp in exposures],
        }))
        profile = json.loads((self.store / "4.json").read_text())
        profile["manifest"] = str(manifest)
        (self.store / "4.json").write_text(json.dumps(profile))

        run_id = "ob4-alignreview"
        shared = self.work_dir / run_id
        scratch = self.store / "worker_scratch"
        shared.mkdir()
        scratch.mkdir()
        (shared / "manifest.json").write_bytes(manifest.read_bytes())

        align_id = "82932f0b-197a-4d4e-b792-fc9efccd8845"
        comb_id = "094dafbb-e80f-44c3-8bcc-36536896e412"
        align_dir = scratch / "products/MUSE/alignment" / align_id
        align_dir.mkdir(parents=True)
        offset = align_dir / "OFFSET_LIST.fits"
        # Injected fixture evidence: flag=0 and minimum_ssim=0.31 (< 0.5).
        _write_offset_table(offset, flag=0, ssim=0.31, rows=4)
        (align_dir / "products.json").write_text(json.dumps([{"category": "OFFSET_LIST", "name": str(offset)}]))
        (align_dir / "esorex.log").write_text("[ INFO ] muse_exp_align finished\n")

        jobs = [
            _SubmittedJob("03062da5-3cbf-4911-8a1d-ab59902aac48", "preprocess_sky"),
            _SubmittedJob("8e4f08b2-983b-4585-8597-8add9da49803", "sky"),
            _SubmittedJob("0ed87377-0821-48a3-9ede-0641f6196ae2", "source_detection"),
            _SubmittedJob(align_id, "alignment"),
            _SubmittedJob(comb_id, "object_combination"),
        ]
        states = {j.job_id: "COMPLETED" for j in jobs}
        states[align_id] = "RUNNING"
        states[comb_id] = "CREATED"
        details = {j.job_id: _JobDetail(j.job_id, j.task_name, states[j.job_id], []) for j in jobs}
        for idx, exp in enumerate(exposures):
            pre_id = f"00000000-0000-4000-8000-00000000010{idx}"
            obj_id = f"00000000-0000-4000-8000-00000000020{idx}"
            jobs.append(_SubmittedJob(pre_id, "preprocess_science",
                                      input_files=[_FileRef(f"/data/{exp}.fits.fz", "OBJECT")]))
            jobs.append(_SubmittedJob(obj_id, "object", input_job_ids=[pre_id]))
            obj_dir = scratch / "products/MUSE/object" / obj_id
            obj_dir.mkdir(parents=True)
            cube = obj_dir / "DATACUBE_FINAL.fits"
            cube.write_bytes(f"CUBE_{exp}".encode())
            states[pre_id] = "COMPLETED"
            states[obj_id] = "COMPLETED"
            details[pre_id] = _JobDetail(pre_id, "preprocess_science", "COMPLETED", [])
            details[obj_id] = _JobDetail(obj_id, "object", "COMPLETED", [_FileRef(str(cube), "DATACUBE_FINAL")])

        client = _FakeEDPSClient(states, details, align_id)
        edps_ob.execute_workflow(
            client, _Submitted(jobs), shared=shared, scratch=scratch,
            bundle={"host": "cluster", "center_deg": [1.0, 2.0],
                    "window_angstrom": [8000.0, 8500.0], "aperture_arcsec": [0.35, 1.3]},
            selected=set(exposures), version="1.8.1", condor_id="801.0", poll_seconds=0,
        )

        runs_dir = self.store / "runs"
        runs_dir.mkdir(exist_ok=True)
        (runs_dir / f"{run_id}.json").write_text(json.dumps({
            "profile": profile,
            "ob_id": 4,
            "reopen": False,
            "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "request_sha256": hashlib.sha256((self.store / "request.json").read_bytes()).hexdigest(),
            "job_dir": str(shared),
            "job_id": "801.0",
            "object_ids": exposures,
        }))

        def run_in_fresh_process(snippet):
            driver = f"""
import json, subprocess, sys
from unittest.mock import patch
from musetto.review import decide, review
from musetto.workflow import status

def local_ssh(execution, command, *, script=None):
    cmd = [sys.executable, *command[1:]] if command[0] == "python3" else command
    res = subprocess.run(cmd, input=script, text=True, capture_output=True, check=True)
    return res.stdout

sched = {{"job": "801.0", "state": "succeeded", "exit_code": 0, "reason": None}}
with (patch("musetto.workflow.scheduler_status", return_value=sched),
      patch("musetto.workflow._ssh", side_effect=local_ssh),
      patch("musetto.runs._ssh", side_effect=local_ssh)):
{snippet}
"""
            env = os.environ | {
                "MUSETTO_WORKFLOW_DIR": str(self.store),
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            }
            proc = subprocess.run([sys.executable, "-c", driver], env=env, text=True, capture_output=True, check=True)
            return json.loads(proc.stdout)

        # Process 1: reconstruct pending question after worker exit.
        first = run_in_fresh_process(f'    print(json.dumps(status(run_id={run_id!r}, show_qa=False)))')
        self.assertEqual(first["status"], "needs_review")
        q = first["review"]
        self.assertEqual(q["stage"], "alignment")
        self.assertEqual(q["exposures"], exposures)
        self.assertEqual(len(q["usable_products"]), 4)
        self.assertIn("ESO QC ALIGNMENT FLAG=0", q["failed_check"])
        self.assertEqual(q["choices"], ["accept_individual_cubes", "leave_combination_pending"])
        self.assertTrue(q["diagnostic"]["offset_table"].endswith("OFFSET_LIST.fits"))

        # Process 2: leave combination pending (twice) without locking out future action.
        pending = run_in_fresh_process(f"""
    a = decide(run_id={run_id!r}, choice="leave_combination_pending")
    b = decide(run_id={run_id!r}, choice="leave_combination_pending")
    assert a == b
    print(json.dumps(a))
""")
        self.assertEqual(pending["status"], "needs_review")

        # Process 3: verify still pending via status, then accept individual cubes and check idempotence.
        accepted = run_in_fresh_process(f"""
    still_pending = status(run_id={run_id!r}, show_qa=False)
    assert still_pending["status"] == "needs_review"
    one = decide(run_id={run_id!r}, choice="accept_individual_cubes")
    two = decide(run_id={run_id!r}, choice="accept_individual_cubes")
    assert one == two
    try:
        decide(run_id={run_id!r}, choice="leave_combination_pending")
    except ValueError:
        conflict_blocked = True
    else:
        conflict_blocked = False
    print(json.dumps({{"accepted": one, "conflict_blocked": conflict_blocked}}))
""")
        self.assertTrue(accepted["conflict_blocked"])
        self.assertEqual(accepted["accepted"]["status"], "individual_cubes")

        # Process 4: durable accepted answer survives another process restart.
        reopened = run_in_fresh_process(f'    print(json.dumps(status(run_id={run_id!r}, show_qa=False)))')
        self.assertEqual(reopened["status"], "individual_cubes")
        self.assertEqual(reopened["action"], "reused")
        self.assertEqual(len(reopened["usable_products"]), 4)

    def test_alignment_status_handles_corrupt_decision_and_blocks_missing_retained_cubes(self):
        run_id = "ob4-corruptdiag"
        job_dir = self.work_dir / run_id
        (job_dir / "retained").mkdir(parents=True)
        c1 = job_dir / "retained/one-DATACUBE_FINAL.fits"
        c2 = job_dir / "retained/two-DATACUBE_FINAL.fits"
        c1.write_bytes(b"CUBE1")
        c2.write_bytes(b"CUBE2")
        (job_dir / "alignment-decision.json").write_text("{corrupt-json")
        (job_dir / "handoff.json").write_text(json.dumps({
            "status": "needs_review",
            "condor_job_id": "802.0",
            "target": "object_combination",
            "object_exposure_ids": ["one", "two"],
            "cube_paths": [str(c1), str(c2)],
        }))
        profile = json.loads((self.store / "4.json").read_text())
        manifest = Path(profile["manifest"])
        runs_dir = self.store / "runs"
        runs_dir.mkdir(exist_ok=True)
        (runs_dir / f"{run_id}.json").write_text(json.dumps({
            "profile": profile, "ob_id": 4, "reopen": False,
            "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "request_sha256": hashlib.sha256((self.store / "request.json").read_bytes()).hexdigest(),
            "job_dir": str(job_dir), "job_id": "802.0", "object_ids": ["one", "two"],
        }))
        sched = {"job": "802.0", "state": "succeeded", "exit_code": 0, "reason": None}
        with (patch("musetto.workflow.scheduler_status", return_value=sched),
              patch("musetto.workflow._ssh", side_effect=_local_ssh)):
            out = status(run_id=run_id, show_qa=False)
            self.assertEqual(out["status"], "needs_review")
            self.assertEqual(out["review"]["failed_check"], "unreadable_alignment_diagnostic")
            self.assertEqual(out["usable_products"], [str(c1), str(c2)])

            path = job_dir / "handoff.json"
            original = json.loads(path.read_text())
            for change in ({"condor_job_id": "803.0"}, {"target": "other"},
                           {"object_exposure_ids": ["one", "three"]},
                           {"cube_paths": [str(c1), str(c1)]}, {"cube_paths": [str(c2), str(c1)]}):
                path.write_text(json.dumps(original | change))
                self.assertEqual(status(run_id=run_id, show_qa=False)["status"], "failed")
            path.write_text(json.dumps(original))

            # Removing a retained cube blocks publishing/presenting a usable review.
            c2.unlink()
            blocked = status(run_id=run_id, show_qa=False)
            self.assertEqual(blocked["status"], "failed")
            self.assertEqual(blocked["failure"]["failing_step"], "alignment_retention")

    def test_execution_failures_distinguish_breakpoint_inspection_recipe_and_unknown_causes(self):
        profile = json.loads((self.store / "4.json").read_text())
        manifest_sha = hashlib.sha256(Path(profile["manifest"]).read_bytes()).hexdigest()
        req_sha = hashlib.sha256((self.store / "request.json").read_bytes()).hexdigest()
        runs_dir = self.store / "runs"
        runs_dir.mkdir(exist_ok=True)

        def register_case(name, job_id):
            jdir = self.work_dir / name
            jdir.mkdir()
            (runs_dir / f"{name}.json").write_text(json.dumps({
                "profile": profile, "ob_id": 4, "reopen": False,
                "sha256": manifest_sha, "request_sha256": req_sha,
                "job_dir": str(jdir), "job_id": job_id, "object_ids": ["one", "two"],
            }))
            return jdir

        # 1. Labeled fixture of historical EDPS 1.8.1 inspect_breakpoint HTTP 500 error.
        diag_dir = register_case("ob4-breakpoint500", "901.0")
        (diag_dir / "submission.json").write_text(json.dumps({"jobs": [
            {"job_id": "j-pre", "task_name": "preprocess_science", "command": "muse_scibasic"},
            {"job_id": "j-sky", "task_name": "sky", "command": "muse_create_sky"},
            {"job_id": "j-obj", "task_name": "object", "command": "muse_scipost"},
            {"job_id": "j-det", "task_name": "source_detection", "command": "muse_detection"},
            {"job_id": "j-aln", "task_name": "alignment", "command": "muse_exp_align"},
            {"job_id": "j-cmb", "task_name": "object_combination", "command": "muse_exp_combine"},
        ]}))
        (diag_dir / "statuses.json").write_text(json.dumps({
            "j-pre": "COMPLETED", "j-sky": "COMPLETED", "j-obj": "COMPLETED",
            "j-det": "COMPLETED", "j-aln": "RUNNING", "j-cmb": "CREATED",
        }))
        err_file = diag_dir / "ob.901.0.err"
        out_file = diag_dir / "ob.901.0.out"
        log_file = diag_dir / "ob.901.log"
        srv_file = diag_dir / "server-console.log"
        err_file.write_text(
            "Traceback (most recent call last):\n"
            "  File \"ob-attempt-1.py\", line 140, in <module>\n"
            "    alignment_result = unwrap(client.inspect_breakpoint(alignment_id))\n"
            "RuntimeError: 500 Server Error: Internal Server Error for url: "
            "http://127.0.0.1:41235/api/breakpoints/j-aln\n"
        )
        srv_file.write_text(
            "ERROR: pydantic_core._pydantic_core.ValidationError: 2 validation errors for JobInfoDto\n"
        )
        out_file.write_text("EDPS_VERSION 1.8.1\n")
        log_file.write_text("005 (901.000.000) Job terminated.\n")
        sched_diag = {
            "job": "901.0", "state": "failed", "exit_code": 1, "exit_signal": None,
            "reason": None, "stderr": str(err_file), "stdout": str(out_file), "log": str(log_file),
        }

        # 2. Recipe failure in muse_scipost (object task).
        rec_dir = register_case("ob4-recipefail", "902.0")
        (rec_dir / "submission.json").write_text((diag_dir / "submission.json").read_text())
        (rec_dir / "statuses.json").write_text(json.dumps({
            "j-pre": "COMPLETED", "j-sky": "COMPLETED", "j-obj": "FAILED",
            "j-det": "CREATED", "j-aln": "CREATED", "j-cmb": "CREATED",
        }))
        esorex_dir = rec_dir / "native-logs/object-j-obj"
        esorex_dir.mkdir(parents=True)
        esorex_log = esorex_dir / "esorex.log"
        esorex_log.write_text("[ ERROR ] muse_scipost: corrupt STD_RESPONSE table\n")
        rec_err = rec_dir / "worker.902.0.err"
        rec_err.write_text("RuntimeError: EDPS did not complete: {'j-obj': 'FAILED'}\n")
        sched_rec = {
            "job": "902.0", "state": "failed", "exit_code": 1, "exit_signal": None,
            "reason": None, "stderr": str(rec_err), "stdout": None, "log": None,
        }

        # 3. Unknown failure: non-zero exit with only an astropy FITSFixedWarning and no failed task.
        unk_dir = register_case("ob4-unknownfail", "903.0")
        unk_err = unk_dir / "worker.903.0.err"
        unk_err.write_text(
            "WARNING: FITSFixedWarning: 'unitfix' made the change 'Changed units:\n"
            "  'angstrom' -> 'Angstrom'. [astropy.wcs.wcs]\n"
        )
        sched_unk = {
            "job": "903.0", "state": "failed", "exit_code": 1, "exit_signal": None,
            "reason": None, "stderr": str(unk_err), "stdout": None, "log": None,
        }

        with patch("musetto.workflow._ssh", side_effect=_local_ssh):
            with patch("musetto.workflow.scheduler_status", return_value=sched_diag):
                diag_res = status(run_id="ob4-breakpoint500", show_qa=False)
            with patch("musetto.workflow.scheduler_status", return_value=sched_rec):
                rec_res = status(run_id="ob4-recipefail", show_qa=False)
            with patch("musetto.workflow.scheduler_status", return_value=sched_unk):
                unk_res = status(run_id="ob4-unknownfail", show_qa=False)

        err_file.write_text("")
        srv_file.write_text("GET /breakpoints 200 OK")
        with (patch("musetto.workflow._ssh", side_effect=_local_ssh),
              patch("musetto.workflow.scheduler_status", return_value=sched_diag)):
            for state in ("RUNNING", "MISSING"):
                (diag_dir / "statuses.json").write_text(json.dumps({"j-aln": state, "j-obj": "COMPLETED"}))
                result = status(run_id="ob4-breakpoint500", show_qa=False)
                self.assertEqual(result["failure"]["kind"], "unknown")

        self.assertEqual(diag_res["status"], "failed")
        self.assertEqual(diag_res["failure"]["kind"], "diagnostic_inspection_failure")
        self.assertEqual(diag_res["failure"]["failing_step"],
                         "alignment_breakpoint_inspection (EDPS inspect_breakpoint)")
        self.assertEqual(diag_res["failure"]["last_completed_step"], "source_detection")
        self.assertIn("500 Server Error", diag_res["failure"]["error"])
        self.assertIn(str(err_file), diag_res["failure"]["logs"])
        self.assertIn(str(srv_file), diag_res["failure"]["logs"])

        self.assertEqual(rec_res["failure"]["kind"], "recipe_failure")
        self.assertEqual(rec_res["failure"]["failing_step"], "object (muse_scipost)")
        self.assertEqual(rec_res["failure"]["last_completed_step"], "sky")
        self.assertIn("corrupt STD_RESPONSE table", rec_res["failure"]["error"])
        self.assertIn(str(esorex_log), rec_res["failure"]["logs"])

        self.assertEqual(unk_res["failure"]["kind"], "unknown")
        self.assertEqual(unk_res["failure"]["failing_step"], "unknown")
        self.assertIsNone(unk_res["failure"]["last_completed_step"])
        self.assertIsNone(unk_res["failure"]["error"])
        self.assertEqual(unk_res["failure"]["logs"], [str(unk_err)])
