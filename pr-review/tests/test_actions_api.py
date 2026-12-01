import io
import sys
import unittest
import zipfile
from email.message import Message
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import actions_api as api


class ActionsApiTests(unittest.TestCase):
    def test_runs_page_validates_pr_and_jobs_require_all_records(self):
        runs = [{"workflow_run_id": "abc", "pull_request_id": "42"}]
        with patch.object(api, "_json", return_value={"total_count": 20, "workflow_runs": runs}) as get:
            self.assertEqual(api.recent_runs("a/b", 42, limit=1), (20, runs))
            self.assertIn("pull_request_id=42", get.call_args.args[0])
            with self.assertRaisesRegex(RuntimeError, "归属"):
                api.recent_runs("a/b", 43, limit=1)
        with patch.object(api, "_json", return_value={"total_count": 3, "jobs": [{"id": "a"}]}):
            with self.assertRaisesRegex(RuntimeError, "1/3"):
                api.jobs("a/b", "abc")

    def test_download_redirect_does_not_carry_private_token(self):
        # Apply urllib's redirect policy to the request built by the real downloader.
        with patch.dict("os.environ", {"GITCODE_API": "private-value"}), \
                patch("urllib.request.OpenerDirector.open") as op:
            response = op.return_value.__enter__.return_value
            response.headers = Message()
            response.headers["Content-Type"] = "text/plain"
            response.read.return_value = b"log"
            api._get("https://api.gitcode.com/path")
            origin = op.call_args.args[0]
        self.assertEqual(dict(origin.header_items()).get("Private-token"), "private-value")
        redirect = api._HttpsRedirect()
        destination = "https://raw.gitcode.com/job.zip?sig=one-time"
        redirected = redirect.redirect_request(origin, None, 302, "Found", {}, destination)
        self.assertNotIn("Private-token", dict(redirected.header_items()))
        with self.assertRaisesRegex(RuntimeError, "HTTPS"):
            redirect.redirect_request(origin, None, 302, "Found", {}, "http://raw.gitcode.com/job.zip")

    def test_zip_members_remain_separated_and_invalid_logs_are_reported(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("1_checkout.log", "checkout\n")
            archive.writestr("2_test.log", "passed\n")
        with patch.object(api, "_get", return_value=("application/zip", buf.getvalue())):
            self.assertEqual(api.job_log("o/r", "run", "job"),
                             {"1_checkout.log": "checkout\n", "2_test.log": "passed\n"})
        for raw in (b"", b"<html>Access denied</html>"):
            with patch.object(api, "_get", return_value=("text/html", raw)):
                with self.assertRaises(RuntimeError):
                    api.job_log("o/r", "run", "job")


if __name__ == "__main__":
    unittest.main()
