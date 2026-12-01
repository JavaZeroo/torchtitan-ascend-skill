"""Read-only GitCode Actions v8 endpoints and per-step job logs."""
import http.client
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib


API = "https://api.gitcode.com/api/v8/repos"
# Bound both the download and the uncompressed log set before reading ZIP entries.
MAX_BYTES = 64 * 1024 * 1024


def _runs_path(repo):
    parts = repo.split("/")
    if len(parts) != 2 or any(not re.fullmatch(r"[\w.-]+", s, re.ASCII) or s in (".", "..") for s in parts):
        raise ValueError("无效 GitCode 仓库路径")
    return f"{API}/{repo}/actions/runs"


def _identifier(value):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("无效 Actions ID")
    return value


class _HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RuntimeError("Actions 返回了非 HTTPS 重定向")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "pr-review/actions"})
    token = os.environ.get("GITCODE_API", "").strip()
    if token and urllib.parse.urlsplit(url).netloc == "api.gitcode.com":
        # urllib omits unredirected headers from the request to the log storage service.
        req.add_unredirected_header("PRIVATE-TOKEN", token)
    opener = urllib.request.build_opener(_HttpsRedirect())
    for attempt in range(2):
        try:
            with opener.open(req, timeout=30) as response:
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise RuntimeError("Actions 响应超过 64 MiB，无法完整读取")
                return response.headers.get_content_type(), data
        except urllib.error.HTTPError as exc:
            exc.close()
            if attempt or exc.code not in (429, 500, 502, 503, 504):
                raise RuntimeError(f"GitCode Actions GET 返回 HTTP {exc.code}") from None
        except (OSError, http.client.HTTPException):
            if attempt:
                raise RuntimeError("GitCode Actions GET 网络错误，未收到完整响应") from None
        time.sleep(1)


def _json(url):
    _, data = _get(url)
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, ValueError):
        raise RuntimeError("GitCode Actions 返回了无效 JSON") from None
    if not isinstance(value, dict):
        raise RuntimeError("GitCode Actions 返回的 JSON 类型不符合接口约定")
    return value


def _collection(data, key, id_key):
    total, items = data.get("total_count"), data.get(key)
    if type(total) is not int or not isinstance(items, list) or total < len(items):
        raise RuntimeError(f"无法核对 Actions 的 {key} 条数")
    ids = [item.get(id_key) for item in items if isinstance(item, dict)]
    if any(not isinstance(ident, str) or not ident for ident in ids) or len(set(ids)) != len(items):
        raise RuntimeError(f"Actions {key} 缺少 ID 或包含重复项")
    return total, items


def recent_runs(repo, number, limit=5):
    """Return the total and first page of runs for this PR number."""
    if not 1 <= limit <= 100:
        raise ValueError("Actions 单页条数范围是 1–100")
    params = urllib.parse.urlencode({"pull_request_id": int(number), "per_page": limit, "page": 1})
    data = _json(f"{_runs_path(repo)}?{params}")
    total, records = _collection(data, "workflow_runs", "workflow_run_id")
    if len(records) != min(limit, total):
        raise RuntimeError("Actions 运行列表不完整，请重新读取")
    if any(str(item.get("pull_request_id")) != str(number) for item in records):
        raise RuntimeError(f"Actions 返回的运行记录无法全部归属到 PR #{number}")
    return total, records


def run(repo, run_id):
    return _json(f"{_runs_path(repo)}/{_identifier(run_id)}")


def jobs(repo, run_id):
    # The jobs endpoint returns all jobs; its schema has no page/per_page parameter.
    data = _json(f"{_runs_path(repo)}/{_identifier(run_id)}/jobs")
    total, records = _collection(data, "jobs", "id")
    if len(records) != total:
        raise RuntimeError(f"Actions 仅返回 {len(records)}/{total} 个 job，请重新读取")
    return records


def job_log(repo, run_id, job_id):
    """Return {step-log filename: text}; missing/expired logs raise RuntimeError."""
    url = f"{_runs_path(repo)}/{_identifier(run_id)}/jobs/{_identifier(job_id)}/download_log"
    content_type, data = _get(url)
    if not data:
        raise RuntimeError("Actions job 日志为空")
    if content_type == "text/plain" and not data.startswith(b"PK"):
        return {"job.log": data.decode("utf-8-sig", errors="replace")}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [info for info in archive.infolist() if not info.is_dir()]
            if not entries or not any(info.file_size for info in entries):
                raise RuntimeError("Actions ZIP 中无可读步骤日志")
            if sum(info.file_size for info in entries) > MAX_BYTES:
                raise RuntimeError("Actions 步骤日志超过 64 MiB，无法完整读取")
            if len({info.filename for info in entries}) != len(entries):
                raise RuntimeError("Actions ZIP 含重名步骤日志，无法区分来源")
            return {info.filename: archive.read(info).decode("utf-8-sig", errors="replace") for info in entries}
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        raise RuntimeError("Actions 返回了无法读取的日志包") from None
