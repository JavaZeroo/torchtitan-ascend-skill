"""Read official CANN sources and stage immutable Docker build inputs."""

import fcntl
import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

REGISTRY = "https://swr.cn-south-1.myhuaweicloud.com"
REPOSITORY = "ascendhub/cann"
WEEKLY_INDEX = "https://ascend.devcloud.huaweicloud.com/artifactory/cann-run-mirror/software/master/"
BASE_SYSTEMS = ("ubuntu22.04", "openeuler24.03")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MANIFEST_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


def request(url, headers=None, method="GET"):
    query = urllib.request.Request(url, headers=headers or {}, method=method)
    return urllib.request.urlopen(query, timeout=30)


def json_request(url, headers=None):
    with request(url, headers) as response:
        return json.load(response)


def image_candidates(limit=4, base_os=BASE_SYSTEMS[0]):
    tag_pattern = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?-950-" + re.escape(base_os) + r"-py3\.12-devel")
    query = urllib.parse.urlencode({"scope": f"repository:{REPOSITORY}:pull", "service": "dockyard"})
    token = json_request(f"{REGISTRY}/swr/auth/v2/registry/auth/?{query}")
    headers = {
        "Authorization": "Bearer " + (token.get("token") or token["access_token"]),
        "Accept": MANIFEST_TYPES,
    }
    url = f"{REGISTRY}/v2/{REPOSITORY}/tags/list?n=1000"
    tags = set()
    while url:
        with request(url, headers) as response:
            tags.update(json.load(response)["tags"] or [])
            next_link = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", ""))
        url = urllib.parse.urljoin(url, next_link[1]) if next_link else None
        if url and not url.startswith(REGISTRY + "/v2/"):
            raise ValueError("unexpected SWR pagination URL")

    def version(tag):
        major, minor, patch, beta = tag_pattern.fullmatch(tag).groups()
        return int(major), int(minor), int(patch), beta is None, int(beta or 0)

    results = []
    for tag in sorted(filter(tag_pattern.fullmatch, tags), key=version, reverse=True)[:limit]:
        with request(f"{REGISTRY}/v2/{REPOSITORY}/manifests/{tag}", headers) as response:
            manifest = json.load(response)
            digest = response.headers.get("Docker-Content-Digest", "")
        platform_digest = digest
        if "manifests" in manifest:
            platform_digest = next((
                item["digest"] for item in manifest["manifests"]
                if item["platform"].get("architecture") == "arm64"
                and item["platform"].get("os") == "linux"
            ), "")
        if DIGEST.fullmatch(digest) and DIGEST.fullmatch(platform_digest):
            results.append({"tag": tag, "reference": f"{REGISTRY[8:]}/{REPOSITORY}@{digest}",
                            "arm64_digest": platform_digest})
    if not results:
        raise ValueError("SWR returned no usable A5 images")
    return results


def links(url):
    with request(url) as response:
        return re.findall(r'href="([^"]+)"', response.read().decode())


def latest_weekly():
    for directory in sorted(filter(re.compile(r"20\d{15}/").fullmatch, links(WEEKLY_INDEX)), reverse=True):
        url = WEEKLY_INDEX + directory
        builds = {}
        for name in links(url):
            match = re.fullmatch(
                r"Ascend-cann-(toolkit|950-ops|nnal)_(\d+\.\d+\.\d+~weekly\.\d{8}\.\d+)_linux-aarch64\.run",
                name,
            )
            if match:
                component, version = match.groups()
                builds.setdefault(version, {})[component] = url + name
        for version, packages in sorted(builds.items(), reverse=True):
            if {"toolkit", "950-ops"} <= packages.keys():
                return {"version": version, "build": directory.rstrip("/"), "packages": packages}
    raise ValueError("Weekly mirror has no complete AArch64 950 bundle")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_package(url, cache, check_pending):
    name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    path = cache / name
    digest_file = cache / (name + ".sha256")
    with (cache / (name + ".lock")).open("a") as lock:
        while True:
            check_pending()
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(1)
        if path.is_file() and digest_file.is_file():
            return path, digest_file.read_text().strip()
        temp = cache / (name + ".partial")
        checksum = hashlib.sha256()
        try:
            with request(url) as response, temp.open("wb") as target:
                expected = response.headers.get("X-Checksum-Sha256")
                if not expected:
                    with request(url, method="HEAD") as metadata:
                        expected = metadata.headers.get("X-Checksum-Sha256")
                if not expected or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                    raise ValueError(f"official SHA-256 unavailable: {name}")
                while chunk := response.read(8 * 1024 * 1024):
                    check_pending()
                    target.write(chunk)
                    checksum.update(chunk)
            digest = checksum.hexdigest()
            if digest != expected.lower():
                raise ValueError(f"checksum mismatch: {name}")
            temp.replace(path)
            digest_file.write_text(digest)
        finally:
            temp.unlink(missing_ok=True)
    return path, digest


def prepare_context(task_dir, candidate, with_nnal, check_pending):
    weekly = candidate.get("weekly")
    context = task_dir / "build-image"
    context.mkdir(exist_ok=True)
    packages_dir = task_dir / "weekly-packages"
    packages_dir.mkdir(exist_ok=True)
    checksums = {}
    if weekly:
        cache = task_dir.parent / "weekly-cache" / weekly["build"]
        cache.mkdir(parents=True, exist_ok=True)
        components = ["toolkit", "950-ops"]
        if with_nnal:
            components.append("nnal")
        for component in components:
            if component not in weekly["packages"]:
                raise ValueError(f"Weekly bundle lacks {component}")
            package, digest = download_package(weekly["packages"][component], cache, check_pending)
            linked = packages_dir / package.name
            if not linked.exists():
                linked.hardlink_to(package)
            checksums[package.name] = digest
    checksum_file = packages_dir / "SHA256SUMS"
    if checksums:
        temporary = checksum_file.with_suffix(".new")
        temporary.write_text("".join(f"{digest}  {name}\n" for name, digest in checksums.items()))
        temporary.replace(checksum_file)
    elif not checksum_file.exists():
        checksum_file.touch()
    requirements = context / "requirements.txt"
    if not requirements.exists():
        requirements.hardlink_to(task_dir / "requirements.txt")
    wheels = context / "wheels"
    wheels.mkdir(exist_ok=True)
    for wheel in (task_dir / "wheels").iterdir():
        link = wheels / wheel.name
        if not link.exists():
            link.hardlink_to(wheel)
    return context, checksums
