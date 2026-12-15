import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from review_coverage import coverage, sources


class CoverageTests(unittest.TestCase):
    def scan(self, before, after):
        return "\n".join(coverage(before, after))

    def test_cann_loading_sites_are_candidates_not_verdicts(self):
        head = {
            "mhc_pre.py": "try:\n    from cann_ops_transformer import ops\nexcept ImportError: pass",
            "swa.py": "def _get_ops():\n    import cann_ops_transformer.ops as ops",
            "test_mhc.py": "pytest.importorskip('cann_ops_transformer')",
            "other.py": "import cann_ops_transformer_stub",
        }
        report = self.scan({}, head)
        self.assertIn("mhc_pre.py:2  模块作用域", report)
        self.assertIn("swa.py:2  函数 _get_ops", report)
        self.assertIn("test_mhc.py:1  模块作用域", report)
        self.assertIn("收集测试或生成配方时是否提前加载可选算子", report)
        self.assertNotIn("other.py", report)
        self.assertEqual(self.scan(head, head), "")

    def test_moving_existing_import_to_module_scope(self):
        line = "from cann_ops_transformer import ops"
        base = {"ops.py": "def build():\n    " + line}
        head = {"ops.py": line + "\ndef build(): pass"}
        self.assertIn("模块作用域", self.scan(base, head))

    def test_parent_method_in_unchanged_module(self):
        base = {"torchtitan_ascend/common.py": "class Shared:\n    def project(self): pass\n"}
        head = {**base, "child.py": "class Local(Shared):\n    def project(self): pass\n"}
        result = self.scan(base, head)
        self.assertIn("Local.project", result)
        self.assertIn("Shared.project @ torchtitan_ascend/common.py:2", result)
        self.assertEqual(result, self.scan(base, dict(reversed(list(head.items())))))

    def test_nested_configs_do_not_match_unrelated_owners(self):
        head = {
            "torchtitan_ascend/layers.py": (
                "class Unrelated:\n    class Config:\n        def build(self): pass\n"
                "class Child(Missing):\n    class Config(Missing.Config):\n"
                "        def build(self): pass\n"
            )
        }
        self.assertEqual(self.scan({}, head), "")

    def test_cross_file_parameter_reads_require_selector(self):
        base = {"torchtitan_ascend/models/other.py": (
            "def call(self):\n    self.copy.weight = x\n"
            "    return self.first.weight + self.second.bias + self.first.weight\n"
        )}
        self.assertEqual(self.scan({}, base), "")
        head = {**base, "feature.py": "class Pick(ModelConfigTransform): pass"}
        report = self.scan(base, head)
        self.assertIn("self.first.weight", report)
        self.assertIn("self.second.bias", report)
        self.assertNotIn("copy", report)
        self.assertEqual(report.count("self.first.weight"), 1)

    def test_new_probe_and_parametrization_only(self):
        base = {"test_x.py": "pytest.skip('existing')\n"}
        head = {"test_x.py": base["test_x.py"] + (
            "@pytest.mark.parametrize('mode', ['a','b'])\n"
            "def test_it(mode):\n    try: call()\n    except RuntimeError: pytest.skip('device')\n"
        )}
        report = self.scan(base, head)
        self.assertNotIn("test_x.py:1 ", report)
        self.assertIn("parametrize", report)
        self.assertIn("except RuntimeError", report)
        self.assertIn("test_x.py:5  skip", report)

    def test_transform_checks_caller_contracts_once_per_file(self):
        head = {
            "convert.py": "owner = cfg._owner\nother = cfg._owner\n",
            "config.py": (
                "class Policy:\n    def __post_init__(self):\n        assert self.limit > 0\n"
            ),
            "tests/test_model.py": "assert err < 0.1\ntorch.testing.assert_close(x, y)\n",
        }
        self.assertEqual(self.scan({}, head), "")
        head["trigger.py"] = "class Selection(ModelConfigTransform): pass"
        result = self.scan({}, head)
        self.assertIn("convert.py:1", result)
        self.assertIn("config.py:2", result)
        self.assertIn("tests/test_model.py:1", result)
        self.assertEqual(result.count("参数冻结"), 1)
        self.assertEqual(result.count("误差断言"), 1)
        self.assertNotIn("参数冻结", self.scan({"convert.py": head["convert.py"]}, head))

    def test_removed_and_unparseable_files(self):
        report = self.scan({"old.py": "pass"}, {"new.py": "if:"})
        self.assertIn("未解析 new.py:1", report)
        self.assertIn("删除或移动 old.py", report)

    def test_operators_and_registry_are_independent(self):
        head = {"ops.py": (
            "class Kernel(torch.autograd.Function): pass\n"
            "spmd.register_local_autograd_function(Kernel)\n"
        )}
        report = self.scan({}, head)
        self.assertIn("Kernel", report)
        self.assertIn("register_local_autograd_function", report)

    def test_selector_checks_consumer_in_unchanged_override(self):
        base = {"torchtitan_ascend/overrides/backend.py": (
            "def compute(self): return use_weight(self.expert.weight)"
        )}
        head = {**base, "model.py": "class Transform(ModelConfigTransform): pass"}
        output = self.scan(base, head)
        self.assertIn("backend.py:1  self.expert.weight", output)

    def test_follow_conversion_across_file_and_call_lines(self):
        src = {"torchtitan_ascend/overrides/block.py": (
            "def apply(self, x):\n    return self.op(\n        x\n    ).to(x.dtype)\n"
        )}
        self.assertNotIn(".to", self.scan({}, src))
        head = {**src, "registration.py": "spmd.register_decomposition(Operator, ref)"}
        report = self.scan({}, head)
        self.assertIn("block.py:4", report)
        self.assertIn(".to", report)

    def test_archive_skips_links_and_never_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("raise RuntimeError()")
            (root / "link.py").symlink_to("a.py")
            tree = dict(sources(root, None, {}))
            self.assertEqual(list(tree), ["a.py"])
            self.assertEqual(self.scan({}, tree), "")
            with self.assertRaises(ValueError):
                dict(sources(root / "missing", None, {}))

    def test_git_uses_objects_not_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            git("init", "-q")
            path = Path(tmp) / "a space.py"
            path.write_text("pytest.skip('hardware')")
            git("add", "--", path.name)
            git("-c", "user.name=JavaZeroo", "-c", "user.email=2487163254@qq.com",
                "commit", "-qm", "fixture")
            sha = git("rev-parse", "HEAD")
            expected = dict(sources(tmp, None, {}))
            path.write_text("local_change()")
            self.assertEqual(dict(sources(sha, tmp, {})), expected)
            self.assertEqual(path.read_text(), "local_change()")
            with self.assertRaises(RuntimeError):
                dict(sources("HEAD", tmp, {}))
