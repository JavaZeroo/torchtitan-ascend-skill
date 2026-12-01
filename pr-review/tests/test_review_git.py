import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from review_git import report


class GitReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "JavaZeroo")
        self.git("config", "user.email", "2487163254@qq.com")
        self.base = self.commit("base")
        self.head = self.commit("feature")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args], text=True).strip()

    def commit(self, filename):
        (self.repo / filename).write_text(filename)
        self.git("add", "--", filename)
        self.git("commit", "-qm", filename)
        return self.git("rev-parse", "HEAD")

    def test_dirty_checkout_reads_commits_and_preserves_index(self):
        self.git("mv", "feature", "pending")
        index = self.repo / ".git/index"
        before = index.read_bytes()
        result = report(self.repo, self.base, self.head)
        self.assertIn("工作树有本地改动", result)
        self.assertIn("A\tfeature\n", result)
        self.assertNotIn("pending", result)
        self.assertEqual(index.read_bytes(), before)

    def test_rewritten_head_and_changed_base_keep_both_ranges(self):
        old_head = self.commit("old")
        self.git("checkout", "-qb", "rewrite", self.base)
        new_head = self.commit("new")
        result = report(self.repo, self.base, new_head, old_head, self.head)
        self.assertIn(f"merge_base={self.base}\n", result)
        self.assertIn(f"previous_merge_base={self.head}\n", result)
        self.assertIn("非快进", result)
        self.assertIn("A\tnew\n", result)
        self.assertIn("D\told\n", result)
        self.assertIn("两轮共同基线不同", result)

    def test_old_object_can_be_missing_but_current_range_must_exist(self):
        missing = "0" * 40
        self.assertIn("本地缺少上轮 head", report(self.repo, self.base, self.head, missing))
        with self.assertRaisesRegex(RuntimeError, "缺少提交"):
            report(self.repo, self.base, missing)


if __name__ == "__main__":
    unittest.main()
