import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from actions_log import summarize_log


REPO = "Ascend/project"
REF = "refs/remotes/merge-requests/22/merge"
STAMP = "[2026-11-30 22:02:48.579+08:00] [2026/11/30 14:02:47.654 GMT+00:00] [INFO] "
SHA = "d" * 40


class LogEvidenceTest(unittest.TestCase):
    def test_attributes_only_scoped_checkout_output_to_target_repo(self):
        source = [
            "run git command --> git remote add origin https://gitcode.com/Ascend/project.git",
            f"run git command --> git checkout --progress --force {REF}",
            "run git command --> git rev-parse HEAD",
            "run git command stdout --> " + SHA,
        ]
        logs = {"1_checkout.log": "\n".join(STAMP + s for s in source),
                "2_install.log": "HEAD is now at " + "a" * 40 + "\nUpdated dependency (" + "c" * 40 + ")"}
        result = summarize_log(logs, repo=REPO)
        self.assertIn("1_checkout.log:2 checkout 目标 " + REF, result)
        self.assertIn("1_checkout.log:4 实际 checkout SHA " + SHA, result)
        self.assertNotIn("a" * 40, result)
        self.assertNotIn("c" * 40, result)
        logs["1_checkout.log"] = "\n".join(source[:2] + ["git log -1 --format=%H", SHA,
                                 source[0].replace("Ascend/project", "deps/project"), *source[1:]])
        self.assertIn("未确认", summarize_log(logs, repo=REPO))
        self.assertNotIn(SHA, summarize_log(logs, repo=REPO))

    def test_named_results_and_skips_use_observed_outcome(self):
        logs = {"2_Run unit tests.log": "\n".join((
            "tests/test_a.py::test_a[one two]",
            "PASSED [  1%]",
            "pytest tests/test_a.py::test_unrun",
            "echo tests/test_a.py::test_not_run PASSED",
            "tests/test_a.py::test_cancelled",
            "some unrelated output",
            "PASSED [ 10%]",
            "tests/test_a.py::test_skip SKIPPEDWe couldn't",
            "tests/test_a.py::test_bad FAILED [ 86%]",
            "FAILED tests/test_a.py::test_bad - RuntimeError: TOKEN=verysecret",
        ))}
        full = summarize_log(logs, repo=REPO)
        self.assertIn("PASSED 1", full)
        self.assertIn("SKIPPED 1", full)
        self.assertIn("FAILED 1", full)
        for bad in ("verysecret", "test_unrun", "test_not_run", "test_cancelled"):
            self.assertNotIn(bad, full)
        self.assertIn("未检出匹配", summarize_log(logs, repo=REPO, case="test_unrun"))
        found = summarize_log(logs, repo=REPO, case="[one two]")
        self.assertIn("2_Run unit tests.log:2 PASSED tests/test_a.py::test_a[one two]", found)

    def test_failure_signal_and_integration_results_are_distinct(self):
        logs = {"4_Run pre-commit.log": "[OK] flake8\nflake8........\nFailed\n- hook id: flake8",
                "5_Integration.log": "===== [muse_glimmer_debug] end of output (rc=0) =====\n"
                                     "[OK] muse_glimmer_debug\n===== [train_other] end of output (rc=1) =====\n"}
        result = summarize_log(logs, repo=REPO)
        self.assertIn("4_Run pre-commit.log:4 pre-commit hook flake8", result)
        self.assertIn("配方子命令 rc=0 1", result)
        self.assertIn("5_Integration.log:1 配方子命令 rc=0 muse_glimmer_debug", result)
        self.assertIn("FAILED train_other", result)
        self.assertNotIn("PASSED flake8", result)
        main = {"1_Checkout.log": "run git command --> git remote add origin https://gitcode.com/Ascend/project.git\n"
                "run git command --> git checkout --progress --force -B main refs/remotes/origin/main",
                "2_SCA.log": "::error::SCA scanner failed https://example.com/?token=private"}
        out = summarize_log(main, repo=REPO)
        self.assertIn("refs/remotes/origin/main", out)
        self.assertIn("2_SCA.log:1 Actions ::error::", out)
        self.assertNotIn("private", out)

    def test_wrapper_success_does_not_count_unselected_or_skipped_flavor(self):
        prefix = "[titan] 2026-12-01 12:45:20,002 - root - INFO - "
        logs = {"5_Integration.log": "\n".join((
            prefix + "Skipping test four_npu that requires 4 gpus, because --ngpu arg is 1",
            prefix + "No tests were run for --test_name 'four_npu' in test suite 'models'.",
            "[OK] four_npu",
            "[OK] unknown",
            "===== [two_configs] end of output (rc=0) =====",
            "===== [two_configs] end of output (rc=1) =====",
            "[FAIL] two_configs",
            "[empty_child] " + prefix + "No tests were run for --test_name 'child'.",
            "===== [empty_child] end of output (rc=0) =====",
            "[OK] empty_child",
        ))}
        result = summarize_log(logs, repo=REPO)
        self.assertIn("SKIPPED 2", result)
        self.assertIn(":1 SKIPPED four_npu", result)
        self.assertIn("FAILED 1", result)
        self.assertIn("配方子命令 rc=0 1", result)
        self.assertNotIn("PASSED", result)
        self.assertNotIn("unknown", result)
        self.assertIn("SKIPPED empty_child", result)
        self.assertNotIn("rc=0 empty_child", result)

    def test_flat_log_links_checkout_and_keeps_test_lines(self):
        logs = {"job.log": "\n".join((
            "run git command --> git remote add origin https://gitcode.com/Ascend/project.git",
            f"run git command --> git checkout --progress --force {REF}",
            "No shell specified, using platform default: default-bash",
            "run git command --> git rev-parse HEAD",
            SHA,
            "run git command --> git checkout --force refs/heads/dependency",
            "tests/test_a.py::test_example PASSED [100%]",
        ))}
        result = summarize_log(logs, repo=REPO)
        self.assertIn("job.log:2 checkout 目标 " + REF, result)
        self.assertIn("job.log:7 PASSED tests/test_a.py::test_example", result)
        self.assertIn("未确认", result)
        self.assertNotIn(SHA, result)
        self.assertNotIn("refs/heads/dependency", result)

    def test_quiet_pytest_totals_do_not_prove_named_cases(self):
        data = {"2_UT.log": "pytest tests/test_a.py::test_foo\n==== 20 passed, 1 skipped in 2.0s ===="}
        self.assertIn("20 passed", summarize_log(data, repo=REPO))
        self.assertIn("未检出匹配", summarize_log(data, repo=REPO, case="test_foo"))
        self.assertNotIn("20 passed", summarize_log(data, repo=REPO, case="test_foo"))
