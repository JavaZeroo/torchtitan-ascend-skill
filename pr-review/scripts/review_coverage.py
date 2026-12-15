#!/usr/bin/env python3
"""列出两版 Python 源码间需要交叉核对的位置。不导入受审代码。"""

import argparse
import ast
import difflib
from collections import defaultdict
from pathlib import Path

from review_git import _commit_exists, _git


def sources(root, repo, blobs):
    """读取归档目录或固定的 Git 提交。只取普通文件，跳过符号链接。"""
    if repo:
        if not _commit_exists(repo, root):
            raise ValueError(f"本地缺少提交 {root}")
        entries = _git(repo, "ls-tree", "-rz", "--full-tree", root).split("\0")
        for entry in entries:
            if entry.startswith("100") and entry.endswith(".py"):
                info, name = entry.split("\t", 1)
                oid = info.split()[-1]
                if oid not in blobs:
                    blobs[oid] = _git(repo, "cat-file", "blob", oid)
                yield name, blobs[oid]
    else:
        tree = Path(root)
        if not tree.is_dir():
            raise ValueError(f"需要源码归档目录 {tree}")
        for path in tree.rglob("*.py"):
            if not path.is_symlink() and path.is_file():
                yield path.relative_to(tree).as_posix(), path.read_text(encoding="utf-8")


def changed_lines(before, after):
    diff = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    for op, _, _, start, end in diff.get_opcodes():
        if op == "delete":
            yield start
            yield start + 1
        elif op != "equal":
            yield from range(start + 1, end + 1)


def classes(body, prefix=""):
    for node in body:
        if isinstance(node, ast.ClassDef):
            name = prefix + node.name
            yield name, node
            yield from classes(node.body, name + ".")


def call_name(fn):
    return fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")


def cann_loads(node, scope="模块作用域"):
    """标出导入所在作用域。辅助模块或函数的首次执行时机由调用方决定。"""
    names = ()
    if isinstance(node, ast.Import):
        names = (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
        names = (node.module,)
    elif (isinstance(node, ast.Call) and call_name(node.func) in
          ("import_module", "__import__", "importorskip") and node.args
          and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        names = (node.args[0].value,)
    if any(name.partition(".")[0] == "cann_ops_transformer" for name in names):
        yield node.lineno, scope

    for child in ast.iter_child_nodes(node):
        # 默认参数和装饰器在定义时求值。
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and isinstance(child, ast.stmt):
            yield from cann_loads(child, f"函数 {node.name}")
        else:
            yield from cann_loads(child, scope)


def coverage(base, head):
    """只定位语法线索。按名称关联父类，动态派发、别名和外仓实现需另查。"""
    methods = defaultdict(list)
    weights = defaultdict(list)
    checks = []
    selectors = False
    selection_checks = {}

    def record(path, key, line):
        selection_checks[path, key] = min(line, selection_checks.get((path, key), line))

    registered = False
    conversions = []
    for path, source in sorted(head.items()):
        old = base.get(path, "")
        consumer = path.startswith(("torchtitan_ascend/models/", "torchtitan_ascend/overrides/"))
        if old == source and not path.startswith("torchtitan_ascend/"):
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError) as exc:
            yield f"未解析 {path}:{getattr(exc, 'lineno', '?')} {exc}"
            continue
        changed = set(changed_lines(old, source)) if old != source else set()
        if old != source:
            for line, scope in cann_loads(tree):
                checks.append((path, line, f"{scope} 引用 cann_ops_transformer，"
                               "检查收集测试或生成配方时是否提前加载可选算子", None))
        for name, cls in classes(tree.body):
            bases = [ast.unparse(b) for b in cls.bases]
            touched = changed and any(n in changed for n in range(cls.lineno, cls.end_lineno + 1))
            if touched:
                if any(b.split(".")[-1] == "Function" for b in bases):
                    checks.append((path, cls.lineno, f"自定义算子 {name}，核对严格检查和输出布局", None))
                if any(b.split(".")[-1] == "ModelConfigTransform" for b in bases):
                    selectors = True
            for fn in cls.body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                methods[name, fn.name].append(f"{path}:{fn.lineno}")
                if touched:
                    for parent in bases:
                        checks.append((path, fn.lineno, f"{name}.{fn.name}", (parent, fn.name)))

        if not consumer and not changed:
            continue
        for node in ast.walk(tree):
            if consumer and isinstance(node, ast.Attribute) and node.attr in ("weight", "bias"):
                owner = node.value
                if isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name):
                    if owner.value.id == "self" and isinstance(node.ctx, ast.Load):
                        weights[path, owner.attr, node.attr].append(node.lineno)
            if getattr(node, "lineno", None) not in changed:
                continue
            # 对同一文件中同类约束仅展示首个位置。是否有选择器要等全仓扫描后确定。
            if isinstance(node, ast.Attribute) and node.attr == "_owner":
                record(path, "owner", node.lineno)
            if isinstance(node, ast.FunctionDef) and node.name == "__post_init__":
                if any(isinstance(n, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for n in ast.walk(node)):
                    record(path, "bounds", node.lineno)
            if path.startswith("tests/"):
                tolerance = isinstance(node, ast.Assert) and any(
                    isinstance(n, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for n in ast.walk(node.test)
                )
                if tolerance or (
                    isinstance(node, ast.Call) and call_name(node.func) in ("assert_close", "allclose")
                ):
                    record(path, "tolerance", node.lineno)
            if isinstance(node, ast.ExceptHandler):
                caught = ast.unparse(node.type) if node.type else "bare"
                checks.append((path, node.lineno, f"except {caught}，核对异常是否被吞掉或误归因", None))
            if not isinstance(node, ast.Call):
                continue
            op = call_name(node.func)
            if op in ("traverse", "apply_transforms") and not path.startswith("tests/"):
                selectors = True
            if op in ("register_local_autograd_function", "register_decomposition"):
                registered = True
                checks.append((path, node.lineno, f"{op}，核对全局分片和 meta 重放", None))
            if (consumer and op in {"to", "type_as", "float", "bfloat16", "half"}
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Call)):
                conversions.append((path, node.func.end_lineno, op))
            if op in ("raises", "parametrize"):
                checks.append((path, node.lineno, f"{op}，对照各参数成功与失败路径的独立覆盖", None))
            if op in ("skip", "skipif", "importorskip"):
                checks.append((path, node.lineno, f"{op}，区分跳过条件与真实支持范围", None))

    for path, line, detail, parent in sorted(checks, key=lambda item: item[:2]):
        loc = f"{path}:{line}"
        if parent is None:
            yield f"{loc}  {detail}"
        elif parent in methods:
            refs = ", ".join(p for p in methods[parent] if p != loc)
            if refs:
                yield f"{loc}  {detail} → 同名候选 {'.'.join(parent)} @ {refs}，用相同输入核对父类"
    if registered:
        for path, line, op in sorted(conversions):
            yield f"{path}:{line}  调用结果再做 .{op}，核对推导通过后的布局能否传到下游"
    if selectors:
        questions = {
            "owner": "只查 owner 能否识别派生配置？反查其他变换重载的 build，换序核对参数冻结和梯度",
            "bounds": "对照锁定后端的实际入参和取值范围，分别查默认值、空值、上下界与越界值",
            "tolerance": "若替换未生效且仍跑参考实现，误差断言能否失败？核实前反向真实算子和 dtype",
        }
        for (path, key), line in sorted(selection_checks.items()):
            yield f"{path}:{line}  {questions[key]}"
        yield "配置替换：核对预设之外可显式选中的目标。下列直接读参点是否绕过计算？逐个核实类型、统计及切换后端的先后顺序。"
        for (path, owner, attr), lines in sorted(weights.items()):
            yield f"{path}:{','.join(map(str, sorted(lines)))}  self.{owner}.{attr}"
    for path in sorted(base.keys() - head.keys()):
        yield f"删除或移动 {path}，检查原调用及注册"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="传本地 Git 仓时两端为完整 SHA，否则为两个源码归档目录")
    parser.add_argument("base", help="共同基线")
    parser.add_argument("head", help="受审版本")
    args = parser.parse_args()
    try:
        blobs = {}
        base, head = (dict(sources(root, args.repo, blobs)) for root in (args.base, args.head))
        print("以下是需复核的候选，不代表缺陷。未命中仍需阅读 diff 和调用方。")
        for line in coverage(base, head):
            print(line)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"范围读取不完整，请按 diff 人工核查：{exc}\n")


if __name__ == "__main__":
    main()
