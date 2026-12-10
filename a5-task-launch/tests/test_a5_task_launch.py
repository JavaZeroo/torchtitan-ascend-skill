import hashlib
import importlib
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
launcher = importlib.import_module("a5_task_launch")
IMAGE = "sha256:" + "a" * 64


class TaskLaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.task = Path(temporary.name)
        self.run = self.task / "attempt-test"
        self.run.mkdir()
        self.spec = {"python": "/opt/venv/bin/python"}
        self.state = {
            "phase": "reserving",
            "attempt": {"name": self.run.name, "host": "node", "runtime": {"image_id": IMAGE},
                        "validation_deadline": float("inf")},
        }

    def test_compatibility_record_is_written_before_release_and_survives_resume(self):
        (self.run / "ready").touch()
        (self.run / "driver.sha").write_text("driver-checksum\n")

        def after_release(_):
            version = launcher.read(self.task / "runtime-lock.json")
            self.assertEqual(version["image_id"], IMAGE)
            self.assertEqual(version["driver_sha256"], "driver-checksum")
            self.assertTrue((self.run / "start").exists())
            raise InterruptedError("simulate controller restart")

        with patch.object(launcher, "remote", return_value=remote_result(f"running 0 {IMAGE}")), \
             patch.object(launcher.time, "sleep", side_effect=after_release):
            with self.assertRaises(InterruptedError):
                launcher.monitor(self.task, self.spec, self.state)

        (self.run / "workload.started").touch()
        restored = launcher.read(self.task / "status.json")
        with patch.object(launcher, "remote", return_value=remote_result(f"exited 0 {IMAGE}")):
            self.assertEqual(launcher.monitor(self.task, self.spec, restored), "terminal")
        self.assertEqual(launcher.read(self.task / "status.json")["phase"], "succeeded")

    def test_failed_compatibility_never_releases_workload(self):
        with patch.object(launcher, "remote", side_effect=[
            remote_result(f"exited 1 {IMAGE}"), remote_result(""),
        ]) as remote:
            result = launcher.monitor(self.task, self.spec, self.state)
        self.assertIn("compatibility check exited 1", result)
        self.assertEqual(remote.call_args.args[3], "remove")
        self.assertFalse((self.run / "start").exists())
        self.assertFalse((self.task / "runtime-lock.json").exists())

    def test_missing_after_release_cannot_be_requeued(self):
        (self.run / "start").touch()
        with patch.object(launcher, "remote", return_value=remote_result("missing")):
            with self.assertRaisesRegex(RuntimeError, "outcome unknown"):
                launcher.monitor(self.task, self.spec, self.state)
        self.assertFalse((self.run / "abandon").exists())

    def test_missing_before_release_is_fenced_before_retry(self):
        with patch.object(launcher, "remote", return_value=remote_result("missing")) as remote:
            self.assertEqual(launcher.monitor(self.task, self.spec, self.state), "missing")
        self.assertEqual(remote.call_count, 2)
        self.assertTrue((self.run / "abandon").exists())

    def test_cancel_stops_only_recorded_task(self):
        (self.task / "cancel").touch()
        with patch.object(launcher, "remote", side_effect=[
            remote_result(f"running 0 {IMAGE}"), remote_result(""), remote_result(f"exited 143 {IMAGE}"),
            remote_result(""),
        ]) as remote:
            self.assertEqual(launcher.monitor(self.task, self.spec, self.state), "terminal")
        stopped = remote.call_args_list[1]
        self.assertEqual(stopped.args[1:4], ("node", self.task.name, "stop"))
        self.assertEqual(launcher.read(self.task / "status.json")["phase"], "cancelled")

    def test_device_check_gets_its_own_deadline_and_cannot_extend_it_twice(self):
        attempt = self.state["attempt"]
        attempt.update(validation_stage="environment", validation_deadline=5.0)
        (self.run / "device-check.started").touch()
        with patch.object(launcher, "remote", return_value=remote_result(f"running 0 {IMAGE}")) as remote, \
             patch.object(launcher.time, "time", return_value=6.0), \
             patch.object(launcher.time, "sleep", side_effect=InterruptedError("restart")):
            with self.assertRaises(InterruptedError):
                launcher.monitor(self.task, self.spec, self.state)
            self.assertEqual(remote.call_count, 1)
        restored = launcher.read(self.task / "status.json")
        deadline = restored["attempt"]["validation_deadline"]
        self.assertEqual(deadline, 6.0 + launcher.DEVICE_CHECK_SECONDS)
        with patch.object(launcher, "remote", side_effect=[
            remote_result(f"running 0 {IMAGE}"), remote_result(""),
            remote_result(f"exited 143 {IMAGE}"), remote_result(""),
        ]), patch.object(launcher.time, "time", return_value=deadline + 1), patch.object(launcher.time, "sleep"):
            reason = launcher.monitor(self.task, self.spec, restored)
        self.assertIn("device validation timed out", reason)
        self.assertFalse((self.run / "start").exists())

    def test_pin_checks_updates_and_keeps_image(self):
        runtime = {"image_id": IMAGE, "weekly_sysroot": "b" * 64}
        with patch.object(launcher.cann, "image_candidates", return_value=[{"tag": "new"}]) as images, \
             patch.object(launcher.cann, "latest_weekly", return_value={"version": "new"}) as weekly:
            self.assertEqual(launcher.discover(self.task, {"runtime": runtime}), [runtime])
        images.assert_called_once()
        weekly.assert_called_once()

    def test_weekly_packages_are_excluded_from_docker_build_context(self):
        (self.task / "requirements.txt").touch()
        (self.task / "wheels").mkdir()
        (self.task / "wheels" / "SHA256SUMS").touch()
        package = self.task / "installer.run"
        package.write_bytes(b"weekly fixture")
        # Keep the fixture's shared cache inside the temporary directory.
        task = self.task / "job"
        task.mkdir()
        for name in ("requirements.txt", "wheels"):
            (self.task / name).rename(task / name)
        candidate = {"weekly": {"build": "fixture", "packages": {"toolkit": "toolkit", "950-ops": "ops"}}}
        with patch.object(launcher.cann, "download_package", return_value=(package, "a" * 64)):
            context, checksums = launcher.cann.prepare_context(task, candidate, False, lambda: None)
        self.assertEqual(checksums, {"installer.run": "a" * 64})
        self.assertTrue((task / "weekly-packages" / "installer.run").samefile(package))
        self.assertFalse((context / "packages").exists())
        self.assertTrue((context / "wheels" / "SHA256SUMS").is_file())

    def test_weekly_cache_accepts_only_verified_package(self):
        payload = b"test package"
        checksum = hashlib.sha256(payload).hexdigest()
        response = BytesIO(payload)
        response.headers = {"X-Checksum-Sha256": checksum}
        url = "https://example.invalid/weekly.run"
        with patch.object(launcher.cann, "request", return_value=response) as request:
            package, recorded = launcher.cann.download_package(url, self.task, lambda: None)
            cached = launcher.cann.download_package(url, self.task, lambda: None)
        request.assert_called_once()
        self.assertEqual(recorded, checksum)
        self.assertEqual(package.read_bytes(), payload)
        self.assertEqual(cached, (package, checksum))

    def test_wrong_weekly_checksum_leaves_no_cache_entry(self):
        response = BytesIO(b"corrupt package")
        response.headers = {"X-Checksum-Sha256": "a" * 64}
        with patch.object(launcher.cann, "request", return_value=response):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                launcher.cann.download_package("https://example.invalid/weekly.run", self.task, lambda: None)
        self.assertFalse((self.task / "weekly.run").exists())
        self.assertFalse((self.task / "weekly.run.partial").exists())

    def test_auto_tries_weekly_then_image_and_locks_only_passed_candidate(self):
        weekly = {"version": "9.3.0~weekly.20261125.01"}
        image = {"tag": "9.3.0-beta.1-950-ubuntu22.04-py3.12-devel", "reference": "official"}
        spec = {**self.spec, "hosts": {"node": "node"}, "cards": 1, "port": 0,
                "deadline": time.time() + 60}
        state = {"phase": "submitted"}

        def fake_remote(_spec, _host, _job, action, *args):
            attempt = state["attempt"]
            run = self.task / attempt["name"]
            if action == "launch":
                return remote_result("container")
            if action == "remove":
                return remote_result("")
            if attempt["runtime"].get("weekly"):
                return remote_result(f"exited 1 {IMAGE}")
            if not (run / "start").exists():
                (run / "ready").touch()
                (run / "driver.sha").write_text("driver-checksum\n")
                return remote_result(f"running 0 {IMAGE}")
            (run / "workload.started").touch()
            return remote_result(f"exited 0 {IMAGE}")

        with patch.object(launcher.cann, "image_candidates", return_value=[image]), \
             patch.object(launcher.cann, "latest_weekly", return_value=weekly), \
             patch.object(launcher, "probe", return_value=("node", {"Ascend950DT": [0]}, None)), \
             patch.object(launcher, "prepare", side_effect=lambda task, spec, host, candidate, index:
                          {**candidate, "image_id": IMAGE}), \
             patch.object(launcher, "remote", side_effect=fake_remote), \
             patch.object(launcher.time, "sleep"):
            launcher.dispatch(self.task, spec, state)
        self.assertEqual(state["phase"], "succeeded")
        self.assertIn("compatibility check exited 1", state["rejected"]["node/0"])
        locked = launcher.read(self.task / "runtime-lock.json")
        self.assertNotIn("weekly", locked)
        self.assertEqual(locked["model"], "Ascend950DT")


def remote_result(stdout):
    return subprocess.CompletedProcess([], 0, stdout, "")


if __name__ == "__main__":
    unittest.main()
