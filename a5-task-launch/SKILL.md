---
name: a5-task-launch
description: 提交或恢复 A5 真机任务，包括四节点等卡、CANN 镜像与 Weekly 更新、任务容器准备和版本锁定。
---

# 启动 A5 任务

从外层工作区调用 [启动器](scripts/a5_task_launch.py)。提交后用任务 ID 查询状态和日志。选用例、性能测量和精度判定按对应专项技能与受测仓规则执行。

```bash
python3 .agents/skills/a5-task-launch/scripts/a5_task_launch.py submit --cards 1 --command run.sh --requirements requirements.txt
python3 .agents/skills/a5-task-launch/scripts/a5_task_launch.py status TASK_ID
```

- `run.sh` 从容器内的工作区根目录执行，用 `"$AGENT_PY"` 和 `$A5_TASK_DIR`。源码默认使用两仓主检出，按需传 `--titan`、`--ascend`、`--model` 和实际通信 `--port`。Python 依赖用自包含的 pip requirements 指定，本地制品可重复传 `--wheel`。用 `--base-os` 指定官方 ARM64 镜像的发行版。
- 当前启用的单机候选不分先后。临时停排按 [禁用列表](scripts/a5_task_disabled_hosts.txt) 中的 IP 生效，恢复时移除对应行。A/B 把两轮放在同一作业内，分开写日志；分开提交或复现时传 `--runtime-lock <原任务的 runtime-lock.json>`。已有固定镜像可传 `--image <镜像摘要或本机 ID>`。
- 用 `status TASK_ID --details` 查拒绝原因，控制进程中断后用 `resume TASK_ID` 续查同一任务。用 `cancel TASK_ID` 取消任务。检查 [环境入口](../../../ENVIRONMENT.md#镜像与任务容器)了解镜像更新来源与保留记录。
