"""Provider disappearance and final-write race regression checks."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import control


class EndTick(BaseException):
    pass


class MonitorTests(unittest.TestCase):
    def tick(self, worker, second=None, stop=None, allocated=False):
        with (
            TemporaryDirectory() as folder,
            patch.object(control, "OUTPUT", Path(folder)),
            patch.object(control, "RunPod") as provider,
            patch.object(control, "client"),
            patch.object(control.time, "sleep", side_effect=EndTick),
        ):
            root = Path(folder)
            plan = {
                "name": "owned-job",
                "prefix": "private/job",
                "pod_id": "owned-pod",
                "status": "running",
                "attempted_at": "2026-01-01T00:00:00+00:00",
                "training": {"mode": "finite_training"},
            }
            (root / "launch.json").write_text(json.dumps(plan))
            provider.return_value.get.side_effect = (
                [{"id": "owned-pod", "status": "RUNNING"}, None]
                if allocated
                else [None]
            )
            count = 0

            def read(bucket, name):
                nonlocal count
                if name.endswith("progress.json"):
                    count += 1
                    return second if count > 1 and second is not None else worker
                if name.endswith("stop.json"):
                    return stop
                return None

            with (
                patch.object(control, "read_cloud", side_effect=read),
                self.assertRaises(EndTick),
            ):
                control.monitor()
            state = json.loads((root / "status.json").read_text())
            return state, provider.return_value.terminate.call_args

    def test_lost_create_response_reconciles_without_a_second_launch(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(control, "OUTPUT", Path(folder)),
            patch.object(control, "RunPod") as provider,
            patch.object(control, "client"),
            patch.object(control, "read_cloud", return_value=None),
            patch.object(control.time, "sleep", side_effect=EndTick),
        ):
            root = Path(folder)
            (root / "launch.json").write_text(
                json.dumps(
                    {
                        "name": "owned-job",
                        "prefix": "private/job",
                        "status": "launching",
                        "attempted_at": "2026-01-01T00:00:00+00:00",
                        "training": {"mode": "finite_training"},
                    }
                )
            )
            provider.return_value.find.return_value = {
                "id": "recovered",
                "cost": 0.57,
                "status": "RUNNING",
            }
            with self.assertRaises(EndTick):
                control.monitor()
            state = json.loads((root / "status.json").read_text())
            self.assertEqual(state["provider"]["id"], "recovered")
            self.assertEqual(state["status"], "running")
            provider.return_value.create.assert_not_called()

    def test_missing_pod_is_failed_and_elapsed_time_stops(self):
        state, termination = self.tick({"status": "running"})
        self.assertEqual(state["status"], "failed")
        self.assertTrue(state["provider"]["ended_at"])
        self.assertIn("resume", state["error"])
        self.assertIsNone(termination)

    def test_final_completion_race_is_preserved(self):
        state, _ = self.tick({"status": "running"}, {"status": "completed"})
        self.assertEqual(state["status"], "completed")
        self.assertIsNone(state["error"])

    def test_stop_releases_only_owned_pod(self):
        state, termination = self.tick(
            {"status": "running"}, stop={"action": "stop"}, allocated=True
        )
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(termination.args, ("owned-pod", "owned-job"))


if __name__ == "__main__":
    unittest.main()
