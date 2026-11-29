# Ascend profiler DB 手工查询

按采集目录和元数据定位对应的 `ascend_pytorch_profiler*.db`。以只读模式打开，执行查询前核对表名、字段和时间戳类型。

```python
import sqlite3
from pathlib import Path

path = Path("/path/to/ascend_pytorch_profiler_0.db").resolve()
connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
print(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
```

## 定位 step 与 API 耗时

`PYTORCH_API.name` 对应 `STRING_IDS.id`，部分导出把 API 时间戳存为文本。筛选、排序和比较时先转成整数。将查询得到的窗口与 `STEP_TIME` 对账，再以 `:step_start`、`:step_end` 绑定后续查询。

```sql
SELECT s.value, MIN(CAST(p.startNs AS INTEGER)), MAX(CAST(p.endNs AS INTEGER))
FROM PYTORCH_API p JOIN STRING_IDS s ON s.id = p.name
WHERE s.value LIKE 'ProfilerStep#%'
GROUP BY s.id, s.value;

SELECT s.value, COUNT(*),
       SUM(CAST(p.endNs AS INTEGER) - CAST(p.startNs AS INTEGER)) / 1e6 AS ms
FROM PYTORCH_API p JOIN STRING_IDS s ON s.id = p.name
WHERE s.value LIKE :api_pattern
  AND CAST(p.startNs AS INTEGER) >= :step_start
  AND CAST(p.endNs AS INTEGER) <= :step_end
GROUP BY s.value ORDER BY ms DESC;
```

例如绑定 `:api_pattern` 为 `%optim_step%`。长 API 如 `aclrtSynchronizeStream` 可能覆盖已提交的设备计算，结合设备时间线拆分等待。

## HCCL Wait 与 Transit

用 `COMMUNICATION_OP` 中目标 collective 的 `opId`、`groupName` 和起止时间绑定参数。同一时间窗内可能有多个 collective。

```sql
SELECT s.value, COUNT(*),
       SUM(CAST(t.endNs AS INTEGER) - CAST(t.startNs AS INTEGER)) / 1e6 AS ms
FROM TASK t
JOIN COMMUNICATION_TASK_INFO c ON c.globalTaskId = t.globalTaskId
JOIN STRING_IDS s ON s.id = c.name
WHERE c.opId = :op_id AND c.groupName = :group_name
  AND CAST(t.startNs AS INTEGER) >= :op_start
  AND CAST(t.endNs AS INTEGER) <= :op_end
GROUP BY s.value ORDER BY ms DESC;
```

用导出中的等待和传输事件识别构成。用事件区间或区间并集算墙钟。

## 用 connectionId 配对融合核

先定位 `COMMUNICATION_OP` 中的目标，核对同一窗口里的 `TASK` 或 `COMPUTE_TASK_INFO`。融合 MC2 可能只有核内任务，独立 HCCL 集合通信还可能有 `Notify_Wait` 等附属任务。

```sql
SELECT s.value, o.connectionId, o.rankSize, (o.endNs - o.startNs) / 1e6 AS ms
FROM COMMUNICATION_OP o JOIN STRING_IDS s ON s.id = o.opName
WHERE CAST(o.startNs AS INTEGER) >= :step_start
  AND CAST(o.endNs AS INTEGER) <= :step_end
ORDER BY (o.endNs - o.startNs) DESC LIMIT 5;

SELECT taskType, COUNT(*), SUM(endNs - startNs) / 1e6 AS ms
FROM TASK
WHERE connectionId = :connection_id
  AND CAST(startNs AS INTEGER) >= :step_start
  AND CAST(endNs AS INTEGER) <= :step_end
GROUP BY taskType;
```

## 设备空闲与显存

按导出 schema 确认 `OVERLAP_ANALYSIS.type` 的空闲类型并绑定 `:free_type`。同一步内先裁剪窗口，再按类型做区间并集并与阶段表核对。以下查询找到与该步重叠的最长空闲段。

```sql
SELECT MAX(CAST(startNs AS INTEGER), :step_start) AS start_ns,
       MIN(CAST(endNs AS INTEGER), :step_end) AS end_ns
FROM OVERLAP_ANALYSIS
WHERE type = :free_type
  AND CAST(endNs AS INTEGER) > :step_start
  AND CAST(startNs AS INTEGER) < :step_end
ORDER BY (end_ns - start_ns) DESC LIMIT 10;
```

显存表中的数值为字节。以下是全采集峰值。若只报某步或稳定窗口，按实际显存表的时间列筛选。

```sql
SELECT MAX(totalAllocated), MAX(totalReserved), MAX(totalActive) FROM MEMORY_RECORD;
```

缺表时在训练日志中定位 `max_memory_allocated`、`max_memory_reserved`，同时查分配重试的真实计数或累计值差量。

## 首任务时间与时钟

```sql
SELECT MIN(CAST(startNs AS INTEGER)) FROM TASK;
```

这是采集区间的首任务。跨节点比较前校准时钟，换算时核对当前导出使用的计数基点、频率和时间偏移。
