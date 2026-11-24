"""Exercise the generic recipe runner with an EsoRex stand-in."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).parents[1] / "scripts"
with patch.object(sys, "path", [str(scripts), *sys.path]):
    from recipe import run


class RecipeTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.frame = self.root / "sky.fits"
        self.frame.touch()
        self.inputs = [{"path": self.frame, "category": "PIXTABLE_SKY"}]
        self.directory = self.root / "run"
        self.executable = self.root / "esorex"
        self.executable.write_text(f"#!{sys.executable}\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "args = dict(arg[2:].split('=', 1) for arg in sys.argv if arg.startswith('--'))\n"
            "mode = args.get('mode')\n"
            "print('Fake EsoRex console')\n"
            "if mode == 'fail':\n"
            "    sys.exit(9)\n"
            "product = Path(args['output-dir']) / 'SKY_CONTINUUM.fits'\n"
            "if mode != 'missing':\n"
            "    product.touch()\n"
            "Path(args['products-sof']).write_text(json.dumps([\n"
            "    dict(name=str(product), category='SKY_CONTINUUM')]))\n")
        self.executable.chmod(0o755)

    def recipe(self, parameters, *, execute=False, job_id=None):
        return run("muse_create_sky", self.inputs, parameters, self.directory,
                   esorex=self.executable, execute=execute, job_id=job_id)

    def test_prepares_and_refuses_to_overwrite(self):
        result = self.recipe({"fraction": 0.75})
        self.assertEqual(result["status"], "prepared")
        self.assertEqual(Path(result["sof"]).read_text(), f"{self.frame} PIXTABLE_SKY\n")
        self.assertIn("--fraction=0.75", result["command"])
        self.assertFalse(Path(result["console_log"]).exists())
        with self.assertRaises(FileExistsError):
            self.recipe({}, execute=True)

    def test_records_products_and_logs(self):
        result = self.recipe({}, execute=True, job_id="predecessor")
        self.assertEqual((result["status"], result["exit_code"]), ("succeeded", 0))
        self.assertEqual(result["job_id"], "predecessor")
        self.assertEqual(result["products"], [{
            "path": str(self.directory / "products/SKY_CONTINUUM.fits"),
            "category": "SKY_CONTINUUM",
        }])
        self.assertIn("Fake EsoRex console", Path(result["console_log"]).read_text())
        self.assertEqual(result, json.loads((self.directory / "result.json").read_text()))

    def test_missing_input_stops_before_preparation(self):
        self.frame.unlink()
        with self.assertRaisesRegex(FileNotFoundError, "PIXTABLE_SKY"):
            self.recipe({}, execute=True)
        self.assertFalse(self.directory.exists())

    def test_records_native_failure_and_missing_product(self):
        for mode, code in (("fail", 9), ("missing", 0)):
            with self.subTest(mode=mode):
                self.directory = self.root / mode
                result = self.recipe({"mode": mode}, execute=True)
                self.assertEqual((result["status"], result["exit_code"]), ("failed", code))
                self.assertEqual(result["products"], [])
                self.assertIn("error", json.loads((self.directory / "result.json").read_text()))
