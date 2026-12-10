import contextlib
import io
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_pr as cli


class ReviewPrTest(unittest.TestCase):
    def test_reference_accepts_pr_links_and_default_repo(self):
        self.assertEqual(cli.target("#309"), ("Ascend/torchtitan-ascend", 309))
        url = "https://gitcode.com/another/project/merge_requests/7/diffs?diffId=42#tid-100"
        self.assertEqual(cli.target(url), ("another/project", 7))
        with self.assertRaises(ValueError):
            cli.target("https://github.com/another/project/pull/7")

    def test_metadata_only_and_discussion_only_are_independent(self):
        pr = {"number": 3, "base": {"sha": "b" * 40, "repo": {"full_name": "Ascend/torchtitan-ascend"}},
              "head": {"sha": "a" * 40}, "state": "open", "title": "test", "html_url": "url"}
        with patch.object(cli.gitcode_pr, "get_pr", return_value=pr) as get_pr, \
                patch.object(cli.gitcode_pr, "request", return_value=(200, [])) as request, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main(["3", "--refs"])
            get_pr.assert_called_once()
            request.assert_not_called()
            cli.main(["3", "--comments"])
            get_pr.assert_called_once()
            self.assertEqual(request.call_args.args, ("GET", "/repos/Ascend/torchtitan-ascend/pulls/3/comments"))

    def test_pagination_reads_final_partial_page_and_rejects_overlap(self):
        first = [{"id": i} for i in range(100)]
        for last, overlap in [([{"id": 100}], False), ([{"id": 99}], True)]:
            with patch.object(cli.gitcode_pr, "request", side_effect=[(200, first), (200, last)]) as request:
                if overlap:
                    with self.assertRaises(ValueError):
                        cli.read_comments("a/b", 1)
                else:
                    self.assertEqual(cli.read_comments("a/b", 1), first + last)
                self.assertEqual([call.kwargs["params"]["page"] for call in request.call_args_list], [1, 2])

    def test_default_overview_and_refresh_ignore_body_while_tracking_threads_and_refs(self):
        pr = {"head": {"sha": "a" * 40}, "base": {"sha": "b" * 40},
              "body": "old body", "title": "demo", "html_url": "url", "state": "open"}
        root = {"id": 1, "body": "review item", "user": {"login": "reviewer"}}
        old = {"repo": "a/b", "number": 7, "pr": pr, "comments": [root, {"id": 5, "body": "earlier"}]}
        self.assertNotIn("old body", cli.overview(old))
        new = deepcopy(old)
        new["pr"]["body"] = "revised proof"
        new["pr"]["title"] = "updated demo"
        new["comments"].pop()
        new["comments"][0]["reply"] = [{"id": 2, "user": {"login": "author"}, "body": "evidence"}]
        with tempfile.TemporaryDirectory() as directory, patch.object(tempfile, "tempdir", directory):
            source = cli.save(old)
            with patch.object(cli, "metadata", return_value=new["pr"]), \
                    patch.object(cli, "read_comments", return_value=new["comments"]), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                cli.main(["--refresh", source])
            latest, report = output.getvalue().split("\n", 1)
            destination = latest.split(" ", 1)[1]
            self.assertNotEqual(destination, source)
            self.assertNotIn("body", report)
            self.assertNotIn("revised proof", report)
            self.assertIn("title", report)
            self.assertIn("evidence", report)
            self.assertIn("5", report)
            self.assertEqual(json.loads(Path(source).read_text()), old)
            self.assertEqual(json.loads(Path(destination).read_text()), new)
            self.assertEqual(Path(destination).stat().st_mode & 0o077, 0)
            with patch.object(cli, "read_comments", side_effect=AssertionError("unexpected network")), \
                    patch.object(cli, "metadata", side_effect=AssertionError("unexpected network")), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                cli.main(["--read", destination, "--thread", "2"])
            self.assertIn("review item", output.getvalue())
            self.assertIn("evidence", output.getvalue())
            with patch.object(cli, "read_comments", side_effect=AssertionError("unexpected network")), \
                    patch.object(cli, "metadata", side_effect=AssertionError("unexpected network")), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                cli.main(["--read", destination, "--body"])
            self.assertIn("revised proof", output.getvalue())

    def test_folded_ci_receipt_is_reachable_from_refresh(self):
        notice = {"id": 19, "user": {"login": "ascend-robot"}, "body": "CI run /actions/runs/1234"}
        old = {"pr": {}, "comments": []}
        new = {"pr": {}, "comments": [notice]}
        self.assertIn("19", cli.changes(old, new))
        self.assertIn("[19]", cli.render_activity([notice]))
        self.assertIn("/actions/runs/1234", cli.render_comments([notice], thread="19"))


if __name__ == "__main__":
    unittest.main()
