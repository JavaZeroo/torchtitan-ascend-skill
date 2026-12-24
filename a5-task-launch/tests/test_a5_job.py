import contextlib
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
client = importlib.import_module("a5_job")


class JobClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.inputs = self.base / "inputs"
        self.inputs.mkdir()
        self.code = self.base / "code"
        self.code.mkdir()
        (self.code / "run.sh").write_text("echo ok >/output/result\n")
        self.cfg = {
            "url": "https://starport.example:8443", "owner": "team",
            "token": "mock-test-token", "ca_file": str(self.base / "ca.pem"),
            "input_root": str(self.inputs), "output_root": str(self.base / "outputs"),
        }
        self.config = self.base / "scheduler.json"
        self.config.write_text(json.dumps(self.cfg))
        self.config.chmod(0o600)
        self.enterContext(patch.object(client, "CONFIG", self.config))
        self.tls = self.enterContext(patch.object(client.ssl, "create_default_context"))
        self.connection = self.enterContext(patch.object(client.http.client, "HTTPSConnection"))
        self.transport = self.connection.return_value
        self.args = [
            "submit", "--request-id", "test-1", "--owner", "alice", "--source", str(self.code),
            "--cards", "1", "--image", "registry.example/dev/titan:v1",
        ]

    def responses(self, *values):
        self.transport.getresponse.side_effect = [
            Mock(status=status, read=Mock(return_value=json.dumps(data).encode()))
            for status, data in values
        ]

    def invoke(self, args, *, failure=False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(client.main(args), int(failure))
        self.assertNotIn(self.cfg["token"], out.getvalue() + err.getvalue())
        self.assertFalse((out if failure else err).getvalue())
        return json.loads((err if failure else out).getvalue())

    def test_https_submission_and_replay_preserve_original_request(self):
        args = [*self.args, "--image-node", "node1", "--timeout-s", "120"]
        self.responses((200, {"status": "ok"}), (404, {"error": "job not found"}), (200, {"job_id": "abc"}))
        created = self.invoke(args)
        self.tls.assert_called_with(cafile=self.cfg["ca_file"])
        self.connection.assert_called_with("starport.example", 8443, context=self.tls.return_value, timeout=30)
        calls = self.transport.request.call_args_list
        self.assertEqual([x.args[:2] for x in calls], [
            ("GET", "/v1/health"), ("GET", "/v1/requests/test-1"), ("POST", "/v1/jobs"),
        ])
        self.assertEqual(calls[-1].args[3]["Authorization"], "Bearer mock-test-token")
        self.assertRegex(created["snapshot"], r"^agent/[0-9a-f]{64}$")
        spec = json.loads(calls[-1].args[2])
        self.assertEqual(spec, {
            "request_id": "test-1", "owner": "alice", "cards": 1, "image_node": "node1",
            "image": self.args[-1], "inputs": {"code": created["snapshot"]},
            "output": "agent/test-1", "timeout_s": 120, "command": ["/bin/bash", "/inputs/code/run.sh"],
        })
        canonical = json.dumps(spec, sort_keys=True, separators=(",", ":"))
        job = {"job_id": "abc", "spec_sha256": hashlib.sha256(canonical.encode()).hexdigest()}
        self.responses((200, {"status": "ok"}), (200, job))
        self.assertEqual(self.invoke(args)["job_id"], "abc")
        self.responses((200, {"status": "ok"}), (200, job))
        (self.code / "run.sh").write_text("echo modified")
        self.assertIn("different specification", self.invoke(args, failure=True)["error"])
        self.assertEqual(sum(c.args[0] == "POST" for c in calls), 1)
        self.assertEqual(len(list(self.inputs.iterdir())), 1)

    def test_registry_submission_does_not_add_node_or_timeout(self):
        self.responses((200, {"status": "ok"}), (404, {"error": "job not found"}), (200, {"job_id": "def"}))
        self.invoke(self.args)
        spec = json.loads(self.transport.request.call_args.args[2])
        self.assertNotIn("image_node", spec)
        self.assertNotIn("timeout_s", spec)

    def test_list_node_images_uses_authenticated_search_and_preserves_partial_results(self):
        nodes = [{"name": "n1", "images": [{"tags": ["test:v1"], "is_default": True}]},
                 {"name": "n2", "error": "image inventory unavailable", "images": []}]
        self.responses((200, {"nodes": nodes}), (200, {"nodes": nodes[:1]}))
        self.assertEqual(self.invoke(["images"]), {"nodes": nodes})
        self.assertEqual(self.transport.request.call_args.args[:2], ("GET", "/v1/images"))
        result = self.invoke(["images", "--node", "n1", "--search", "reg:12/test:v1&extra"])
        self.assertEqual(result["nodes"], nodes[:1])
        self.assertEqual(self.transport.request.call_args.args[:2],
                         ("GET", "/v1/images?node=n1&q=reg%3A12%2Ftest%3Av1%26extra"))
        self.assertEqual(self.transport.request.call_args.args[3]["Authorization"], "Bearer mock-test-token")

    def test_source_without_image_leaves_both_choices_to_starport(self):
        self.responses((200, {"status": "ok"}), (404, {"error": "job not found"}), (200, {"job_id": "job"}))
        args = self.args[:-2]
        self.invoke(args)
        spec = json.loads(self.transport.request.call_args.args[2])
        self.assertNotIn("image", spec)
        self.assertNotIn("image_node", spec)
        self.assertIn("requires --image", self.invoke([*args, "--image-node", "n1"], failure=True)["error"])
        self.assertIn("empty --image", self.invoke([*args, "--image", ""], failure=True)["error"])
        self.assertEqual(self.transport.request.call_count, 3)

    def test_client_rejects_node_defaults_and_invalid_entrypoint(self):
        for invalid in ({"default_image": {"image": "local:dev"}}, {"default_entrypoint": "bash"},
                        {"default_entrypoint": ["bash", ""]}):
            self.config.write_text(json.dumps(self.cfg | invalid))
            self.assertIn("default", self.invoke(["health"], failure=True)["error"])
        self.connection.assert_not_called()

    def test_resources_and_default_entrypoint_stay_separate_from_explicit_image(self):
        self.config.write_text(json.dumps(self.cfg | {"default_entrypoint": ["bash", "/opt/init.sh"]}))
        data = {"nodes": [{"name": "lab-01", "default_image": "sha256:" + "a" * 64}]}
        self.responses((200, data))
        self.assertEqual(self.invoke(["resources"]), data)
        self.assertEqual(self.transport.request.call_args.args[:2], ("GET", "/v1/resources"))
        for options, automatic in (([], True), (["--image", "registry.example/test:v1"], False)):
            self.responses((200, {"status": "ok"}), (404, {"error": "job not found"}), (200, {"job_id": "abc"}))
            data = self.invoke(["submit", "--request-id", "quick", "--cards", "1", *options,
                                "--", "python", "-c", "print('a $HOME; b')"])
            self.assertEqual(data["dashboard_url"], "https://starport.example:8443/#jobs?job=abc")
            spec = json.loads(self.transport.request.call_args.args[2])
            run = (self.inputs / data["snapshot"].split("/")[-1] / "run.sh").read_text()
            self.assertEqual(spec["owner"], "team")
            if automatic:
                self.assertNotIn("image", spec)
            else:
                self.assertEqual(spec["image"], options[-1])
            self.assertNotIn("image_node", spec)
            self.assertEqual("/opt/init.sh" in run, automatic)
            self.assertIn("/output/task.log", run)
            self.assertIn("cd /inputs/code", run)
            self.assertEqual(client.shlex.split(run.splitlines()[-1])[-3:],
                             ["python", "-c", "print('a $HOME; b')"])

    def test_command_snapshots_track_edits_and_omit_untracked_files(self):
        repo = self.base / "test-model"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)

        git("init", "-q")
        (repo / "test.py").write_text("print('initial')")
        (repo / "removed").touch()
        (repo / "link").symlink_to("test.py")
        git("add", ".")
        git("-c", "user.name=JavaZeroo", "-c", "user.email=2487163254@qq.com", "commit", "-qm", "initial")
        (repo / "test.py").write_text("print('updated')")
        (repo / "removed").unlink()
        (repo / ".env").write_text("not tracked")
        args = client.parse_args(["submit", "--request-id", "r", "--repo", str(repo), "--cards", "2",
                                  "--", "python", "test-model/test.py"])
        value = client.publish(args, self.inputs, [])
        tree = self.inputs / value.split("/")[-1]
        self.assertEqual(list(json.loads((tree / "repositories.json").read_text())), ["test-model"])
        self.assertIn("/inputs/code/test-model", (tree / "run.sh").read_text())
        self.assertEqual(sorted(f.name for f in (tree / "test-model").iterdir()), ["link", "test.py"])
        self.assertEqual((tree / "test-model/link").read_text(), "print('updated')")
        self.assertFalse((tree / "test-model/link").is_symlink())
        self.assertEqual(client.publish(args, None, []), value)
        (repo / "test.py").write_text("print('changed again')")
        self.assertNotEqual(client.publish(args, None, []), value)
        for dest in (self.config, ".env"):
            (repo / "link").unlink()
            (repo / "link").symlink_to(dest)
            with self.assertRaisesRegex(ValueError, "tracked file"):
                client.publish(args, self.inputs, [])

    def test_wait_checks_terminal_state_and_returns_outputs(self):
        for state, code, failure in (("completed", 0, False), ("failed", 1, True),
                                      ("blocked", None, True), ("cancelled", None, True)):
            final = {"state": state, "attempts": [] if code is None else
                     [{"exit_code": code, "output": "agent/r/j/attempt-1"}]}
            self.responses((200, {"job_id": "j", "state": "queued"}), (200, final))
            with patch.object(client.time, "sleep") as sleep:
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(client.main(["wait", "j"]), int(failure))
                sleep.assert_called_once()
                self.assertEqual(err.getvalue(), "j queued\n")
            self.assertEqual(json.loads(out.getvalue())["state"], state)

    def test_submit_wait_keeps_snapshot_and_prints_only_status_changes(self):
        start = {"state": "queued", "job_id": "x", "reason": "waiting for resources"}
        last = {"state": "completed", "reason": "", "attempts": [{"output": "agent/r/x/attempt-1", "exit_code": 0}]}
        self.responses((200, {"status": "ok"}), (404, {"error": "job not found"}),
                       (200, start), (200, start), (200, {"state": "running", "reason": ""}), (200, last))
        out, err = io.StringIO(), io.StringIO()
        with patch.object(client.time, "sleep"), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(client.main([*self.args, "--wait"]), 0)
        self.assertEqual(err.getvalue().splitlines(), ["x queued waiting for resources", "x running"])
        self.assertIn("snapshot", json.loads(out.getvalue()))

    def test_input_and_endpoint_errors_stop_before_publication(self):
        for url in ("http://starport.example", "https://user@starport.example", "https://host/jobs"):
            self.config.write_text(json.dumps(self.cfg | {"url": url}))
            self.assertIn("HTTPS origin", self.invoke(["health"], failure=True)["error"])
        self.connection.assert_not_called()
        for args in (["--cards", "0", "--", "true"], ["--cards", "1"], ["--cards", "1", "true"],
                     ["--cards", "1", "--source", "src", "--", "true"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                client.parse_args(["submit", "--request-id", "t", *args])

    def test_missing_lookup_route_does_not_trigger_submission(self):
        self.responses((200, {"status": "ok"}), (404, {"error": "not found"}))
        self.assertIn("404", self.invoke(self.args, failure=True)["error"])
        self.assertFalse(list(self.inputs.iterdir()))
        self.assertEqual(self.transport.request.call_count, 2)

    def test_snapshot_is_stable_and_frozen(self):
        (self.code / "src").mkdir()
        entry = self.code / "src/tool"
        entry.write_bytes(b"test")
        key = client.snapshot(self.code, self.inputs)
        self.assertEqual(key, client.snapshot(self.code, self.inputs))
        self.assertEqual(len(list(self.inputs.iterdir())), 1)
        snapshot = self.inputs / key.split("/")[1]
        entry.chmod(0o755)
        executable = client.snapshot(self.code, self.inputs)
        self.assertNotEqual(key, executable)
        entry.write_bytes(b"modified")
        self.assertEqual((snapshot / "src/tool").read_bytes(), b"test")
        self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o555)
        self.assertEqual(stat.S_IMODE((snapshot / "src/tool").stat().st_mode), 0o444)
        self.assertEqual(stat.S_IMODE((self.inputs / executable.split("/")[1] / "src/tool").stat().st_mode), 0o555)

    def test_rejects_symlinks_special_files_secrets_and_recursive_sources(self):
        link = self.code / "symlink"
        for target in [self.config, self.base]:
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                client.snapshot(self.code, self.inputs)
            link.unlink()
        os.mkfifo(self.code / "fifo")
        with self.assertRaises(ValueError):
            client.snapshot(self.code, self.inputs)
        (self.code / "fifo").unlink()
        (self.code / ".env").touch()
        with self.assertRaises(ValueError):
            client.snapshot(self.code, self.inputs)
        with self.assertRaises(ValueError):
            client.snapshot(self.code, self.code)
        self.assertFalse(list(self.inputs.iterdir()))

    def test_lookup_cancel_and_local_output_path(self):
        job = {"attempts": [{"output": "agent/test-1/abc/attempt-1"}]}
        for args, method, path in [
            (["jobs"], "GET", "jobs"), (["request", "test-1"], "GET", "requests/test-1"),
            (["status", "abc"], "GET", "jobs/abc"), (["cancel", "abc"], "POST", "jobs/abc/cancel"),
        ]:
            self.responses((200, {"jobs": [job]} if args == ["jobs"] else job))
            result = self.invoke(args)
            output = result.get("jobs", [result])[0]["attempts"][0]["output_path"]
            self.assertEqual(output, str(self.base / "outputs/test-1/abc/attempt-1"))
            self.assertEqual(self.transport.request.call_args.args[:2], (method, "/v1/" + path))

    def test_denied_and_redirect_responses_do_not_publish_or_retry(self):
        for status in [302, 401, 403]:
            self.responses((status, {"error": self.cfg["token"]}))
            self.assertIn(str(status), self.invoke(self.args, failure=True)["error"])
        self.assertEqual(self.transport.request.call_count, 3)
        self.assertFalse(list(self.inputs.iterdir()))

    def test_config_must_be_private_and_identifiers_must_be_path_safe(self):
        self.config.chmod(0o644)
        self.assertIn("0600", self.invoke(["health"], failure=True)["error"])
        self.connection.assert_not_called()
        for name in [".", "..", "job/cancel", "x?y"]:
            with self.assertRaises(client.argparse.ArgumentTypeError):
                client.identifier(name)


if __name__ == "__main__":
    unittest.main()
