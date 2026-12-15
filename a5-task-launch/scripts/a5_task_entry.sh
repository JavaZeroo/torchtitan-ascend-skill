#!/usr/bin/env bash
set -eo pipefail

workspace=$PWD
# Single-workspace mounts do not include the shared volume's compatibility link.
if [[ $workspace == /data/l00913161/* && ! -e /data/ljb && ! -L /data/ljb ]]; then
    ln -s l00913161 /data/ljb
fi
export A5_TASK_DIR="$workspace/artifacts/a5-tasks/$1"
attempt="$A5_TASK_DIR/$2"
set --
exec >>"$attempt/workload.log" 2>&1
export AGENT_PY TORCH_DEVICE_BACKEND_AUTOLOAD=0 PYTHONDONTWRITEBYTECODE=1
AGENT_PY=$(cat "$A5_TASK_DIR/python")
export AGENT_REPO_TITAN="$workspace/$(cat "$A5_TASK_DIR/titan")"
export AGENT_REPO_ASCEND="$workspace/$(cat "$A5_TASK_DIR/ascend")"
export UV_CACHE_DIR="$A5_TASK_DIR/cache/uv" TRITON_CACHE_DIR="$A5_TASK_DIR/cache/triton"
export TORCH_EXTENSIONS_DIR="$A5_TASK_DIR/cache/torch-extensions"
if [[ $A5_MASTER_PORT != 0 ]]; then export MASTER_PORT="$A5_MASTER_PORT"; fi

if [[ -s $attempt/weekly ]]; then
    source /opt/cann-weekly/cann/set_env.sh
    export AGENT_NO_CANN=1 A5_WEEKLY=1
else
    unset AGENT_NO_CANN A5_WEEKLY
    if [[ ! -r /usr/local/Ascend/ascend-toolkit/set_env.sh && -r /usr/local/Ascend/cann/set_env.sh ]]; then
        source /usr/local/Ascend/cann/set_env.sh
        export AGENT_NO_CANN=1
    fi
fi
export LD_LIBRARY_PATH="/usr/local/Ascend/driver/lib64:/usr/local/dcmi:${LD_LIBRARY_PATH:-}"
env_script="$(dirname -- "${BASH_SOURCE[0]}")/env.sh"
source "$env_script"
git -C "$AGENT_REPO_TITAN" rev-parse HEAD | diff - "$A5_TASK_DIR/titan.sha"
git -C "$AGENT_REPO_ASCEND" rev-parse HEAD | diff - "$A5_TASK_DIR/ascend.sha"
bash "$env_script" --versions >"$attempt/versions.log"
sha256sum /usr/local/Ascend/driver/version.info | cut -d ' ' -f 1 >"$attempt/driver.sha"
if [[ -s $A5_TASK_DIR/required-driver.sha ]]; then
    diff "$A5_TASK_DIR/required-driver.sha" "$attempt/driver.sha"
fi

touch "$attempt/device-check.started"
"$AGENT_PY" -u - <<'PY' >>"$attempt/versions.log"
import importlib.util
import os
from pathlib import Path
import torch
import torch_npu

for name, key in (("torchtitan", "AGENT_REPO_TITAN"), ("torchtitan_ascend", "AGENT_REPO_ASCEND")):
    spec = importlib.util.find_spec(name)
    if not spec or not spec.origin or not Path(spec.origin).resolve().is_relative_to(Path(os.environ[key]).resolve()):
        raise RuntimeError(f"unexpected source for {name}: {spec}")
    print(name, spec.origin)
print("torch", torch.__version__, torch.__file__)
print("torch_npu", torch_npu.__version__, torch_npu.__file__)
expected = len(os.environ["ASCEND_RT_VISIBLE_DEVICES"].split(","))
if torch.npu.device_count() != expected:
    raise RuntimeError("visible NPU count does not match reservation")
for device in range(expected):
    value = torch.ones(1, device=f"npu:{device}").add(1).item()
    if value != 2:
        raise RuntimeError(f"NPU compatibility check returned {value}")
runtime = [
    line.split()[-1] for line in Path("/proc/self/maps").read_text().splitlines()
    if "/libascendcl.so" in line or "/libruntime.so" in line
]
print("CANN runtime", sorted(set(runtime)))
if os.environ.get("A5_WEEKLY") and (not runtime or any(not p.startswith("/opt/cann-weekly/") for p in runtime)):
    raise RuntimeError("Weekly CANN runtime was not used exclusively")
PY

touch "$attempt/ready"
# The controller persists the image lock before releasing the workload.
until [[ -e $attempt/start ]]; do
    if [[ -e $A5_TASK_DIR/cancel ]]; then exit 130; fi
    sleep 1
done
touch "$attempt/workload.started"
if [[ -e $A5_TASK_DIR/cancel ]]; then exit 130; fi
exec bash "$A5_TASK_DIR/command.sh"
