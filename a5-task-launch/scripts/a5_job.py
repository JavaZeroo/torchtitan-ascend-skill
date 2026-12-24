#!/usr/bin/env python3
"""Publish immutable command or script snapshots to Starport and manage NPU jobs."""

import argparse
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit


CONFIG = Path("/opt/ljb-services/private/a5-scheduler.json")
PRIVATE_NAMES = {".git", ".ssh", ".docker", ".env", ".netrc", "a5-scheduler.json"}
TERMINAL = {"completed", "failed", "cancelled", "blocked"}


def load_config():
    with os.fdopen(os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW), "r") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError(f"{CONFIG} must be a private 0600 file")
        cfg = json.load(stream)
    if not isinstance(cfg, dict) or not all(
        isinstance(cfg.get(key), str) and Path(cfg[key]).is_absolute()
        for key in ("ca_file", "input_root", "output_root")
    ):
        raise ValueError("invalid scheduler configuration paths")
    if not isinstance(cfg.get("token"), str) or not re.fullmatch(r"[!-~]+", cfg["token"]):
        raise ValueError("invalid scheduler token")
    if not isinstance(cfg.get("url"), str):
        raise ValueError("expected a Starport HTTPS origin")
    endpoint = urlsplit(cfg["url"])
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
            or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment):
        raise ValueError("expected a Starport HTTPS origin")
    cfg["url"] = cfg["url"].rstrip("/")
    if "default_image" in cfg:
        raise ValueError("configure default_image on Starport and only default_entrypoint here")
    entry = cfg.get("default_entrypoint", [])
    if not isinstance(entry, list) or not all(isinstance(v, str) and v for v in entry):
        raise ValueError("invalid default entrypoint")
    return cfg


def request(cfg, path, body=None, *, allow_missing=False):
    context = ssl.create_default_context(cafile=cfg["ca_file"])
    endpoint = urlsplit(cfg["url"])
    conn = http.client.HTTPSConnection(endpoint.hostname, endpoint.port, timeout=30, context=context)
    headers = {"Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json"}
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request("POST" if data is not None else "GET", "/v1/" + path, data, headers)
        response = conn.getresponse()
        raw = response.read()
    finally:
        conn.close()
    try:
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError(f"Starport HTTP {response.status}, invalid JSON response") from None
    if not isinstance(result, dict):
        raise ValueError("unexpected scheduler response")
    if allow_missing and response.status == 404 and result.get("error") == "job not found":
        return None
    if response.status != 200:
        raise ValueError(f"Starport HTTP {response.status}, {result.get('error', 'request failed')}")
    return result


def tree_digest(root, destination=None):
    """Hash file names, contents and executable bits from the same reads used to copy them."""
    digest = hashlib.sha256()
    device = root.stat().st_dev

    def visit(directory):
        for path in sorted(directory.iterdir()):
            relative = path.relative_to(root)
            info = path.lstat()
            if path.name in PRIVATE_NAMES or info.st_dev != device:
                raise ValueError(f"excluded snapshot input: {relative}")
            dest = destination / relative if destination else None
            digest.update(bytes(relative) + b"\0")
            if stat.S_ISDIR(info.st_mode):
                digest.update(b"d")
                if dest:
                    dest.mkdir()
                visit(path)
                if dest:
                    dest.chmod(0o555)
            elif stat.S_ISREG(info.st_mode):
                mode = 0o555 if info.st_mode & 0o111 else 0o444
                digest.update(b"x" if mode == 0o555 else b"f")
                content = hashlib.sha256()
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                    if dest:
                        with dest.open("xb") as output:
                            while block := source.read(1024 * 1024):
                                output.write(block)
                                content.update(block)
                        dest.chmod(mode)
                    else:
                        content = hashlib.file_digest(source, "sha256")
                digest.update(content.digest())
            else:
                raise ValueError(f"symlink or special file in snapshot: {relative}")

    visit(root)
    return digest.hexdigest()


def snapshot(source, root=None):
    """For an existing request, compute its source key without publishing another copy."""
    if source.is_symlink() or not (source / "run.sh").is_file():
        raise ValueError("--source must be a directory containing run.sh")
    if root is None:
        return "agent/" + tree_digest(source)
    source, root = source.resolve(strict=True), root.resolve(strict=True)
    if root.is_relative_to(source):
        raise ValueError("snapshot input must not include the publication directory")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        digest = tree_digest(source, stage)
        final = root / digest
        stage.chmod(0o555)
        try:
            stage.rename(final)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            if final.is_symlink() or tree_digest(final) != digest:
                raise ValueError("published snapshot does not match its digest") from exc
    return "agent/" + digest


def copy_checkout(repo, destination):
    """Publish the current contents of tracked files. Never recurse into a checkout or follow external links."""
    repo = repo.resolve(strict=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args])

    if git("rev-parse", "--show-prefix").strip():
        raise ValueError(f"--repo requires a checkout root: {repo}")
    head = git("rev-parse", "HEAD").decode().strip()
    tracked = set()
    for record in git("ls-files", "--stage", "-z").split(b"\0"):
        if not record:
            continue
        metadata, raw = record.split(b"\t", 1)
        mode, _, stage = metadata.split()
        name = Path(os.fsdecode(raw))
        if stage != b"0" or mode not in (b"100644", b"100755", b"120000"):
            raise ValueError(f"unmerged path or submodule: {name}")
        if PRIVATE_NAMES.intersection(name.parts):
            raise ValueError(f"excluded snapshot input: {name}")
        tracked.add(name)
    destination.mkdir()
    for name in sorted(tracked):
        source = repo / name
        try:
            info = source.lstat()
        except FileNotFoundError:
            continue  # An unstaged deletion is part of the working tree.
        actual = source.resolve(strict=True)
        if actual != source and not stat.S_ISLNK(info.st_mode):
            raise ValueError(f"unexpected linked parent: {name}")
        if not actual.is_relative_to(repo) or actual.relative_to(repo) not in tracked or not actual.is_file():
            raise ValueError(f"expected a tracked file inside the checkout: {name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        # Internal file aliases become regular files in the read-only snapshot.
        shutil.copy(actual, target)
    if git("rev-parse", "HEAD").decode().strip() != head:
        raise ValueError(f"checkout changed during snapshot: {repo}")
    return head


def publish(args, root, entrypoint):
    if args.source is not None:
        return snapshot(args.source, root)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)
        heads = {}
        for repo in args.repo:
            name = identifier(repo.resolve().name)
            if name in heads or name in PRIVATE_NAMES | {"run.sh", "repositories.json"}:
                raise ValueError(f"duplicate or reserved repository name: {name}")
            heads[name] = copy_checkout(repo, source / name)
        lines = ["set -eo pipefail", "exec > /output/task.log 2>&1",
                 "export HOME=/output PYTHONDONTWRITEBYTECODE=1", "cd /inputs/code"]
        if heads:
            (source / "repositories.json").write_text(json.dumps(heads, indent=2) + "\n")
            paths = ":".join("/inputs/code/" + name for name in heads)
            lines.append('export PYTHONPATH=' + paths + '"${PYTHONPATH:+:$PYTHONPATH}"')
        lines.append("exec -- " + shlex.join([*entrypoint, *args.command]))
        (source / "run.sh").write_text("\n".join(lines) + "\n")
        return snapshot(source, root)


def submit(cfg, args):
    owner = args.owner or cfg.get("owner")
    if not owner:
        raise ValueError("supply --owner or configure owner")
    owner = identifier(owner)
    if args.image is None and args.image_node is not None:
        raise ValueError("--image-node requires --image")
    if args.image == "":
        raise ValueError("empty --image")
    if request(cfg, "health").get("status") != "ok":
        raise ValueError("scheduler health check failed")
    existing = request(cfg, "requests/" + args.request_id, allow_missing=True)
    root = Path(cfg["input_root"]) if existing is None else None
    entrypoint = cfg.get("default_entrypoint", []) if args.image is None else []
    key = publish(args, root, entrypoint)
    spec = {
        "request_id": args.request_id, "owner": owner,
        "cards": args.cards, "command": ["/bin/bash", "/inputs/code/run.sh"],
        "inputs": {"code": key}, "output": "agent/" + args.request_id,
    }
    if args.image is not None:
        spec["image"] = args.image
    if args.image_node is not None:
        spec["image_node"] = args.image_node
    if args.timeout_s is not None:
        spec["timeout_s"] = args.timeout_s
    if existing is not None:
        canonical = json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if existing.get("spec_sha256") != hashlib.sha256(canonical.encode()).hexdigest():
            raise ValueError("request_id already has a different specification")
        result = existing
    else:
        result = request(cfg, "jobs", spec)
    return dict(result, snapshot=key)


def identifier(value):
    if not isinstance(value, str) or value in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", value):
        raise argparse.ArgumentTypeError("invalid scheduler identifier")
    return value


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("health")
    actions.add_parser("resources")
    images = actions.add_parser("images", help="list local Docker images on Starport nodes")
    images.add_argument("--node", type=identifier, help="limit inventory to one node")
    images.add_argument("--search", help="match a tag, digest or image ID substring")
    actions.add_parser("jobs")
    actions.add_parser("request").add_argument("request_id", type=identifier)
    for action in ("status", "cancel", "wait"):
        actions.add_parser(action).add_argument("job_id", type=identifier)
    job = actions.add_parser("submit")
    job.add_argument("--request-id", type=identifier, required=True)
    job.add_argument("--owner", type=identifier, help="defaults to the configured owner")
    job.add_argument("--source", type=Path, help="prepared directory containing run.sh")
    job.add_argument("--repo", type=Path, action="append", default=[], help="include tracked worktree files for a command")
    job.add_argument("--image", help="omit for automatic node and image selection, or supply a registry or local image")
    job.add_argument("--image-node", type=identifier, help="scheduler node name for local images")
    job.add_argument("--cards", type=int, choices=range(1, 9), required=True)
    job.add_argument("--timeout-s", type=int)
    job.add_argument("--wait", action="store_true", help="wait for the job and check its exit status")
    job.add_argument("command", nargs=argparse.REMAINDER, help="-- program [args...]")
    args = parser.parse_args(argv)
    args.wait = args.action == "wait" or (args.action == "submit" and args.wait)
    if args.action == "submit":
        if args.command and args.command[0] != "--":
            parser.error("put -- before the command")
        args.command = args.command[1:]
        if args.source is None and not args.command:
            parser.error("supply --source or -- program [args...]")
        if args.source is not None and (args.repo or args.command):
            parser.error("--source supplies its own run.sh and cannot be combined with --repo or a command")
        if args.timeout_s is not None and not 1 <= args.timeout_s <= 604800:
            parser.error("--timeout-s must be between 1 and 604800")
    return args


def run(cfg, args):
    if args.action == "submit":
        result = submit(cfg, args)
    elif args.action == "images":
        filters = {"node": args.node, "q": args.search}
        query = urlencode({k: v for k, v in filters.items() if v is not None})
        return request(cfg, "images" + ("?" + query if query else ""))
    elif args.action == "request":
        result = request(cfg, "requests/" + args.request_id)
    elif args.action in ("status", "wait"):
        result = request(cfg, "jobs/" + args.job_id)
    elif args.action == "cancel":
        result = request(cfg, "jobs/" + args.job_id + "/cancel", {})
    else:
        result = request(cfg, args.action)
    if args.wait:
        job_id = result["job_id"]
        last = None
        while result["state"] not in TERMINAL:
            current = (result["state"], result.get("reason", ""))
            if current != last:
                print(" ".join((job_id, *current)).rstrip().replace(cfg["token"], "[redacted]"),
                      file=sys.stderr, flush=True)
                last = current
            time.sleep(5)
            result.update(request(cfg, "jobs/" + job_id))
    for job in result.get("jobs", [result]):
        if "job_id" in job:
            job["dashboard_url"] = cfg["url"] + "/#jobs?job=" + job["job_id"]
        for attempt in job.get("attempts", []):
            relative = Path(attempt["output"]).relative_to("agent")
            if ".." in relative.parts:
                raise ValueError("invalid output path")
            attempt["output_path"] = str(Path(cfg["output_root"]) / relative)
    return result


def main(argv=None):
    args = parse_args(argv)
    cfg = None
    try:
        cfg = load_config()
        result = run(cfg, args)
    except KeyboardInterrupt:
        print("Interrupted. Use the request or job ID to check Starport before resubmitting.", file=sys.stderr)
        return 130
    except (OSError, ValueError, argparse.ArgumentTypeError, subprocess.CalledProcessError, http.client.HTTPException) as exc:
        message = str(exc)
        if cfg:
            message = message.replace(cfg["token"], "[redacted]")
        print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2).replace(cfg["token"], "[redacted]"))
    if args.wait:
        return int(result["state"] != "completed" or not result["attempts"] or result["attempts"][-1]["exit_code"] != 0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
