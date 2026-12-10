#!/usr/bin/env bash
# A5 开发环境一键装载。可 source，也可直接执行（直接执行只打印，不改外层 shell）。
#
# 用法：
#   source .agents/skills/a5-task-launch/scripts/env.sh                 # 装载环境并打印自检信息
#   source .agents/skills/a5-task-launch/scripts/env.sh --quiet         # 只装载不打印
#   bash .agents/skills/a5-task-launch/scripts/env.sh                   # 只打印（子进程内装载，本 shell 不受影响）
#   bash .agents/skills/a5-task-launch/scripts/env.sh --npu-status      # 仅查询，输出空闲数/总数
#   AGENT_PY=/opt/venv/bin/python bash .agents/skills/a5-task-launch/scripts/env.sh --versions  # 记录任务容器版本
#
# 可覆盖变量（导出后生效）：
#   AGENT_WS=...            工作区根，默认由脚本所在目录的所在工作区推出
#   AGENT_REPO_TITAN=...    上游受测检出，默认 $AGENT_WS/torchtitan
#   AGENT_REPO_ASCEND=...   Ascend 受测检出，默认 $AGENT_WS/torchtitan-ascend
#   AGENT_PY=...            解释器，默认 $AGENT_WS/.venv-k31/bin/python
#   AGENT_QUIET=1           同 --quiet
#   AGENT_AUTOLOAD=1        导出 TORCH_DEVICE_BACKEND_AUTOLOAD=1，其他值保留调用方环境
#   AGENT_NO_CANN=1         跳过 source CANN set_env.sh
#
# 事实来源：ENVIRONMENT.md。
# 本脚本不启动训练、不占卡、不写仓库文件。

# 不要 set -e / set -u：被 source 时不能改变调用方的 shell 选项。

_agent_env_root() {
  local src
  src="$(readlink -f -- "${BASH_SOURCE[0]:-$0}")" || return 1
  local dir
  dir="$(cd -- "$(dirname -- "$src")" >/dev/null 2>&1 && pwd -P)" || return 1
  ( cd -- "$dir/../../../.." >/dev/null 2>&1 && pwd -P )
}

_agent_env_npu_idle() {
  if ! command -v npu-smi >/dev/null 2>&1; then
    printf '[env.sh] npu-smi 不可用\n' >&2
    return 1
  fi
  local report
  report="$(npu-smi info)" || return 1
  awk -F'|' '
    NF>=5 {
      a=$2; b=$3; gsub(/[ \t]/,"",a); gsub(/[ \t]/,"",b);
      if (a ~ /^[0-9]+$/ && b ~ /Ascend/) device[a]=1;
      if ($0 ~ /Process id/ || $0 ~ /No running processes found/) process_table=1;
      if (a ~ /^[0-9]+$/ && b ~ /^[0-9]+$/) busy[a]=1;
    }
    END {
      if (!process_table || length(device) == 0) exit 1;
      for (a in device) if (!(a in busy)) idle++;
      printf "%d/%d\n", idle, length(device);
    }' <<< "$report" || {
      printf '[env.sh] 无法解析 NPU 设备或进程表\n' >&2
      return 1
    }
}

_agent_env_versions() {
  if [ -z "${AGENT_PY:-}" ] || [ ! -x "$AGENT_PY" ]; then
    printf '[env.sh] --versions 需要 AGENT_PY 指向实际使用的可执行解释器\n' >&2
    return 1
  fi

  local cann_root="${ASCEND_HOME_PATH:-/usr/local/Ascend/ascend-toolkit/latest}"
  local label version_file
  printf 'CANN 路径: %s\n' "$(realpath -m -- "$cann_root")"
  for label in CANN driver; do
    case "$label" in
      CANN) version_file="$cann_root/share/info/runtime/version.info" ;;
      driver) version_file=/usr/local/Ascend/driver/version.info ;;
    esac
    if [ -r "$version_file" ]; then
      printf '%s (%s)\n' "$label" "$version_file"
      grep -E '^(Version|timestamp)=' "$version_file"
    else
      printf '%s 版本未读取: %s\n' "$label" "$version_file"
    fi
  done

  "$AGENT_PY" - <<'PY'
import sys
from importlib.metadata import PackageNotFoundError, distribution

print(f"Python {sys.version.split()[0]} ({sys.executable})")
for name in ("torch", "torch-npu", "torchvision", "fla-npu", "triton-ascend", "pytest"):
    try:
        installed = distribution(name)
    except PackageNotFoundError:
        print(f"{name}: <未安装>")
    else:
        print(f"{name}: {installed.version} ({installed.locate_file('')})")
PY
}

_agent_env_main() {
  local quiet=0 npu_status=0 versions=0
  local arg
  for arg in "$@"; do
    case "$arg" in
      -q|--quiet) quiet=1 ;;
      --npu-status) npu_status=1 ;;
      --versions) versions=1 ;;
      -h|--help)
        sed -n '2,/^# 事实来源/p' "${BASH_SOURCE[0]:-$0}" | sed '$d; s/^# \{0,1\}//'
        return 0 ;;
      *) printf '[env.sh] 未知参数: %s\n' "$arg" >&2 ;;
    esac
  done
  if [ "$npu_status" = "1" ]; then
    _agent_env_npu_idle
    return $?
  fi
  if [ "$versions" = "1" ]; then
    _agent_env_versions
    return $?
  fi
  if [ "${AGENT_QUIET:-0}" = "1" ]; then quiet=1; fi

  local root
  root="${AGENT_WS:-$(_agent_env_root)}"
  if [ -z "$root" ] || ! root="$(cd -- "$root" 2>/dev/null && pwd -P)"; then
    printf '[env.sh] 找不到工作区根，请显式 export AGENT_WS=<路径>\n' >&2
    return 1
  fi
  local titan="${AGENT_REPO_TITAN:-$root/torchtitan}"
  local ascend="${AGENT_REPO_ASCEND:-$root/torchtitan-ascend}"
  if ! titan="$(cd -- "$titan" 2>/dev/null && pwd -P)" ||
     ! ascend="$(cd -- "$ascend" 2>/dev/null && pwd -P)"; then
    printf '[env.sh] 找不到源码目录，请核对 AGENT_REPO_TITAN 和 AGENT_REPO_ASCEND\n' >&2
    return 1
  fi
  local py="${AGENT_PY:-$root/.venv-k31/bin/python}"
  if [ ! -f "$py" ] || [ ! -x "$py" ]; then
    if [ -n "${AGENT_PY:-}" ]; then
      printf '[env.sh] 指定解释器不可执行: %s\n' "$py" >&2
      return 1
    fi
    py="$(type -P python3 || type -P python)" || {
      printf '[env.sh] 找不到 Python 解释器\n' >&2
      return 1
    }
  fi
  case "$py" in
    /*) ;;
    *) py="$PWD/$py" ;;
  esac
  export AGENT_WS="$root"

  # 双仓源码：torchtitan（上游）+ torchtitan-ascend（本仓）。两者都要进 PYTHONPATH。
  export AGENT_REPO_TITAN="$titan"
  export AGENT_REPO_ASCEND="$ascend"
  export AGENT_PY="$py"

  # CANN set_env.sh 会把 CANN 的 python site-packages 塞进 PYTHONPATH、并设 LD_LIBRARY_PATH/PATH。
  # 只 source 一次；之后再 prepend 两个仓库路径，保证仓库代码优先。
  local cann_env=/usr/local/Ascend/ascend-toolkit/set_env.sh
  local cann_state=skip
  if [ "${AGENT_NO_CANN:-0}" = "1" ]; then
    cann_state=skipped
  elif [ -f "$cann_env" ]; then
    if [ "${AGENT_ENV_CANN_SOURCED:-0}" = "1" ]; then
      cann_state=already
    else
      # shellcheck disable=SC1090
      if ! . "$cann_env" >/dev/null 2>&1; then
        printf '[env.sh] CANN 装载失败: %s\n' "$cann_env" >&2
        return 1
      fi
      export AGENT_ENV_CANN_SOURCED=1
      cann_state=sourced
    fi
  else
    cann_state=missing
  fi

  local path entry
  local -a entries
  path="$AGENT_REPO_TITAN:$AGENT_REPO_ASCEND"
  IFS=: read -r -a entries <<< "${PYTHONPATH:-}"
  for entry in "${entries[@]}"; do
    # Drop the previous selection when re-sourcing with another worktree.
    case "$entry" in
      ""|"$AGENT_REPO_TITAN"|"$AGENT_REPO_ASCEND"|"${_AGENT_ENV_LAST_TITAN:-}"|"${_AGENT_ENV_LAST_ASCEND:-}") ;;
      *) path+=":$entry" ;;
    esac
  done
  export PYTHONPATH="$path"
  _AGENT_ENV_LAST_TITAN="$AGENT_REPO_TITAN"
  _AGENT_ENV_LAST_ASCEND="$AGENT_REPO_ASCEND"
  export PYTHONDONTWRITEBYTECODE="${PYTHONDONTWRITEBYTECODE:-1}"
  if [ "${AGENT_AUTOLOAD:-0}" = "1" ]; then
    export TORCH_DEVICE_BACKEND_AUTOLOAD=1
  fi
  # ASCEND_RT_VISIBLE_DEVICES 一律透传：本脚本不替用户选卡。

  if [ "$quiet" = "1" ]; then
    return 0
  fi

  local pyver='?'
  if [ -n "$py" ]; then
    pyver="$("$py" -c 'import sys; print(sys.version.split()[0])' 2>/dev/null)" || pyver='?'
  fi
  local container=no
  [ -e /.dockerenv ] && container=yes
  local head='-' titan_head='-' idle
  if command -v git >/dev/null 2>&1; then
    if [ -e "$AGENT_REPO_ASCEND/.git" ]; then
      head="$(git -C "$AGENT_REPO_ASCEND" rev-parse --short HEAD 2>/dev/null)" || head='-'
    fi
    if [ -e "$AGENT_REPO_TITAN/.git" ]; then
      titan_head="$(git -C "$AGENT_REPO_TITAN" rev-parse --short HEAD 2>/dev/null)" || titan_head='-'
    fi
  fi
  idle="$(_agent_env_npu_idle 2>/dev/null)" || idle='未知'

  printf '[A5 env]\n'
  printf '  host=%s container=%s workspace=%s\n' "$(hostname 2>/dev/null)" "$container" "$root"
  printf '  CANN=%s(%s)  ASCEND_HOME_PATH=%s\n' "$cann_state" "$cann_env" "${ASCEND_HOME_PATH:-<未设置>}"
  printf '  PYTHONPATH=%s\n' "${PYTHONPATH:-}"
  printf '  python=%s (%s)\n' "$py" "$pyver"
  printf '  torchtitan-ascend HEAD=%s\n' "$head"
  printf '  torchtitan HEAD=%s\n' "$titan_head"
  printf '  NPU 空闲卡=%s  ASCEND_RT_VISIBLE_DEVICES=%s\n' "$idle" "${ASCEND_RT_VISIBLE_DEVICES:-<未设置，全部可见>}"
  return 0
}

_agent_env_rc=0
_agent_env_main "$@" || _agent_env_rc=$?
if [ "${BASH_SOURCE[0]:-$0}" = "$0" ]; then
  exit "$_agent_env_rc"
else
  return "$_agent_env_rc"
fi
