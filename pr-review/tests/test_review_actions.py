import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_actions as actions
import review_pr as cli


class ActionsViewTest(unittest.TestCase):
    def setUp(self):
        self.run = {"workflow_run_id": "a123", "workflow_name": "CI", "pull_request_id": "309",
                    "run_number": 8, "status": "FAILED", "head_sha": "e" * 40}
        self.jobs = [
            {"name": "lint", "id": "j1", "status": "FAILED", "end_time": 3000},
            {"name": "scan", "id": "j2", "status": "FAILED", "end_time": 2000,
             "steps": [{"name": "SCA", "status": "FAILED"}]},
            {"name": "CPU", "id": "j3", "status": "INIT"},
        ]

    def test_pr_summary_sorts_failures_by_completion_without_fetching_logs(self):
        with patch.object(actions.actions_api, "recent_runs", return_value=(1, [self.run])) as runs, \
                patch.object(actions.actions_api, "jobs", return_value=self.jobs), \
                patch.object(actions.actions_api, "job_log", side_effect=AssertionError), \
                patch.object(cli, "metadata", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(["309", "--actions"])
        runs.assert_called_once_with("Ascend/torchtitan-ascend", 309)
        self.assertIn("最早结束的失败 job：scan", output.getvalue())
        self.assertIn("失败步骤 SCA", output.getvalue())
        self.assertIn("INIT  CPU", output.getvalue())

    def test_wrong_pr_and_ambiguous_job_stop_before_log_download(self):
        with patch.object(actions.actions_api, "run", return_value=self.run), \
                patch.object(actions.actions_api, "jobs", return_value=self.jobs + [dict(self.jobs[0], id="j4")]) as jobs, \
                patch.object(actions.actions_api, "job_log", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "关联 PR"):
                list(actions.action_report("a/b", 226, "a123"))
            jobs.assert_not_called()
            with self.assertRaisesRegex(ValueError, "j1, j4"):
                list(actions.action_report("a/b", 309, "a123", "lint"))

    def test_direct_run_url_only_reads_selected_job_and_passes_case_filter(self):
        logs = {"1_Checkout.log": "evidence"}
        with patch.object(actions.actions_api, "run", return_value=self.run), \
                patch.object(actions.actions_api, "recent_runs", side_effect=AssertionError), \
                patch.object(actions.actions_api, "jobs", return_value=self.jobs), \
                patch.object(actions.actions_api, "job_log", return_value=logs) as job_log, \
                patch.object(actions, "summarize_log", return_value="summary") as summarize, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cli.main(["https://gitcode.com/a/b/actions/runs/a123", "--job", "j2", "--case", "test_grad"])
        job_log.assert_called_once_with("a/b", "a123", "j2")
        summarize.assert_called_once_with(logs, repo="a/b", case="test_grad")
        self.assertIn("job scan", output.getvalue())

    def test_offline_read_never_requests_actions(self):
        with patch.object(actions.actions_api, "recent_runs", side_effect=AssertionError), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["--read", "old.json", "--actions"])

    def test_incomplete_or_tied_timestamps(self):
        self.jobs[1]["end_time"] = None
        self.assertIn("无法确认", actions.failure_summary(self.jobs))
        self.jobs[1]["end_time"] = 3000
        self.assertIn("lint, scan", actions.failure_summary(self.jobs))

    def test_job_without_start_and_pr_without_runs(self):
        with patch.object(actions.actions_api, "run", return_value=self.run), \
                patch.object(actions.actions_api, "jobs", return_value=self.jobs), \
                patch.object(actions.actions_api, "job_log", side_effect=AssertionError):
            result = "\n".join(actions.action_report("a/b", 309, "a123", "CPU"))
            self.assertIn("尚无开始记录", result)
        with patch.object(actions.actions_api, "recent_runs", return_value=(0, [])), \
                patch.object(actions.actions_api, "jobs", side_effect=AssertionError):
            self.assertIn("0 / 0", next(actions.action_report("a/b", 309)))
