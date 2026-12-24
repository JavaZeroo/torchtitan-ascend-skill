---
name: npu-profiling
description: 分析 Ascend profiler 导出或 msprof DB，定位慢步、等待和跨 rank 偏差。
---

# NPU profiling 归因

## 先定位采集窗口

从外层工作区对单次采集运行只读摘要。输入可为采集根、单 rank 目录或 `ASCEND_PROFILER_OUTPUT/`。

```bash
python3 .agents/skills/npu-profiling/scripts/profile_summary.py "$RUN" --top 10
```

- 核对采集元数据 `profiler_info*.json` 中的 `with_stack`、`with_modules`、`record_shapes`、`profile_memory` 和 schedule。定位 Python 调用链时开栈做短采集，在目标 rank 和 step 的导出中验证调用点。原始采集缺少所需栈或 shape 时重采。需上卡重采时使用 [星港 NPU 任务技能](../a5-task-launch/SKILL.md)。正式步时另跑。
- 将含 `PROF_*/` 和采集元数据的目录复制到自有目录，再用匹配版本的 `torch_npu.profiler.analyse` 导出，按已安装版本核对 `export_type`。摘要脚本用 `--no-db` 跳过 SQLite 查询，用 `--json <文件>` 将输出写到自有目录。
- 摘要目前只装载 `profiler_info_0.json` 和带后缀的 `ascend_pytorch_profiler_*.db`。其他 rank 或无后缀采集直接核对元数据及对应 DB，按启动记录对应进程、rank 和 device。
- 对比前锁定版本、拓扑和实际 step，核对训练步号与导出 `Step` 的映射。摘要的阶段表可能取最长 step，算子累计与 DB 统计可能覆盖整次采集。做定量归因前，把各表切到同一窗口。

## 从整步预算到时间线

| 证据 | 判断 |
|---|---|
| `step_trace_time.csv` | `Stage = Computing + Communication(Not Overlapped) + Free`。已重叠通信包含在 `Computing` 中。用 `Communication = Overlapped + Communication(Not Overlapped)` 交叉核对。先确认字段和单位。 |
| `op_statistic.csv` 和 `kernel_details.csv` | 前者按 OP Type 聚合，后者按 Name 聚合。在计算核榜单排除 `Accelerator Core=COMMUNICATION`。通信核累计时长可和同窗口的通信统计粗略对账，数值受并发影响。 |
| `communication.json` 和通信事件 | 用 Wait 定位等待对端和上游计算，用 Transit 定位传输。结合各 rank 到达时刻、同一 collective 和未覆盖通信判断瓶颈。并发 task 的时长和用于看构成，墙钟用事件区间或并集。 |
| `OVERLAP_ANALYSIS` 和 API 时间线 | 按空闲段起点回查该步的 host API、设备任务和通信事件。对 D2H、同步、重计算分别核对直接耗时、等待已提交工作的时间及后继空闲。 |
| `MEMORY_RECORD` 和训练日志 | 分列 allocated、reserved、active 峰值。导出缺少显存表或重试计数时查日志或独立计数器。分配重试用窗口内实际次数或累计值差量。 |

跨 rank 比较同次采集的同一有效 step，报告覆盖范围、流水线角色和 `Stage` 最长的 rank。无共同步时保留单 rank 观察。比较首任务时间前先确认节点时钟已对齐。做跨跑次归因时，从阶段差值下钻，按角色、形状、dtype 和实际路径配对任务，汇总按设备区间去重，暴露通信与未覆盖通信区间取交集。

只有摘要无法定位具体 API、collective、融合核或空闲段时，查[手工 DB 查询](references/db-queries.md)。

## FSDP2 显存归因与图表

分析 FSDP2 性能问题时，检查显存分配、缓存回收和同步是否在关键路径。在独立诊断跑次对目标步骤采集各 rank 的 FSDPMemTracker 和 allocator 快照，正式性能计时沿用独立跑次。核对 tracker 对实际 FSDP2 版本、分组 hook 和多个优化器的覆盖。记录不兼容、未跟踪块和采集扰动。

- 在同一 rank、训练步和 allocator 峰值时点，以 storage 地址核对参数、梯度、优化器状态、激活与 workspace。将通信缓冲和仅见于 allocator 的分配单列，保存残差。tracker 自己的峰值与 allocator 的峰值分别报告。
- 追踪峰值附近大块张量的生产、最后一次反向消费及释放。用源码和分配栈验证依赖，记录可提前释放、可重算或可换出的条件。用同跑次时间线估算搬运窗口，实测收益另做 A/B。
- 交付峰值构成图和关键张量或阶段的生命周期图，展示 rank、步号、单位、采集口径并附数据。图中区分已采到的生命周期与候选释放或换出时点。

## 交付结论

- 给出步时、阶段占比、窗口和证据位置。报算子时分列 kernel 累计、重算、有效时间与整步占比，注明重叠处理。算子 MFU 需要有效 FLOPs、对应时间分母及设备峰值。
- 分清组件、单卡、多卡和整网的实测边界。根据时间线说明优化点是否在关键路径。整网收益以[同条件端到端 A/B](../../../docs/a5/ab-validation.md)为准，披露波动、退化、否决依据或待验证项。正确性修复独立验收。
