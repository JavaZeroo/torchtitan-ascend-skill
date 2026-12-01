#!/usr/bin/env python3
"""Read a GitCode PR once and reuse its metadata and discussion snapshot."""
import argparse
import itertools
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from review_comments import render_activity, render_comments
from review_git import report as git_report

# The A5 workspace owns authentication, transport and retry behavior.
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import gitcode_pr


def target(value):
    """Accept a bare number, #N, !N or a GitCode browser link."""
    if re.fullmatch(r"[!#]?[1-9][0-9]*", value):
        return "Ascend/torchtitan-ascend", int(value.lstrip("!#"))
    url = urlsplit(value)
    path = re.fullmatch(
        r"/([\w.-]+)/([\w.-]+)/(?:pull|pulls|merge_requests)/([1-9][0-9]*)(?:/diffs?|/files|/commits)?/?",
        url.path, re.ASCII,
    )
    if url.scheme == "https" and url.netloc.lower() == "gitcode.com" and path:
        owner, name, number = path.groups()
        if owner not in (".", "..") and name not in (".", ".."):
            return f"{owner}/{name}", int(number)
    raise ValueError("请传正整数 PR 编号或 GitCode PR 的 HTTPS 链接")


def metadata(repo, number):
    pr = gitcode_pr.get_pr(repo, number)
    for side in ("head", "base"):
        if not re.fullmatch(r"[0-9a-f]{40}", (pr.get(side) or {}).get("sha") or ""):
            raise ValueError(f"GitCode 返回的 {side}.sha 无效")
    target_repo = (pr["base"].get("repo") or {}).get("full_name") or ""
    if pr.get("number") != number or target_repo.casefold() != repo.casefold():
        raise ValueError("GitCode 返回的 PR 编号或目标仓与请求不符")
    return pr


def read_comments(repo, number):
    comments = []
    seen = set()
    for page in itertools.count(1):
        _, batch = gitcode_pr.request("GET", f"/repos/{repo}/pulls/{number}/comments",
                                      params={"page": page, "per_page": 100})
        if not isinstance(batch, list):
            raise ValueError("GitCode 评论接口未返回列表")
        for root in batch:
            ident = root.get("id")
            if ident is None or ident in seen:
                raise ValueError(f"评论分页缺少 ID 或有重复记录（第 {page} 页），请重新读取")
            seen.add(ident)
        comments.extend(batch)
        if len(batch) < 100:
            return comments


def save(snapshot):
    # A new snapshot cannot overwrite another review or its previous comparison point.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=f"pr-{snapshot['number']}-",
                                     suffix=".json", delete=False) as stream:
        json.dump(snapshot, stream, ensure_ascii=False)
        return stream.name


def refs(pr):
    lines = [f"{pr['html_url']}  {pr['title']}",
             f"作者 {(pr.get('user') or {}).get('login')}  状态 {pr['state']}  draft={pr.get('draft')}"]
    for side in ("base", "head"):
        ref = pr[side]
        source = (ref.get("repo") or {}).get("full_name") or "?"
        lines.append(f"{side} {ref['sha']}  {source}@{ref.get('ref')}")
    labels = [label['name'] for label in pr.get('labels') or [] if label.get('name')]
    if labels:
        lines.append("标签 " + ", ".join(labels))
    checks = pr.get("mergeable_state") or {}
    if checks.get("ci_state_passed") is not None:
        lines.append(f"平台字段 ci_state_passed={checks['ci_state_passed']}")
    return "\n".join(lines)


def changes(old, new):
    old_pr, pr = old["pr"], new["pr"]
    fields = sorted(key for key in old_pr.keys() | pr.keys() if old_pr.get(key) != pr.get(key))
    before = {item["id"]: item for item in old["comments"]}
    after = {item["id"]: item for item in new["comments"]}
    changed = [item for ident, item in after.items() if item != before.get(ident)]
    removed = sorted(before.keys() - after.keys())
    lines = []
    if fields:
        lines.extend(["PR 字段变化 " + ", ".join(fields), refs(pr)])
        for side in ("base", "head"):
            if pr[side]["sha"] != old_pr[side]["sha"]:
                lines.append(f"上次 {side} {old_pr[side]['sha']}")
        if "body" in fields:
            lines.append("正文已更新，用 --read <新快照> --body 读取。")
    if changed:
        lines.append("新增或有变化的讨论 ID " + ", ".join(str(item["id"]) for item in changed))
        lines.append(render_comments(changed))
    if removed:
        lines.append("本次读取已无的讨论 ID " + ", ".join(map(str, removed)))
    return "\n".join(lines)


def overview(snapshot):
    pr = snapshot["pr"]
    body = (pr.get("body") or "").strip()
    preview = body if len(body) <= 600 else body[:600] + "…[截断，用 --body 读取全文]"
    return "\n".join([refs(pr), f"PR 正文（{len(body)} 字符）", preview, render_comments(snapshot["comments"])])


def main(argv=None):
    parser = argparse.ArgumentParser(description="GitCode PR 只读概览、讨论、Actions 和复审增量")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("pr", nargs="?", metavar="PR", help="编号（默认 Ascend/torchtitan-ascend）、GitCode PR 或 Actions run 链接")
    source.add_argument("--read", type=Path, metavar="快照", help="离线读取已有快照")
    source.add_argument("--refresh", type=Path, metavar="旧快照", help="联网比较版本、正文和讨论，输出差异")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--refs", action="store_true", help="只看两端版本与 PR 状态，联网时仅请求元数据")
    view.add_argument("--body", action="store_true", help="查看完整 PR 正文")
    view.add_argument("--comments", action="store_true", help="只看讨论索引，联网时只请求评论")
    view.add_argument("--activity", action="store_true", help="列出折叠的流程回执与 ID，按需用 --thread 展开")
    view.add_argument("--actions", action="store_true", help="查该 PR 的 GitCode Actions 运行与各 job 状态")
    view.add_argument("--thread", metavar="ID", help="看完整讨论，接受根评论、嵌套回复或讨论 ID")
    view.add_argument("--local", type=Path, metavar="检出", help="用本地对象核对 merge-base 和变更文件")
    parser.add_argument("--run", metavar="ID", help="选定 Actions run，默认取平台列表首条")
    parser.add_argument("--job", metavar="名称或ID", help="读取一个 Actions job 的 checkout、测试与失败证据")
    parser.add_argument("--case", metavar="用例", help="在所选 job 中按 node ID 或配方名的子串筛选结果")
    args = parser.parse_args(argv)
    comments_view = args.comments or args.activity or args.thread is not None
    action_link = args.pr and "/actions/runs/" in args.pr
    if args.actions or action_link or any(value is not None for value in (args.run, args.job, args.case)):
        if not args.pr or args.refs or args.body or args.local or comments_view:
            parser.error("Actions 使用在线 PR 编号、PR 链接或 run 链接，与快照和其他视图分开调用")
        from review_actions import action_report, run_link
        if action_link:
            link = run_link(args.pr)
            if not link or (args.run is not None and args.run != link[1]):
                parser.error("无效的 GitCode Actions run 链接或 --run 与链接不一致")
            repo, run_id = link
            number = None
        else:
            repo, number = target(args.pr)
            run_id = args.run
        for line in action_report(repo, number, run_id, args.job, args.case):
            print(line)
        return
    if args.refresh and (args.refs or args.body or comments_view):
        parser.error("选择单项视图请用 PR 或 --read，--refresh 比较整份快照")
    previous = None
    path = args.read or args.refresh
    if path:
        with path.open(encoding="utf-8") as stream:
            snapshot = json.load(stream)
        if not isinstance(snapshot, dict) or not (
            isinstance(snapshot.get("pr"), dict) and isinstance(snapshot.get("comments"), list)
            and isinstance(snapshot.get("repo"), str) and isinstance(snapshot.get("number"), int)
        ):
            raise ValueError(f"{path} 不是 review_pr.py 生成的完整快照")
        repo, number = snapshot["repo"], snapshot["number"]
    else:
        repo, number = target(args.pr)

    if not args.read:
        if comments_view:
            notes = read_comments(repo, number)
            print(render_activity(notes) if args.activity else render_comments(notes, thread=args.thread))
            return
        pr = metadata(repo, number)
        if args.refs or args.body:
            print(refs(pr) if args.refs else pr.get("body") or "")
            return
        previous = snapshot if args.refresh else None
        snapshot = {"repo": repo, "number": number, "pr": pr, "comments": read_comments(repo, number)}
        if snapshot != previous:
            path = save(snapshot)
    print(f"快照 {path}")
    pr = snapshot["pr"]
    if previous is not None:
        print(changes(previous, snapshot) or "两次读取的 PR 元数据与讨论一致。")
    elif args.refs:
        print(refs(pr))
    elif args.body:
        print(pr.get("body") or "")
    elif args.activity:
        print(render_activity(snapshot["comments"]))
    elif comments_view:
        print(render_comments(snapshot["comments"], thread=args.thread))
    elif not (args.read and args.local):
        print(overview(snapshot))
    if args.local:
        print(git_report(args.local, pr["base"]["sha"], pr["head"]["sha"],
                         previous["pr"]["head"]["sha"] if previous else None,
                         previous["pr"]["base"]["sha"] if previous else None), end="")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        sys.exit(f"评审取证失败：{error}")
