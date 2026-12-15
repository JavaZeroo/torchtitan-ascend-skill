#!/usr/bin/env python3
"""Submit and recover single-host Ascend 950 jobs from the A5 workspace."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid

import a5_task_cann as cann

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[3]
SCRIPTS_REL = SCRIPTS.relative_to(ROOT).as_posix()
TASKS = ROOT / "artifacts" / "a5-tasks"
TERMINAL = {"succeeded", "failed", "cancelled", "queue_timeout"}
JOB_ID = re.compile(r"[0-9a-f]{12}")
MODELS = ("Ascend950DT", "Ascend950PR")
ENVIRONMENT_CHECK_SECONDS = 900
DEVICE_CHECK_SECONDS = 600


class SourceUnavailable(RuntimeError):
    pass


def read(path):
    return json.loads(path.read_text())


def enabled_hosts(hosts):
    disabled_file = SCRIPTS / "a5_task_disabled_hosts.txt"
    disabled = set(disabled_file.read_text().splitlines()) if disabled_file.exists() else set()
    return {host: alias for host, alias in hosts.items() if host not in disabled}


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def log(message):
    print(datetime.now(timezone.utc).isoformat(timespec="seconds"), message, flush=True)


def remote(spec, host, job, action, *args, timeout=40, output=None, check_pending=None):
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=yes"]
    if spec["ssh_config"]:
        ssh += ["-F", spec["ssh_config"]]
    root = spec["host_workspace"]
    command = shlex.join(["bash", f"{root}/{SCRIPTS_REL}/a5_task_host.sh", action, root, job, *map(str, args)])
    argv = [*ssh, spec["hosts"][host], command]
    options = {"stdout": subprocess.PIPE, "stderr": output or subprocess.PIPE, "text": True}
    if check_pending is None:
        return subprocess.run(argv, timeout=timeout, **options)
    deadline = time.monotonic() + timeout
    with subprocess.Popen(argv, **options) as process:
        try:
            while time.monotonic() < deadline:
                check_pending()
                try:
                    stdout, stderr = process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    continue
                return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
            raise subprocess.TimeoutExpired(argv, timeout)
        finally:
            if process.poll() is None:
                process.kill()


def checked(process):
    if process.returncode:
        raise RuntimeError((process.stderr or "").strip().split("\n")[-1] or f"exit {process.returncode}")
    return process.stdout.strip()


def probe(spec, host, job):
    try:
        raw = checked(remote(spec, host, job, "probe"))
        pools = {}
        for line in raw.splitlines():
            card, model = line.split()
            if spec.get("model") in (None, model):
                pools.setdefault(model, []).append(int(card))
        return host, pools, None
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return host, None, str(exc)


def discover(task, spec):
    results, errors = {}, {}
    for name, query in (
        ("images", lambda: cann.image_candidates(base_os=spec.get("base_os", cann.BASE_SYSTEMS[0]))),
        ("weekly", cann.latest_weekly),
    ):
        try:
            results[name] = query()
        except (OSError, ValueError, KeyError) as exc:
            errors[name] = str(exc)
    write(task / "discovery.json", {**results, "errors": errors})
    if "runtime" in spec:
        return [spec["runtime"]]
    if errors:
        raise SourceUnavailable(f"CANN source discovery: {errors}")
    weekly = results["weekly"]
    series = weekly["version"].split("~")[0].rsplit(".", 1)[0] + "."
    same_series = [image for image in results["images"] if image["tag"].startswith(series)]
    candidates = [{**image, "weekly": weekly} for image in same_series or results["images"][:1]]
    return candidates + results["images"]


def prepare(task, spec, host, candidate, index):
    def check_pending():
        if (task / "cancel").exists() or time.time() >= spec["deadline"]:
            raise InterruptedError("task cancelled or queue deadline reached")

    prepare_log = task / "prepare.log"
    with prepare_log.open("a") as output:
        output.write(f"\n{host} {candidate.get('reference', candidate.get('image_id'))}\n")
        output.flush()
        if "image_id" in candidate or "explicit" in candidate:
            reference = candidate.get("explicit") or candidate["image_id"]
            result = checked(remote(spec, host, task.name, "image", reference, candidate.get("weekly_sysroot", ""),
                                    timeout=1800,
                                    output=output, check_pending=check_pending))
            image, platform = result.split()
            if platform != "linux/arm64" or (candidate.get("image_id") and image != candidate["image_id"]):
                raise ValueError("pinned image ID or platform did not match")
            return {**candidate, "image_id": image}
        context, checksums = cann.prepare_context(task, candidate, spec["with_nnal"], check_pending)
        inputs = {
            "requirements_sha256": spec["requirements_sha256"],
            "wheel_sha256": spec["wheel_sha256"], "base": candidate["reference"],
            "dockerfile_sha256": cann.sha256(SCRIPTS / "a5_task.Dockerfile"),
        }
        cache_key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        weekly_key = ""
        if checksums:
            weekly_inputs = {
                "packages": checksums, "base": candidate["reference"],
                "installer": cann.sha256(SCRIPTS / "a5_task_install_weekly.sh"),
            }
            weekly_key = hashlib.sha256(json.dumps(weekly_inputs, sort_keys=True).encode()).hexdigest()
        build_id = f"{index}-{uuid.uuid4().hex[:8]}"
        build = remote(spec, host, task.name, "build", candidate["reference"], weekly_key, build_id,
                       f"ljb-a5-runtime:{cache_key}", context.name,
                       timeout=7200, output=output, check_pending=check_pending)
        if build.returncode:
            raise RuntimeError(f"Docker build exited {build.returncode}; see {prepare_log}")
        result = build.stdout.strip()
        if not cann.DIGEST.fullmatch(result):
            raise ValueError(f"unexpected Docker image ID: {result}")
        return {**candidate, "image_id": result, "package_sha256": checksums,
                "weekly_sysroot": weekly_key,
                "requirements_sha256": spec["requirements_sha256"],
                "wheel_sha256": spec["wheel_sha256"]}


def set_state(task, state, phase, **fields):
    state.update(phase=phase, **fields)
    write(task / "status.json", state)


def monitor(task, spec, state):
    attempt = state["attempt"]
    run = task / attempt["name"]
    host = attempt["host"]
    cancel = task / "cancel"
    while True:
        try:
            status = checked(remote(spec, host, task.name, "inspect"))
            if status == "missing":
                if (run / "start").exists():
                    raise RuntimeError("task container disappeared after release; outcome unknown")
                (run / "abandon").touch()
                status = checked(remote(spec, host, task.name, "inspect"))
                if status == "missing":
                    return "missing"
            if cancel.exists() and status.split()[0] not in {"exited", "dead", "created"}:
                checked(remote(spec, host, task.name, "stop", timeout=55))
                continue
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            if "outcome unknown" in str(exc):
                raise
            set_state(task, state, "reconnecting", reason=str(exc))
            time.sleep(10)
            continue
        phase, code, image = status.split()
        if image != attempt["runtime"]["image_id"]:
            raise RuntimeError("task container image does not match the recorded image")
        if phase in {"exited", "dead", "created"}:
            if cancel.exists():
                set_state(task, state, "cancelled", exit_code=int(code), reason="cancel requested")
            elif (run / "workload.started").exists():
                set_state(task, state, "succeeded" if code == "0" else "failed", exit_code=int(code), reason=None)
            elif (run / "start").exists():
                raise RuntimeError("container exited after release before workload start was confirmed")
            else:
                checked(remote(spec, host, task.name, "remove"))
                if (run / "validation-timeout").exists():
                    return (run / "validation-timeout").read_text().strip()
                return f"compatibility check exited {code}; see {run / 'workload.log'}"
            try:
                checked(remote(spec, host, task.name, "remove"))
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                log(f"cleanup {task.name}: {exc}")
            return "terminal"
        if (run / "ready").exists() and not cancel.exists() and not (run / "start").exists():
            write(task / "runtime-lock.json", {
                **attempt["runtime"], "host": host, "python": spec["python"],
                "model": attempt.get("model"),
                "driver_sha256": (run / "driver.sha").read_text().strip(),
            })
            (run / "start").touch()
        next_phase = "running" if (run / "workload.started").exists() else "validating"
        if state["phase"] != next_phase:
            set_state(task, state, next_phase, reason=None)
        if next_phase == "validating" and not (run / "start").exists():
            if (run / "device-check.started").exists() and attempt.get("validation_stage") != "device":
                attempt["validation_stage"] = "device"
                attempt["validation_deadline"] = time.time() + DEVICE_CHECK_SECONDS
                set_state(task, state, next_phase, reason=None)
            if time.time() > attempt["validation_deadline"]:
                stage = attempt.get("validation_stage", "environment")
                (run / "validation-timeout").write_text(f"{stage} validation timed out; see {run / 'workload.log'}\n")
                checked(remote(spec, host, task.name, "stop", timeout=55))
        time.sleep(3)


def dispatch(task, spec, state):
    candidates_path = task / "candidates.json"
    if not candidates_path.exists() and not (task / "cancel").exists():
        set_state(task, state, "discovering", reason=None)
        write(candidates_path, discover(task, spec))
    candidates = read(candidates_path) if candidates_path.exists() else []
    rejected = state.setdefault("rejected", {})
    prepared = state.setdefault("prepared", {})
    if state.get("attempt"):
        attempt = state["attempt"]
        outcome = monitor(task, spec, state)
        if outcome == "terminal":
            return
        if outcome != "missing":
            rejected[attempt["key"]] = outcome
        set_state(task, state, "queued", attempt=None, reason=outcome)

    while True:
        if (task / "cancel").exists():
            set_state(task, state, "cancelled", reason="cancel requested")
            return
        if time.time() >= spec["deadline"]:
            set_state(task, state, "queue_timeout", reason="no compatible reservation before deadline")
            return
        hosts = list(enabled_hosts(spec["hosts"]))
        if not hosts:
            set_state(task, state, "queued", resources={}, reason="all requested hosts temporarily disabled")
            time.sleep(4)
            continue
        random.shuffle(hosts)
        with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
            snapshots = list(pool.map(lambda host: probe(spec, host, task.name), hosts))
        resources = {host: free if error is None else {"error": error} for host, free, error in snapshots}
        set_state(task, state, "queued", resources=resources, reason=f"waiting for {spec['cards']} cards")
        if all(f"{host}/{index}" in rejected for host in hosts for index in range(len(candidates))):
            set_state(task, state, "failed", reason="all candidate environments rejected")
            return
        available = {
            host: next(((model, ids) for model, ids in pools.items() if len(ids) >= spec["cards"]), None)
            for host, pools, error in snapshots if error is None
        }
        has_free_host = any(available.values())
        if not has_free_host and any(key not in rejected for key in prepared):
            time.sleep(4)
            continue
        for index, candidate in enumerate(candidates):
            for host, selected in available.items():
                if (has_free_host and selected is None) or (task / "cancel").exists():
                    continue
                key = f"{host}/{index}"
                if key in rejected:
                    continue
                if key not in prepared:
                    set_state(task, state, "preparing", reason=f"{host} candidate {index + 1}",
                              prepare_log=str(task / "prepare.log"))
                    try:
                        prepared[key] = prepare(task, spec, host, candidate, index)
                    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        rejected[key] = str(exc)
                        set_state(task, state, "queued", reason=f"{key}: {exc}")
                        continue
                    set_state(task, state, "queued", reason=f"image prepared on {host}")
                if not has_free_host:
                    break
                if (task / "cancel").exists() or time.time() >= spec["deadline"]:
                    break
                name = "attempt-" + uuid.uuid4().hex[:8]
                run = task / name
                run.mkdir()
                if prepared[key].get("weekly"):
                    (run / "weekly").write_text(prepared[key]["weekly"]["version"])
                model, cards = selected
                ids = cards[:spec["cards"]]
                attempt = {"key": key, "host": host, "cards": ids, "model": model,
                           "name": name, "runtime": prepared[key],
                           "validation_stage": "environment",
                           "validation_deadline": time.time() + ENVIRONMENT_CHECK_SECONDS}
                set_state(task, state, "reserving", attempt=attempt, reason=None, log=str(run / "workload.log"))
                launch_exit = None
                try:
                    launched = remote(spec, host, task.name, "launch", prepared[key]["image_id"],
                                      ",".join(map(str, ids)), spec["port"], name, model,
                                      prepared[key].get("weekly_sysroot", ""))
                    launch_exit = launched.returncode
                    if launch_exit == 75:
                        set_state(task, state, "queued", attempt=None, reason="reservation changed before launch")
                        continue
                    if launch_exit:
                        log(f"{host} launch exit {launch_exit}: {launched.stderr.strip()}")
                except (OSError, subprocess.TimeoutExpired) as exc:
                    log(str(exc))
                outcome = monitor(task, spec, state)
                if outcome == "terminal":
                    return
                if outcome != "missing" or launch_exit not in (None, 0, 255):
                    rejected[key] = outcome if outcome != "missing" else f"Docker launch exited {launch_exit}"
                set_state(task, state, "queued", attempt=None, reason=outcome)
                break
            else:
                continue
            break
        time.sleep(4)


def worker(task):
    with (task / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        state = read(task / "status.json")
        if state["phase"] in TERMINAL:
            return
        try:
            dispatch(task, read(task / "spec.json"), state)
        except Exception as exc:
            log(f"{type(exc).__name__}: {exc}")
            if (task / "cancel").exists() and not state.get("attempt"):
                set_state(task, state, "cancelled", reason="cancel requested")
            else:
                phase = "needs_resume" if state.get("attempt") or isinstance(exc, SourceUnavailable) else "failed"
                set_state(task, state, phase, reason=str(exc))


def start_worker(task):
    with (task / "controller.log").open("ab") as log_file:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_worker", task.name],
            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def checkout(task, label, selected):
    path = Path(selected)
    path = (ROOT / path).resolve()
    relative = path.relative_to(ROOT)
    sha = checked(subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], text=True, capture_output=True))
    status = checked(subprocess.run(["git", "-C", str(path), "status", "--short", "--branch"], text=True, capture_output=True))
    (task / label).write_text(str(relative) + "\n")
    (task / f"{label}.sha").write_text(sha + "\n")
    (task / f"{label}.status").write_text(status + "\n")


def submit(args):
    hosts = enabled_hosts(read(SCRIPTS / "a5_task_hosts.json"))
    if not hosts:
        raise ValueError("all A5 hosts temporarily disabled")
    if args.host:
        hosts = {host: hosts[host] for host in args.host}
    task = TASKS / uuid.uuid4().hex[:12]
    task.mkdir(parents=True, mode=0o700)
    try:
        checkout(task, "titan", args.titan)
        checkout(task, "ascend", args.ascend)
        shutil.copyfile(args.command, task / "command.sh")
        spec = {
            "hosts": hosts, "host_workspace": args.host_workspace, "cards": args.cards,
            "port": args.port, "deadline": time.time() + args.wait_seconds,
            "with_nnal": args.with_nnal, "ssh_config": str(args.ssh_config.resolve()) if args.ssh_config else None,
            "python": args.python or "/opt/venv/bin/python", "model": args.model, "base_os": args.base_os,
        }
        if args.runtime_lock:
            spec["runtime"] = read(args.runtime_lock)
            if not cann.DIGEST.fullmatch(spec["runtime"].get("image_id", "")):
                raise ValueError("runtime lock must contain a Docker image ID")
            spec["python"] = spec["runtime"].get("python", spec["python"])
            locked_model = spec["runtime"].get("model")
            if locked_model:
                if args.model and args.model != locked_model:
                    raise ValueError("--model differs from runtime lock")
                spec["model"] = locked_model
            driver = spec["runtime"].get("driver_sha256")
            if driver:
                (task / "required-driver.sha").write_text(driver + "\n")
        elif args.image:
            if not (cann.DIGEST.fullmatch(args.image) or re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}", args.image)):
                raise ValueError("--image expects an immutable digest or image ID")
            spec["runtime"] = {"explicit": args.image}
        else:
            shutil.copyfile(args.requirements, task / "requirements.txt")
            spec["requirements_sha256"] = cann.sha256(task / "requirements.txt")
            wheel_dir = task / "wheels"
            wheel_dir.mkdir(parents=True)
            wheels = {}
            for wheel in args.wheel:
                if not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl", wheel.name) or wheel.name in wheels:
                    raise ValueError(f"invalid or duplicate wheel: {wheel.name}")
                destination = wheel_dir / wheel.name
                shutil.copyfile(wheel, destination)
                wheels[wheel.name] = cann.sha256(destination)
            spec["wheel_sha256"] = wheels
            (wheel_dir / "SHA256SUMS").write_text("".join(
                f"{digest}  {name}\n" for name, digest in wheels.items()
            ))
        (task / "python").write_text(spec["python"] + "\n")
        write(task / "spec.json", spec)
        write(task / "status.json", {"job": task.name, "phase": "submitted", "reason": None})
    except Exception:
        shutil.rmtree(task)
        raise
    start_worker(task)
    print(task.name)


def status(task, details):
    state = read(task / "status.json")
    if state["phase"] not in TERMINAL:
        with (task / "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                state["worker_active"] = True
            else:
                state["worker_active"] = False
    if not details:
        state = {key: value for key, value in state.items() if key in {
            "job", "phase", "reason", "exit_code", "resources", "log", "prepare_log", "worker_active",
        }}
        if state["phase"] in TERMINAL:
            state.pop("resources", None)
        lock = task / "runtime-lock.json"
        if lock.exists():
            state["runtime_lock"] = str(lock)
    print(json.dumps(state, ensure_ascii=False))


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    new = modes.add_parser("submit", help="submit a background A5 task and return its ID")
    new.add_argument("--command", type=Path, required=True, help="shell script to execute in the task container")
    new.add_argument("--cards", type=int, required=True, choices=range(1, 9))
    new.add_argument("--model", choices=MODELS, help="require a specific Ascend 950 model")
    new.add_argument("--base-os", choices=cann.BASE_SYSTEMS, default=cann.BASE_SYSTEMS[0],
                     help="distribution for automatically discovered CANN images")
    new.add_argument("--titan", default="torchtitan")
    new.add_argument("--ascend", default="torchtitan-ascend")
    new.add_argument("--host", action="append", choices=enabled_hosts(read(SCRIPTS / "a5_task_hosts.json")))
    new.add_argument("--host-workspace", default="/mnt/share/l00913161/projects/torchtitan-ascend-dev")
    new.add_argument("--ssh-config", type=Path)
    new.add_argument("--port", type=int, default=0, help="optional host rendezvous port")
    new.add_argument("--wait-seconds", type=int, default=3600)
    new.add_argument("--python", help="interpreter for a pinned runtime")
    new.add_argument("--wheel", type=Path, action="append", default=[], help="local wheel for automatic builds")
    new.add_argument("--with-nnal", action="store_true", help="include Weekly NNAL in automatic builds")
    runtime = new.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--requirements", type=Path, help="pip requirements for automatic CANN image builds")
    runtime.add_argument("--runtime-lock", type=Path, help="reuse the exact image from a previous task")
    runtime.add_argument("--image", help="existing immutable image digest or local Docker image ID")
    for name in ("status", "resume", "cancel", "_worker"):
        command = modes.add_parser(name)
        command.add_argument("job")
        if name == "status":
            command.add_argument("--details", action="store_true")
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        if args.mode == "submit":
            if args.wait_seconds <= 0 or not 0 <= args.port <= 65535:
                cli.error("--wait-seconds must be positive; --port must be in 0..65535")
            if args.python and (not args.image or not Path(args.python).is_absolute()):
                cli.error("--python requires --image and an absolute interpreter path")
            if args.wheel and not args.requirements:
                cli.error("--wheel requires --requirements")
            if args.with_nnal and not args.requirements:
                cli.error("--with-nnal requires --requirements")
            submit(args)
            return
        if not JOB_ID.fullmatch(args.job):
            cli.error("invalid task ID")
        task = TASKS / args.job
        if args.mode == "_worker":
            worker(task)
        elif args.mode == "status":
            status(task, args.details)
        else:
            if read(task / "status.json")["phase"] not in TERMINAL:
                if args.mode == "cancel":
                    (task / "cancel").touch()
                start_worker(task)
            status(task, False)
    except (OSError, ValueError, RuntimeError) as exc:
        cli.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
