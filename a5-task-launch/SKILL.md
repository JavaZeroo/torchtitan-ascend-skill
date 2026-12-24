---
name: a5-task-launch
description: 通过星港查询节点镜像，自动选机或指定镜像，提交、查询、恢复和取消所有需要 A5 NPU 的日常开发任务，包括命令、调试、算子验证、训练、精度对齐、性能 A/B 和 Profiling。纯 CPU 任务在本地处理。
---

# 星港 NPU 任务

**所有需要 NPU 的任务都交给星港。** 不自行 SSH 探卡、启动或重跑，不调用旧启动器，不手动起容器或在开发容器用卡。纯 CPU 检查在本地完成。ST 批次由 ST 平台提交，见[批次说明](#st-批次)。

## 普通作业

日常任务省略 `--image` 和 `--image-node`。星港在分配卡和端口时，按空闲情况选择节点和该机的默认镜像。资源繁忙时等待原作业，无需自己选机或重复提交。

在工作区根目录使用[客户端](scripts/a5_job.py)。`resources` 查看心跳、空闲卡、端口及各节点的 `default_image`。需要固定版本或查找镜像时再用 `images`。

```bash
client=.agents/skills/a5-task-launch/scripts/a5_job.py
python3 -B "$client" resources
python3 -B "$client" images --search torchtitan-ascend
python3 -B "$client" images --node "$NODE"
```

将 `NODE` 设为返回的节点名。每个任务选一个稳定且唯一的 `REQUEST_ID`，记录受测版本和目标。以下命令使用本机配置的用户和入口，镜像由星港决定。短任务可加 `--wait` 等待结束。

```bash
python3 -B "$client" submit --request-id "$REQUEST_ID" --cards 1 --wait -- \
  python -c 'import torch; print(torch.arange(4, device="npu").sum().item())'
```

按任务选择一种输入方式。

- **直接执行命令。** 在 `--` 后填写程序及各参数。客户端逐项传参，在 `/inputs/code` 下执行，标准输出与错误写入 `/output/task.log`。需 shell 语法时显式使用 `bash -c`。
- **验证当前检出。** 在 `--` 前加 `--repo torchtitan --repo torchtitan-ascend`。可重复指定 Git 检出根目录，按目录名发布到 `/inputs/code/<目录名>` 并按指定顺序加入 `PYTHONPATH`。快照包含已跟踪的工作区修改和已暂存文件，省略未跟踪文件和 Git 元数据。仓内指向已跟踪文件的软链接展开为普通文件。检查 `/inputs/code/repositories.json`、返回的 `snapshot` 及实际加载路径。HEAD 不能单独证明工作区内容。
- **自备脚本或依赖。** 使用 `--source "$SOURCE"` 代替命令和 `--repo`。该目录必须包含 `run.sh`，不得有软链接、凭据或 Git 元数据。脚本自行调用受测入口，从只读的 `/inputs/code` 加载文件，向 `/output` 写日志和产物。

torchtitan-ascend 优先用受测提交的 `ci/Dockerfile.npu` 构建。显式选镜像时自行指定入口。使用查询结果中的本地镜像，传同一节点的 `--image-node "$NODE" --image "$IMAGE_ID"`。使用仓库镜像，只传 `--image` 和完整仓库引用。需要换包时可在任务内安装并记录版本。详见[镜像与配置](references/images.md)。不得覆盖星港分配的 `ASCEND_RT_VISIBLE_DEVICES` 和 `MASTER_PORT`。

## 查询和恢复

- 保存 `request_id`、`job_id` 和 `dashboard_url`。断线后用 `python3 -B "$client" request "$REQUEST_ID"` 找回。只有确认作业未创建时才按原规格和原请求 ID 重发。
- `python3 -B "$client" status "$JOB_ID"` 查看状态和阻塞原因，`python3 -B "$client" wait "$JOB_ID"` 等待终态。等待时作业号和状态写入标准错误，最终 JSON 写入标准输出。中断等待不会取消任务。
- 核实 `completed`、末次退出码 0、`image_lock`、`runtime_lock`、`output_path` 和实际结果。自动选机时核对 `image_lock.node` 和 `image_lock.image_id` 与末次尝试一致。跨节点默认镜像可不同，A/B 时固定同一节点和镜像 ID。取消自己的任务用 `python3 -B "$client" cancel "$JOB_ID"`，再确认终态。
- 入口不可用、无权限或需求不受支持时，停止派发并报告原因。不要借用管理或 ST 凭据。

## ST 批次

ST 平台按训练镜像登记规则建批，交给星港派发。按工作区 `ENVIRONMENT.md` 的 ST 入口查询、取消和验收，勿单独重试或重复提交批内作业。
