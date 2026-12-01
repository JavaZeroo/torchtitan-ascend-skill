#!/usr/bin/env python3
"""从已有 Git 检出的提交对象确定 PR 范围和复审变化。"""

import argparse
import os
import re
import subprocess
import sys


def _git(repo, *args, ok=(0,)):
    # 部分克隆缺对象时也保持本地只读。status 无需刷新磁盘上的索引。
    env = dict(os.environ, GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1")
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "--no-replace-objects", "-C", repo,
             "-c", "core.quotePath=false", "-c", "core.fsmonitor=", *args],
            capture_output=True, encoding="utf-8", errors="backslashreplace", env=env,
        )
    except OSError as exc:
        raise RuntimeError(f"无法运行 Git: {exc}") from exc
    if result.returncode not in ok:
        raise RuntimeError(result.stderr.strip() or f"git {args[0]} 退出码 {result.returncode}")
    return result.stdout


def _commit_exists(repo, sha):
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
        raise RuntimeError(f"需要完整的小写提交 SHA: {sha!r}")
    resolved = _git(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", ok=(0, 1))
    return resolved.strip() == sha


def _bases(repo, left, right):
    return _git(repo, "merge-base", "--all", left, right, ok=(0, 1)).splitlines()


def _changes(repo, left, right):
    return _git(repo, "diff", "--no-relative", "--no-color", "--no-ext-diff",
                "--name-status", "--find-renames", left, right, "--").rstrip("\n") or "（无）"


def _previous_lines(repo, head, merge_base, previous_head, previous_base):
    lines = [f"previous_head={previous_head}"]
    if not _commit_exists(repo, previous_head):
        return lines + ["本地缺少上轮 head，按本轮完整变更复审"]
    if previous_head == head:
        lines.append("两轮 head 相同")
    else:
        fast_forward = previous_head in _bases(repo, previous_head, head)
        kind = "快进" if fast_forward else "非快进，可能有 rebase 或回退"
        lines.extend([f"两轮提交树差异 ({kind})", _changes(repo, previous_head, head)])
    if not previous_base:
        return lines + ["未提供上轮 base，无法判定两轮共同基线是否一致"]
    if not _commit_exists(repo, previous_base):
        return lines + ["本地缺少上轮 base，无法核对上轮共同基线"]
    old_bases = _bases(repo, previous_base, previous_head)
    if len(old_bases) != 1:
        return lines + [f"上轮共同基线数为 {len(old_bases)}，按本轮完整变更复审"]
    lines.append(f"previous_merge_base={old_bases[0]}")
    if old_bases[0] != merge_base:
        lines.append("两轮共同基线不同，结合两轮各自相对共同基线的 diff 复核意见")
    return lines


def report(repo, base, head, previous_head=None, previous_base=None):
    """返回提交范围与可选的复审差异。参数无效或 Git 查询失败时抛 RuntimeError。"""
    if previous_base and not previous_head:
        raise RuntimeError("--previous-base 需要同时指定 --previous-head")
    repo = _git(repo, "rev-parse", "--show-toplevel").rstrip("\n")
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise RuntimeError("浅检出缺少完整祖先关系，请使用完整检出")
    for sha in (base, head):
        if not _commit_exists(repo, sha):
            raise RuntimeError(f"检出中缺少提交 {sha}，请核对 PR 版本并补齐本地对象")
    bases = _bases(repo, base, head)
    if len(bases) != 1:
        raise RuntimeError(f"{base} 和 {head} 的共同基线数为 {len(bases)}: {' '.join(bases)}")
    merge_base = bases[0]
    lines = [f"repo={repo}", f"base={base}", f"head={head}", f"merge_base={merge_base}"]
    checkout = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).strip()
    if checkout != head:
        lines.append(f"工作树 HEAD={checkout or '未创建提交'}，读受审文件用 git show {head}:<path>")
    else:
        sparse = _git(repo, "config", "--type=bool", "--default=false", "--get", "core.sparseCheckout")
        if sparse.strip() == "true":
            lines.append("工作树为稀疏检出，完整文件请从 head 对象读取")
        elif _git(repo, "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
            lines.append("工作树有本地改动，受审文件请从 head 对象读取")
        else:
            lines.append("工作树与受审 head 一致，git status 干净，非稀疏检出")
    lines.extend(["本轮文件 (merge-base → head)", _changes(repo, merge_base, head)])

    if previous_head:
        lines.extend(_previous_lines(repo, head, merge_base, previous_head, previous_base))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="已有本地 Git 检出")
    parser.add_argument("--base", required=True, help="本轮目标分支完整提交 SHA")
    parser.add_argument("--head", required=True, help="本轮受审提交完整 SHA")
    parser.add_argument("--previous-head", help="上轮受审提交完整 SHA")
    parser.add_argument("--previous-base", help="上轮目标分支完整提交 SHA")
    try:
        sys.stdout.write(report(**vars(parser.parse_args())))
    except RuntimeError as exc:
        parser.exit(1, f"本地取证失败: {exc}\n")


if __name__ == "__main__":
    main()
