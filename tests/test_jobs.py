"""Exercise job status using simulated HTCondor command responses."""

import json
import subprocess
import unittest
from unittest.mock import patch

from musetto.jobs import status


def reply(*records):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(records), stderr="")


class JobTests(unittest.TestCase):
    @patch("musetto.jobs.subprocess.run")
    def test_queue_reports_state_and_paths_over_ssh(self, run):
        for code, expected in [(1, "queued"), (2, "running"), (5, "held")]:
            with self.subTest(state=expected):
                run.reset_mock()
                run.return_value = reply({
                    "ClusterId": 42, "ProcId": 0, "JobStatus": code,
                    "HoldReason": "Worker offline", "Iwd": "/server/jobs",
                    "UserLog": "download.42.log", "Out": "download.42.0.out",
                    "Err": "/server/logs/42.err",
                    "MusettoInventory": "/server/job plans/run 1.json",
                    "MusettoDataset": "/server/data",
                })
                result = status(42)
                self.assertEqual(result["state"], expected)
                self.assertEqual(result["source"], "queue")
                self.assertEqual(result["log"], "/server/jobs/download.42.log")
                self.assertEqual(result["stderr"], "/server/logs/42.err")
                self.assertEqual(result["receipt"], "/server/data/metadata/run 1.downloads.json")
                self.assertEqual(result["reason"], "Worker offline" if code == 5 else None)
                run.assert_called_once()
                command = run.call_args.args[0]
                self.assertEqual(command[:5], ["ssh", "-o", "BatchMode=yes", "--", "htc-fe"])
                self.assertTrue(command[-1].startswith("condor_q 42.0 -json"))

    @patch("musetto.jobs.subprocess.run")
    def test_history_distinguishes_exit_code_signal_and_removal(self, run):
        cases = [
            ({"JobStatus": 4, "ExitCode": 0}, "succeeded", 0, None),
            ({"JobStatus": 4, "ExitCode": 7}, "failed", 7, None),
            ({"JobStatus": 4, "ExitBySignal": True, "ExitSignal": 9}, "failed", None, 9),
            ({"JobStatus": 4}, "completed", None, None),
            ({"JobStatus": 3, "RemoveReason": "Time limit"}, "removed", None, None),
        ]
        for record, expected, code, signal in cases:
            with self.subTest(record=record):
                run.reset_mock()
                run.side_effect = [reply(), reply(dict(record, ClusterId=42, ProcId=1))]
                result = status("42.1", host=None)
                self.assertEqual(result["state"], expected)
                self.assertEqual(result["source"], "history")
                self.assertEqual(result["exit_code"], code)
                self.assertEqual(result["exit_signal"], signal)
                self.assertEqual(result["reason"], record.get("RemoveReason"))
                self.assertIsNone(result["receipt"])
                self.assertEqual([call.args[0][:2] for call in run.call_args_list],
                                 [["condor_q", "42.1"], ["condor_history", "42.1"]])

    @patch("musetto.jobs.subprocess.run")
    def test_not_found_is_distinct_from_scheduler_error(self, run):
        run.return_value = reply()
        self.assertEqual(status(42)["state"], "not_found")

        run.reset_mock()
        run.side_effect = subprocess.CalledProcessError(255, ["ssh"], stderr="Connection refused")
        with self.assertRaisesRegex(RuntimeError, "Connection refused"):
            status(42)
        run.assert_called_once()

        run.reset_mock()
        with self.assertRaises(ValueError):
            status("42; echo unexpected")
        run.assert_not_called()
