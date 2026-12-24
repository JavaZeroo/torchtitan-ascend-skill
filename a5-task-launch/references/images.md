# 星港镜像与客户端配置

普通开发作业无需登记镜像、仓库或发布者。ST 批次由 ST 平台登记和验收。日常作业可直接按[客户端示例](../SKILL.md#普通作业)提交。

## 查询节点镜像

`resources` 返回节点名称、调度状态、可用资源及配置的 `default_image`。用 `images` 实时查询所有节点的 Docker 镜像，`--node` 和 `--search` 可以单用或组合。搜索匹配标签、仓库摘要或完整 ID 中的子串，忽略大小写。

```bash
client=.agents/skills/a5-task-launch/scripts/a5_job.py
python3 -B "$client" images
python3 -B "$client" images --node "$NODE" --search torchtitan-ascend
```

- 从 `nodes[]` 取 `name`，从对应的 `images[]` 取 `image_id`、`tags`、`digests`、`platform`、`size_bytes`、`is_default`。没有标签的镜像可按完整 ID 选用。用 `image_id` 指定本地镜像时，务必同时传该节点名。
- 节点有 `error` 表示查询失败。其他节点结果仍可用。没有报错的空数组表示没有匹配项。清单不预留资源，配置的默认镜像也可能已被移除，实际版本以作业记录为准。

## 选择镜像

| 镜像来源 | 提交参数示例 | 调度行为 |
|---|---|---|
| 星港自动选择 | 省略 `--image` 与 `--image-node` | 按空闲卡和端口选择有可用默认镜像的节点，直接命令使用配置的入口，自备脚本自行初始化环境 |
| 公网或内网仓库 | `--image registry.example/team/titan:dev` | 解析标签，优先复用缓存，缺少时按摘要拉取 |
| 固定仓库版本 | `--image registry.example/team/titan@sha256:…` | 使用指定的完整仓库摘要 |
| 节点本地镜像 | `--image titan:dev --image-node node1` | 只在指定节点解析和运行，也支持完整的 `sha256:…` 镜像 ID |

显式传 `--image` 时自行提供命令入口。仓库引用要写明仓库地址、路径和标签或摘要。下载依赖节点网络与仓库权限。节点本地镜像在该机忙时排队，找不到时报告阻塞，不查找外网同名标签。跨机复用可将镜像发布到节点能访问的仓库。

自动作业排队时 `image_lock.source` 为 `default`，选中后记录 `node` 与 `image_id`。首次启动前发生资源冲突时，星港会重新选机。任务已经执行后，重试沿用原节点和镜像 ID。对照试验需明确固定环境。

## 环境与复现

A5 任务镜像需支持 `linux/arm64`，提供 `/usr/bin/setpriv` 和 `/bin/bash`。训练还需匹配驱动、CANN 和目标算子。星港执行 `/bin/bash /inputs/code/run.sh`，输入只读，输出目录按每次尝试独立创建。

需要指定依赖版本时，可在自备脚本里执行以下步骤，再调用受测提交的容器入口。记录变更原因、命令、制品摘要、变更前后版本和实际加载路径。

```bash
python -m pip install --no-deps --no-index --target /output/deps /inputs/code/package.whl
export PYTHONPATH="/output/deps${PYTHONPATH:+:$PYTHONPATH}"
```

将示例中的文件名替换为随任务提供的真实 wheel 名。重试沿用锁定的镜像，重新执行脚本。仓库标签更新后需使用新请求 ID 取得新版本。

## 配置文件

客户端使用 Python 3.12 标准库，读取 `/opt/ljb-services/private/a5-scheduler.json`。部署人员在开发环境配置权限为 0600 的本机文件。令牌、私钥和本机配置不得进入共享盘、仓库、日志或任务快照。

```json
{
  "url": "https://starport.example",
  "ca_file": "/private/starport-ca.crt",
  "token": "<agent 服务令牌>",
  "input_root": "/shared/inputs/agent",
  "output_root": "/shared/outputs/agent",
  "owner": "alice",
  "default_entrypoint": ["/bin/bash", "/opt/torchtitan-ascend/ci/entrypoint.sh"]
}
```

`input_root` 和 `output_root` 分别指向开发环境可访问的共享输入、输出根下的 `agent` 子目录。未配置 `owner` 时提交需显式给出 `--owner`。各节点默认镜像由星港的 `hosts[].default_image` 管理。本机只为自动选机的直接命令设置通用的 `default_entrypoint`，无需环境初始化时可省略。旧客户端配置里的 `default_image` 必须移除。
