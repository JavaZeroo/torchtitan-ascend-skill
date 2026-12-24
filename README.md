# torchtitan-ascend-skill

用于 TorchTitan-Ascend 日常研发、PR 检视、GitCode MR 协作、A5 NPU 真机任务调度、精度对齐与性能分析的 Agent Skills 集合。

## 目录与技能列表

| 技能 | 路径 | 职责 |
| --- | --- | --- |
| `pr-review` | `pr-review/` | 评审或复审 TorchTitan-Ascend 的 GitCode PR、本地分支和 RFC，查询 GitCode Actions 日志证据并起草行级检视意见 |
| `gitcode-mr` | `gitcode-mr/` | 准备、更新或检查 TorchTitan-Ascend 的 GitCode MR，处理合入冲突、回填验证证据、触发或跟进 `compile` |
| `a5-task-launch` | [a5-task-launch/](a5-task-launch/SKILL.md) | 通过星港查询节点镜像、发布和跟踪所有 A5 NPU 任务，支持命令、Git 检出与自备脚本 |
| `precision-alignment` | `precision-alignment/` | 对齐算子或训练数值，包括改动前后和 GPU/NPU 对照，定位首个输出、梯度或 loss 差异 |
| `npu-ab-run` | `npu-ab-run/` | 设计和测量 A5 训练性能与显存 A/B，并核算整网 MFU |
| `npu-profiling` | `npu-profiling/` | 分析 Ascend profiler 导出或 msprof DB，定位慢步、等待和跨 rank 偏差 |

## 工作区挂载方式

在 A5 开发工作区中，本仓库直接检出或挂载于 `.agents/skills/`：

- 各个 Agent 客户端（Antigravity、Codex、Kimi）直接从工作区 `.agents/skills/<skill-name>/SKILL.md` 加载对应技能。
- 工作区脚本与文档按约定相对路径调用本仓库工具，例如 `scripts/env.sh` 软链指向 `.agents/skills/a5-task-launch/scripts/env.sh`。

## NPU 任务入口

建议在工作区的 `AGENTS.md` 中写明以下约定。

> 纯 CPU 任务在本地完成。所有需要 NPU 的任务必须通过星港提交，遵循 `.agents/skills/a5-task-launch/SKILL.md`。禁止自行 SSH 探卡或启动任务，不手动起容器。无权限或任务不受支持时报告具体原因。

使用前完成[本机配置](a5-task-launch/references/images.md#配置文件)。在工作区根目录执行 `python3 -B .agents/skills/a5-task-launch/scripts/a5_job.py resources` 查看容量与各节点默认镜像，换用 `images` 可查本地镜像清单。日常开发省略镜像参数，由星港按空闲资源选机。

## 单元测试

在仓库根目录执行以下命令验证内置脚本与测试：

```bash
python3 -m unittest discover -s pr-review/tests -v
python3 -m unittest discover -s a5-task-launch/tests -v
```
