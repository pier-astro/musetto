"""Exercise the EDPS OB worker's alignment breakpoint, retention and exit paths."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from astropy.io import fits
from astropy.wcs import WCS
import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import edps_ob  # noqa: E402


class _Right:
    def __init__(self, value):
        self._value = value

    def is_left(self):
        return False

    def get(self):
        return self._value


@dataclass
class _FileRef:
    name: str
    category: str = ""


@dataclass
class _StatusValue:
    value: str


@dataclass
class _StatusReply:
    status: _StatusValue


@dataclass
class _Breakpoint:
    job_id: str
    state: _StatusValue


@dataclass
class _BreakpointList:
    breakpoints: list[_Breakpoint]


@dataclass
class _SubmittedJob:
    job_id: str
    task_name: str
    input_files: list[_FileRef] = field(default_factory=list)
    input_job_ids: list[str] = field(default_factory=list)


@dataclass
class _Submitted:
    jobs: list[_SubmittedJob]


@dataclass
class _JobDetail:
    job_id: str
    task_name: str
    status: str
    output_files: list[_FileRef]

    def model_dump(self, mode="json"):
        return {
            "status": self.status,
            "output_files": [{"name": f.name, "category": f.category} for f in self.output_files],
            "configuration": {"job_id": self.job_id, "task_name": self.task_name},
        }


def _write_test_cube_and_fov(cube_path, fov_path, exposures):
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [6.0, 6.0]
    wcs.wcs.cdelt = [-0.025 / 3600.0, 0.025 / 3600.0]
    wcs.wcs.crval = [193.052, -13.415]
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]

    nz, ny, nx = 40, 12, 12
    primary = fits.PrimaryHDU()
    primary.header["SPECSYS"] = "BARYCENT"
    for idx, exp in enumerate(exposures, start=1):
        primary.header[f"PROV{idx}"] = f"{exp}.fits"

    data_hdr = wcs.to_header()
    data_hdr["CTYPE3"] = "AWAV"
    data_hdr["CUNIT3"] = "angstrom"
    data_hdr["CRVAL3"] = 8000.0
    data_hdr["CRPIX3"] = 1.0
    data_hdr["CD3_3"] = 1.25
    data_hdr["SPECSYS"] = "BARYCENT"
    data_hdr["BUNIT"] = "10**(-20)erg.s**(-1).cm**(-2).angstrom**(-1)"

    data = np.full((nz, ny, nx), 18.5, dtype=np.float32)
    stat = np.ones((nz, ny, nx), dtype=np.float32)
    fits.HDUList([
        primary,
        fits.ImageHDU(data=data, header=data_hdr, name="DATA"),
        fits.ImageHDU(data=stat, header=data_hdr, name="STAT"),
    ]).writeto(cube_path, overwrite=True)

    white = np.full((ny, nx), 18.5, dtype=np.float32)
    fits.HDUList([
        fits.PrimaryHDU(),
        fits.ImageHDU(data=white, header=wcs.to_header(), name="DATA"),
    ]).writeto(fov_path, overwrite=True)


def _write_offset_table(path, *, flag=1, ssim=0.85, rows=4, finite=True):
    primary = fits.PrimaryHDU()
    if flag is not None:
        primary.header["HIERARCH ESO QC ALIGNMENT FLAG"] = flag
    if ssim is not None:
        primary.header["HIERARCH ESO QC SSIM"] = ssim
    ra = np.zeros(rows, dtype=float)
    dec = np.zeros(rows, dtype=float)
    if not finite and rows:
        ra[0] = np.nan
    table = fits.BinTableHDU.from_columns([
        fits.Column(name="DATE_OBS", format="23A", array=[f"2025-04-27T02:0{i}:00.000" for i in range(rows)]),
        fits.Column(name="RA_OFFSET", format="1D", array=ra),
        fits.Column(name="DEC_OFFSET", format="1D", array=dec),
    ])
    fits.HDUList([primary, table]).writeto(path, overwrite=True)


class _FakeEDPSClient:
    def __init__(self, states, details, alignment_id, *, paused=True):
        self.states = dict(states)
        self.details = details
        self.alignment_id = alignment_id
        self.paused = paused
        self.continued = []

    def get_job_status(self, job_id):
        return _Right(_StatusReply(_StatusValue(self.states[job_id])))

    def get_job_details(self, job_id):
        return _Right(self.details[job_id])

    def list_breakpoints_state(self):
        if self.paused:
            return _Right(_BreakpointList([_Breakpoint(self.alignment_id, _StatusValue("STOPPED_ON_BREAKPOINT"))]))
        return _Right(_BreakpointList([]))

    def continue_execution(self, alignment_uuid):
        self.continued.append(str(alignment_uuid))
        self.paused = False
        for job_id in self.states:
            self.states[job_id] = "COMPLETED"
        return _Right(None)


class EdpsObWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.shared = self.root / "shared"
        self.scratch = self.root / "scratch"
        self.shared.mkdir()
        self.scratch.mkdir()
        self.exposures = [f"MUSE.2025-04-27T02:0{i}:00.000" for i in range(4)]
        manifest = {
            "ob_id": 4246996,
            "mode": "NFM-AO-N",
            "files": [{"id": exp, "category": "OBJECT", "path": f"raw/{exp}.fits.fz"} for exp in self.exposures],
        }
        (self.shared / "manifest.json").write_text(json.dumps(manifest))
        self.bundle = {
            "host": "cluster",
            "center_deg": [193.052, -13.415],
            "window_angstrom": [8000.0, 8040.0],
            "aperture_arcsec": [0.02, 0.12],
        }
        self.align_id = "82932f0b-197a-4d4e-b792-fc9efccd8845"
        self.comb_id = "094dafbb-e80f-44c3-8bcc-36536896e412"
        self.align_dir = self.scratch / "products/MUSE/alignment" / self.align_id
        self.align_dir.mkdir(parents=True)
        (self.align_dir / "esorex.log").write_text("[ INFO ] muse_exp_align finished\n")
        report_dir = self.align_dir / "muse_science_alignment"
        report_dir.mkdir()
        (report_dir / "MUSE_preview_fov.png").write_bytes(b"\x89PNG\r\n\x1a\npanel")

        jobs = [
            _SubmittedJob("03062da5-3cbf-4911-8a1d-ab59902aac48", "preprocess_sky"),
            _SubmittedJob("8e4f08b2-983b-4585-8597-8add9da49803", "sky"),
            _SubmittedJob("0ed87377-0821-48a3-9ede-0641f6196ae2", "source_detection"),
            _SubmittedJob(self.align_id, "alignment"),
            _SubmittedJob(self.comb_id, "object_combination"),
        ]
        self.details = {}
        self.states = {}
        for j in jobs:
            self.states[j.job_id] = "COMPLETED"
            self.details[j.job_id] = _JobDetail(j.job_id, j.task_name, "COMPLETED", [])
        self.states[self.align_id] = "RUNNING"
        self.states[self.comb_id] = "CREATED"

        for idx, exp in enumerate(self.exposures):
            pre_id = f"00000000-0000-4000-8000-00000000010{idx}"
            obj_id = f"00000000-0000-4000-8000-00000000020{idx}"
            jobs.append(_SubmittedJob(pre_id, "preprocess_science",
                                      input_files=[_FileRef(f"/data/{exp}.fits.fz", "OBJECT")]))
            jobs.append(_SubmittedJob(obj_id, "object", input_job_ids=[pre_id]))
            obj_dir = self.scratch / "products/MUSE/object" / obj_id
            obj_dir.mkdir(parents=True)
            cube = obj_dir / "DATACUBE_FINAL.fits"
            cube.write_bytes(f"INDIVIDUAL_CUBE_{exp}".encode())
            (obj_dir / "esorex.log").write_text(f"[ INFO ] scipost {exp} ok\n")
            self.states[pre_id] = "COMPLETED"
            self.states[obj_id] = "COMPLETED"
            self.details[pre_id] = _JobDetail(pre_id, "preprocess_science", "COMPLETED", [])
            self.details[obj_id] = _JobDetail(obj_id, "object", "COMPLETED",
                                              [_FileRef(str(cube), "DATACUBE_FINAL")])

        comb_dir = self.scratch / "products/MUSE/object_combination" / self.comb_id
        comb_dir.mkdir(parents=True)
        comb_cube = comb_dir / "DATACUBE_COMBINED.fits"
        comb_fov = comb_dir / "IMAGE_FOV_COMBINED_0001.fits"
        _write_test_cube_and_fov(comb_cube, comb_fov, self.exposures)
        self.details[self.comb_id] = _JobDetail(
            self.comb_id, "object_combination", "COMPLETED",
            [_FileRef(str(comb_cube), "DATACUBE_COMBINED"), _FileRef(str(comb_fov), "IMAGE_FOV_COMBINED")],
        )
        self.submitted = _Submitted(jobs)

    def test_passing_alignment_releases_native_combination(self):
        offset = self.align_dir / "OFFSET_LIST.fits"
        _write_offset_table(offset, flag=1, ssim=0.85, rows=4)
        (self.align_dir / "products.json").write_text(json.dumps([
            {"category": "OFFSET_LIST", "name": str(offset)},
        ]))
        client = _FakeEDPSClient(self.states, self.details, self.align_id)

        def fake_assess(*, cube, image, center, output, window, aperture):
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            report = {
                "cube": str(cube),
                "progenitors": [f"{exp}.fits" for exp in self.exposures],
                "positive_stat_and_finite_data_fraction": 0.9,
                "status": "coverage_passed",
            }
            (output / "qa.json").write_text(json.dumps(report))
            (output / "overview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            return report

        with patch.object(edps_ob, "assess", side_effect=fake_assess):
            receipt = edps_ob.execute_workflow(
                client, self.submitted, shared=self.shared, scratch=self.scratch,
                bundle=self.bundle, selected=set(self.exposures), version="1.8.1",
                condor_id="501.0", poll_seconds=0,
            )
        self.assertEqual(client.continued, [self.align_id])
        self.assertEqual(receipt["status"], "succeeded")
        self.assertTrue(Path(receipt["cube_path"]).is_file())
        self.assertTrue(Path(receipt["qa_path"]).is_file())

    def test_flagged_alignment_retains_products_before_publishing_and_exits_immediately(self):
        # Injected fixture evidence: flag=0 and low SSIM=0.31 trigger alignment review.
        offset = self.align_dir / "OFFSET_LIST.fits"
        _write_offset_table(offset, flag=0, ssim=0.31, rows=4)
        (self.align_dir / "products.json").write_text(json.dumps([
            {"category": "OFFSET_LIST", "name": str(offset)},
        ]))
        client = _FakeEDPSClient(self.states, self.details, self.align_id)

        real_save = edps_ob.save
        published_order = []

        def tracked_save(path, value):
            target = Path(path)
            if target.name in {"alignment-decision.json", "handoff.json"}:
                published_order.append(target.name)
                for exp in self.exposures:
                    retained_cube = self.shared / "retained" / f"{exp}-DATACUBE_FINAL.fits"
                    self.assertTrue(
                        retained_cube.is_file() and retained_cube.stat().st_size > 0,
                        f"{target.name} published before retained cube {retained_cube} existed",
                    )
                self.assertTrue((self.shared / "alignment/OFFSET_LIST.fits").is_file())
                self.assertTrue((self.shared / "alignment/muse_science_alignment/MUSE_preview_fov.png").is_file())
            return real_save(path, value)

        with patch.object(edps_ob, "save", side_effect=tracked_save):
            receipt = edps_ob.execute_workflow(
                client, self.submitted, shared=self.shared, scratch=self.scratch,
                bundle=self.bundle, selected=set(self.exposures), version="1.8.1",
                condor_id="502.0", poll_seconds=0,
            )

        self.assertEqual(client.continued, [])
        self.assertEqual(published_order, ["alignment-decision.json", "handoff.json"])
        self.assertFalse((self.shared / "alignment-choice.json").exists())
        self.assertEqual(receipt["status"], "needs_review")
        decision = json.loads((self.shared / "alignment-decision.json").read_text())
        self.assertNotIn("deadline_unix", decision)
        self.assertIn("ESO QC ALIGNMENT FLAG=0", decision["failed_check"])
        self.assertIn("ESO QC SSIM=0.31", decision["failed_check"])
        self.assertEqual(len(decision["cube_paths"]), 4)

    def test_missing_and_unreadable_alignment_diagnostics_still_retain_individual_cubes(self):
        cases = [
            ("missing_offset", "[]", None, "missing_offset_table", False),
            ("unreadable_offset", None, b"NOT_A_FITS_FILE", "unreadable_offset_table", True),
            ("unreadable_inventory", "{corrupt-json", None, "unreadable_alignment_inventory", False),
        ]
        for label, products_text, offset_bytes, expected_check, has_offset in cases:
            with self.subTest(case=label), TemporaryDirectory() as sub_dir:
                shared = Path(sub_dir) / "shared"
                shared.mkdir()
                (shared / "manifest.json").write_bytes((self.shared / "manifest.json").read_bytes())
                offset = self.align_dir / "OFFSET_LIST.fits"
                if offset.exists():
                    offset.unlink()
                if offset_bytes is not None:
                    offset.write_bytes(offset_bytes)
                products_file = self.align_dir / "products.json"
                if products_text is None:
                    products_file.write_text(json.dumps([{"category": "OFFSET_LIST", "name": str(offset)}]))
                else:
                    products_file.write_text(products_text)

                client = _FakeEDPSClient(self.states, self.details, self.align_id)
                receipt = edps_ob.execute_workflow(
                    client, self.submitted, shared=shared, scratch=self.scratch,
                    bundle=self.bundle, selected=set(self.exposures), version="1.8.1",
                    condor_id="503.0", poll_seconds=0,
                )
                self.assertEqual(client.continued, [])
                self.assertEqual(receipt["status"], "needs_review")
                decision = json.loads((shared / "alignment-decision.json").read_text())
                self.assertEqual(decision["failed_check"], expected_check)
                self.assertEqual(bool(decision["offset_table"]), has_offset)
                self.assertEqual(len(decision["cube_paths"]), 4)
                self.assertTrue(all(Path(p).is_file() for p in decision["cube_paths"]))

    def test_recipe_failure_retains_native_logs_before_raising(self):
        failed_obj = "00000000-0000-4000-8000-000000000200"
        self.states[failed_obj] = "FAILED"
        self.details[failed_obj].status = "FAILED"
        obj_dir = self.scratch / "products/MUSE/object" / failed_obj
        (obj_dir / "esorex.log").write_text("[ ERROR ] muse_scipost: singular covariance\n")
        client = _FakeEDPSClient(self.states, self.details, self.align_id, paused=False)
        with self.assertRaisesRegex(RuntimeError, "EDPS did not complete"):
            edps_ob.execute_workflow(
                client, self.submitted, shared=self.shared, scratch=self.scratch,
                bundle=self.bundle, selected=set(self.exposures), version="1.8.1",
                condor_id="504.0", poll_seconds=0,
            )
        retained_log = self.shared / "native-logs" / f"object-{failed_obj}" / "esorex.log"
        self.assertTrue(retained_log.is_file())
        self.assertIn("singular covariance", retained_log.read_text())
