from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from review_comments import render_comments


class ReviewCommentsTest(unittest.TestCase):
    def setUp(self):
        self.notice = (
            "changed this line on [abcd1234](https://gitcode.com/a/b/commit/abcd1234)"
        )
        self.feedback = "请补齐配方验证。\n" + "NPU " * 60 + "最后一步的结果"
        self.root = {
            "id": 10, "discussion_id": "e981", "resolved": False,
            "user": {"login": "AtlasAccount"}, "body": "pipeline launched",
            "diff_position": {"start_new_line": 90, "end_new_line": 91},
            "reply": [{
                "id": 20, "body": "/lgtm", "user": {"login": "owner"},
                "reply": [{"id": 30, "body": self.feedback, "user": {"login": "reviewer"}}],
            }],
        }

    def test_human_reply_under_hidden_parents_is_indexed_and_retrievable(self):
        index = render_comments([self.root])
        for present in ("#10", "[30]", "reviewer", "90-91", "请补齐配方验证"):
            self.assertIn(present, index)
        for absent in ("/lgtm", "pipeline launched", "最后一步的结果"):
            self.assertNotIn(absent, index)
        for key in ("e981", "10", "20", "30"):
            full = render_comments([self.root], thread=key)
            for body in ("/lgtm", "pipeline launched", self.feedback):
                self.assertIn(body, full)
        with self.assertRaises(ValueError):
            render_comments([self.root], thread="nonexistent")

    def test_mixed_technical_text_stays_visible(self):
        comments = [
            {"id": 1, "body": self.notice},
            {"id": 2, "body": self.notice + "\nThe regression still reproduces."},
            {"id": 3, "body": "/lgtm\nPlease confirm the CI input size."},
            {"id": 4, "body": "/check-pr\n\n/lgtm\n/approve"},
        ]
        view = render_comments(comments)
        for key in ("#2", "#3", "The regression", "Please confirm"):
            self.assertIn(key, view)
        self.assertNotIn("#1", view)
        self.assertNotIn("#4", view)
        self.assertIn(self.notice, render_comments(comments, thread="1"))

    def test_comment_ranges_preserve_both_sides_and_incomplete_positions(self):
        comment = {
            "id": 11, "body": "核对调用方。",
            "diff_position": {
                "old_path": "src/old.py", "start_old_line": 38, "end_old_line": 40,
                "new_path": "src/new.py", "start_new_line": 42, "end_new_line": 42,
            },
        }
        for thread in (None, "11"):
            view = render_comments([comment], thread=thread)
            self.assertIn("旧侧 src/old.py:38-40 新侧 src/new.py:42-42", view)
        comment["diff_position"] = {"start_new_line": 113, "end_new_line": 113}
        self.assertIn("新侧 113-113", render_comments([comment]))
        comment["diff_position"] = {"new_line": 113}
        self.assertIn("新侧 113\n", render_comments([comment]))
