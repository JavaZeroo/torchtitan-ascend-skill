# 星港镜像与客户端配置

普通开发作业无需登记镜像、仓库或发布者。ST 批次仍由 ST 平台登记和验收。先在[客户端](../SKILL.md#普通作业)执行 `resources`，核对本机默认镜像和可用节点。

| 镜像来源 | 提交参数示例 | 调度行为 |
|---|---|---|
| 本机配置的默认镜像 | 省略 `--image` | 直接命令使用配置的入口，自备脚本自行初始化环境 |
| 公网或内网仓库 | `--image registry.example/team/titan:dev` | 解析标签，优先复用缓存，缺少时按摘要拉取 |
| 固定仓库版本 | `--image registry.example/team/titan@sha256:…` | 使用指定的完整仓库摘要 |
| 节点本地镜像 | `--image titan:dev --image-node node1` | 只在指定节点解析和运行，也支持完整的 `sha256:…` 镜像 ID |

显式传 `--image` 会同时替换默认镜像、节点和命令入口。仓库引用要写明仓库地址、路径和标签或摘要。下载依赖节点网络与仓库权限。节点本地镜像在该机忙时排队，找不到时报告阻塞，不查找外网同名标签。跨机复用可将镜像发布到节点能访问的仓库。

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
  "default_image": {
    "image": "titan:dev",
    "image_node": "node1",
    "entrypoint": ["/bin/bash", "/opt/torchtitan-ascend/ci/entrypoint.sh"]
  }
}
```

`input_root` 和 `output_root` 分别指向开发环境可访问的共享输入、输出根下的 `agent` 子目录。未配置 `owner` 或 `default_image` 时，提交需显式给出 `--owner` 或 `--image`。仓库镜像省略 `image_node`，直接执行程序的镜像可省略 `entrypoint`。
