"""Compact GitCode Actions views for a PR, a specific run, or one job's evidence."""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import actions_api
from actions_log import summarize_log


def run_link(value):
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc.lower() != "gitcode.com":
        return None
    match = re.fullmatch(
        r"/([\w.-]+)/([\w.-]+)/actions/runs/([a-zA-Z0-9_-]+)/?", url.path, re.ASCII
    )
    if not match or any(part in (".", "..") for part in match.groups()[:2]):
        return None
    owner, name, run_id = match.groups()
    return f"{owner}/{name}", run_id


def display_time(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "时间未知"
    return datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def failure_summary(jobs):
    failed = [job for job in jobs if job["status"] == "FAILED"]
    if not failed:
        return ""
    if len(failed) == 1 and not failed[0].get("end_time"):
        return f"记录到的失败 job：{failed[0]['name']}（结束时间未知）"
    if len(failed) > 1 and any(not job.get("end_time") for job in failed):
        return "部分失败 job 缺结束时间，无法确认最早失败的 job。"
    earliest = min(job.get("end_time") or 0 for job in failed)
    names = [job["name"] for job in failed if (job.get("end_time") or 0) == earliest]
    return f"最早结束的失败 job：{', '.join(names)}（{display_time(earliest)}）"


def check_run(run, run_id, pr_number):
    if run.get("workflow_run_id") != run_id or not run_id:
        raise ValueError("Actions 返回的 run ID 与请求不符")
    if pr_number is not None and str(run.get("pull_request_id")) != str(pr_number):
        raise ValueError(f"该 run 关联 PR {run.get('pull_request_id')}，请求的是 PR {pr_number}")


def failed_steps(job):
    names = [step["name"] for step in job.get("steps") or [] if step.get("status") == "FAILED"]
    return "  失败步骤 " + ", ".join(names) if names else ""


def action_report(repo, number, run_id=None, job=None, case=None):
    """Yield the verified run/job view before opening optional job logs."""
    if case is not None and (not job or not case.strip()):
        raise ValueError("--case 需要指定 --job 和非空的用例筛选词")
    if run_id is None:
        total, recent = actions_api.recent_runs(repo, number)
        yield f"{repo} PR #{number} · GitCode Actions，最近 {len(recent)} / {total} 条"
        if not recent:
            return
        for row in recent:
            ident = row["workflow_run_id"]
            yield (f"  #{row['run_number']} {row['status']}  {row['workflow_name']}  "
                   f"{display_time(row.get('start_time'))}  {ident}")
        run = recent[0]
        run_id = run["workflow_run_id"]
    else:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
            raise ValueError("无效的 Actions run ID")
        run = actions_api.run(repo, run_id)
        check_run(run, run_id, number)
    yield f"https://gitcode.com/{repo}/actions/runs/{run_id}"
    yield (f"{run['workflow_name']} #{run['run_number']}  {run['status']}  "
           f"PR {run.get('pull_request_id') or '未关联'}  事件 {run.get('event') or '未知'}")
    yield f"run 元数据 head_sha={run.get('head_sha') or '未提供'}"
    jobs = actions_api.jobs(repo, run_id)
    if job is None:
        for item in jobs:
            yield f"  {item['status']}  {item['name']}  {item['id']}{failed_steps(item)}"
        if not jobs:
            yield "当前未返回 job。"
        summary = failure_summary(jobs)
        if summary:
            yield summary
        if jobs:
            yield "查实际 checkout 和用例时，用 --job <名称或 ID> 读取选定 job 的日志。"
        return
    matches = [item for item in jobs if item["id"] == job] or [item for item in jobs if item["name"] == job]
    if len(matches) != 1:
        if matches:
            raise ValueError("job 名称有多个匹配，请用 ID：" + ", ".join(item["id"] for item in matches))
        raise ValueError(f"该 run 没有 job {job!r}，可选：" + ", ".join(item["name"] for item in jobs))
    selected = matches[0]
    yield f"job {selected['name']}  {selected['status']}  {selected['id']}{failed_steps(selected)}"
    if selected["status"] == "INIT" and not selected.get("start_time"):
        yield "该 job 尚无开始记录，checkout 和用例结果未验证。"
        return
    logs = actions_api.job_log(repo, run_id, selected["id"])
    yield summarize_log(logs, repo=repo, case=case)
