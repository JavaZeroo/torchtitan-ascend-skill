#!/usr/bin/env python3
"""profile_summary.py - Ascend profiling 目录的只读摘要（四张表）。

输入可以是以下任一层：
  <run>/                                   profiling 根（例如 .../runs/profiling/<case>）
  <run>/<combine|moonep-8k>/               分组目录
  <run>/.../rank3_1234_2026..._ascend_pt/  单 rank 目录
  <run>/.../ASCEND_PROFILER_OUTPUT/        已 analyse 的输出目录

输出：
  [0] 采集开关与数据完整性（profiler_info_0.json）
  [1] 阶段预算（step_trace_time.csv：计算 / 未覆盖通信 / 已覆盖通信 / 空闲）
  [2] 算子 Top-N（op_statistic.csv；kernel_details.csv 按 Name 聚合，排除 COMMUNICATION 核）
  [3] 通信三分 + communication.json 的 Wait/Transit
  [4] 设备空闲缺口 + 显存峰值（OVERLAP_ANALYSIS / MEMORY_RECORD）
  [5] 跨 rank 偏差（各 rank 的 step_trace_time.csv 按共同 Step 对齐）
  [6] db 关键查询（ascend_pytorch_profiler_0.db，只读 mode=ro）

约束：只读。除 --json 指定的路径外不写任何文件，不修改 profiling 目录。
"""

import argparse
import csv
import glob
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing


def read_csv(path):
    if not os.path.isfile(path):
        return []
    rows = []
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            rows.append({(k or "").strip(): (v or "").strip() for k, v in row.items()})
    return rows


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def ms(us):
    return us / 1000.0


def ms_ns(ns):
    """db 里的 startNs/endNs 是纳秒，CSV 里的 Time 是微秒，别混。"""
    return ns / 1e6


def rank_of(path):
    name = os.path.basename(os.path.normpath(path))
    if not name.startswith("rank"):
        return -1
    head = name[len("rank"):].split("_")[0]
    return int(head) if head.isdigit() else -1


def discover(root):
    root = os.path.abspath(root)
    if os.path.basename(root) == "ASCEND_PROFILER_OUTPUT":
        rank_dir = os.path.dirname(root)
        return [(rank_of(rank_dir), root, rank_dir)]
    found = {}
    for dirpath, dirnames, _ in os.walk(root):
        depth = dirpath[len(root):].count(os.sep)
        if depth > 5:
            dirnames[:] = []
            continue
        base = os.path.basename(dirpath)
        if base == "ASCEND_PROFILER_OUTPUT":
            dirnames[:] = []
            continue
        if "ASCEND_PROFILER_OUTPUT" in dirnames:
            found[dirpath] = (rank_of(dirpath), os.path.join(dirpath, "ASCEND_PROFILER_OUTPUT"), dirpath)
            dirnames[:] = [d for d in dirnames if d != "ASCEND_PROFILER_OUTPUT"]
        elif base.startswith("rank") and base.endswith("_ascend_pt"):
            found.setdefault(dirpath, (rank_of(dirpath), None, dirpath))
    return sorted(found.values(), key=lambda t: (t[0] if t[0] >= 0 else 10 ** 6, t[2]))


def find_db(out_dir):
    """db 文件名尾部的数字是 device id：rank0 是 _0.db，rank1 常是 _1.db。"""
    cands = sorted(glob.glob(os.path.join(out_dir, "ascend_pytorch_profiler_*.db")))
    if not cands:
        return None
    for c in cands:
        if c.endswith("_0.db"):
            return c
    return cands[0]


def load_info(rank_dir):
    path = os.path.join(rank_dir, "profiler_info_0.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def pick_step(rows):
    if not rows:
        return None, 0
    best = rows[0]
    for row in rows[1:]:
        if num(row.get("Stage")) > num(best.get("Stage")):
            best = row
    return best, len(rows)


def rows_by_step(rows):
    """Index unambiguous steps with a valid duration."""
    steps = {}
    repeated = set()
    for row in rows:
        step = row.get("Step", "")
        stage = num(row.get("Stage"))
        if not step.isdecimal() or not (0 < stage < float("inf")):
            continue
        if step in steps:
            repeated.add(step)
        steps[step] = row
    for step in repeated:
        del steps[step]
    return steps


def stage_numbers(row):
    return {
        "step": row.get("Step", "?"),
        "stage": num(row.get("Stage")),
        "compute": num(row.get("Computing")),
        "comm_no": num(row.get("Communication(Not Overlapped)")),
        "comm_ov": num(row.get("Overlapped")),
        "comm": num(row.get("Communication")),
        "free": num(row.get("Free")),
        "bubble": num(row.get("Bubble")),
        "prep": num(row.get("Preparing")),
    }


def print_structure(rank_dir):
    print("  未找到 ASCEND_PROFILER_OUTPUT（该 rank 没有 analyse 过）。目录结构：")
    rank_dir = os.path.abspath(rank_dir)
    shown = 0
    for dirpath, dirnames, filenames in os.walk(rank_dir):
        depth = dirpath[len(rank_dir):].count(os.sep)
        if depth > 1:
            dirnames[:] = []
            continue
        print("    " + (os.path.relpath(dirpath, rank_dir) or ".") + "/")
        shown += 1
        for name in sorted(filenames)[:12]:
            size = os.path.getsize(os.path.join(dirpath, name))
            print("      %-44s %12d B" % (name, size))
        if shown > 6:
            break
    print("  修法: torch_npu.profiler.profiler.analyse(<该 rank 目录>, export_type=[text, db]) 重新导出")


def section(title):
    print("")
    print(title)


def main():
    ap = argparse.ArgumentParser(description="Ascend profiling 目录 -> 四张表摘要（只读）")
    ap.add_argument("path", help="profiling 根 / 分组目录 / 单 rank 目录 / ASCEND_PROFILER_OUTPUT")
    ap.add_argument("--rank", default="0", help="看哪个 rank 的明细，默认 0；all 时跳过明细")
    ap.add_argument("--top", type=int, default=10, help="Top-N 行数，默认 10")
    ap.add_argument("--no-db", action="store_true", help="跳过 sqlite 关键查询")
    ap.add_argument("--skew-ranks", type=int, default=8, help="跨 rank 首任务偏差采样的 rank 数上限，0 关闭")
    ap.add_argument("--json", default=None, help="把摘要另存为 JSON（不要写进 profiling 目录）")
    args = ap.parse_args()

    root = args.path
    if not os.path.isdir(root):
        print("错误：%s 不是目录" % root, file=sys.stderr)
        return 2

    outs = discover(root)
    print("根目录: %s" % os.path.abspath(root))
    if not outs:
        print("没有找到 rank*_ascend_pt 或 ASCEND_PROFILER_OUTPUT；原样打印结构：")
        print_structure(root)
        return 1

    analysed = [t for t in outs if t[1]]
    print("发现 rank 目录 %d 个，已 analyse %d 个" % (len(outs), len(analysed)))
    for rank, out, rank_dir in outs[:6]:
        print("  rank%-4s %s %s" % (rank, "OK" if out else "NO",
                                    os.path.relpath(rank_dir, os.path.abspath(root))))
    if len(outs) > 6:
        print("  ... 另有 %d 个" % (len(outs) - 6))
    if not analysed:
        print_structure(outs[0][2])
        return 1

    want = str(args.rank)
    target = None
    if want != "all":
        for cand in analysed:
            if cand[0] == int(want):
                target = cand
                break
        if target is None:
            target = analysed[0]
            print("警告：没有 rank %s，改用 rank %d" % (want, target[0]))

    summary = {"root": os.path.abspath(root), "ranks": len(outs), "analysed": len(analysed)}
    ref = target or analysed[0]

    section("[0] 采集开关（决定结论能不能用）  rank%d" % ref[0])
    info = load_info(ref[2])
    common = ((info.get("config") or {}).get("common_config") or {})
    sched = common.get("schedule") or {}
    if common:
        print("  with_stack     : %s   # True 会显著拉长步时，不能直接拿来做并行调优" % common.get("with_stack"))
        print("  record_shapes  : %s" % common.get("record_shapes"))
        print("  profile_memory : %s   # False 时 db 无 MEMORY_RECORD，峰值只能读训练日志" % common.get("profile_memory"))
        print("  with_modules   : %s" % common.get("with_modules"))
        print("  schedule       : wait=%s active=%s warmup=%s repeat=%s skip_first=%s"
              % (sched.get("wait"), sched.get("active"), sched.get("warmup"),
                 sched.get("repeat"), sched.get("skip_first")))
        print("  torch_npu/CANN : %s / %s" % (info.get("torch_npu_version"), info.get("cann_version")))
        summary["flags"] = {"with_stack": common.get("with_stack"),
                            "profile_memory": common.get("profile_memory"),
                            "record_shapes": common.get("record_shapes"),
                            "schedule": sched}
    else:
        print("  没有 profiler_info_0.json，采集开关未知（结论必须标注这一条）")

    stage_rows = read_csv(os.path.join(ref[1], "step_trace_time.csv"))
    row, nrows = pick_step(stage_rows)
    section("[1] 阶段预算  rank%d" % ref[0])
    st = None
    if row is None:
        print("  缺 step_trace_time.csv；只能给算子/通信表")
    else:
        st = stage_numbers(row)
        total = st["stage"] or (st["compute"] + st["comm_no"] + st["free"])
        def pct(v):
            return 100.0 * v / total if total else 0.0
        print("  step=%s  步时长 Stage           : %10.3f ms" % (st["step"], ms(total)))
        print("  计算 Computing                 : %10.3f ms  %6.2f%%" % (ms(st["compute"]), pct(st["compute"])))
        print("  未覆盖通信 Comm(Not Overlapped) : %10.3f ms  %6.2f%%" % (ms(st["comm_no"]), pct(st["comm_no"])))
        print("  已覆盖通信 Overlapped           : %10.3f ms  （已含在计算内，不再相加）" % ms(st["comm_ov"]))
        print("  通信总计 Communication          : %10.3f ms" % ms(st["comm"]))
        print("  空闲 Free                      : %10.3f ms  %6.2f%%" % (ms(st["free"]), pct(st["free"])))
        print("  Bubble / Preparing             : %.3f / %.3f ms" % (ms(st["bubble"]), ms(st["prep"])))
        recon = st["compute"] + st["comm_no"] + st["free"]
        ok = abs(recon - total) < max(1.0, total * 1e-6)
        print("  自检 Stage == 计算+未覆盖通信+空闲 : %s（差 %.3f ms）" % ("OK" if ok else "不一致", ms(recon - total)))
        if nrows > 1:
            print("  注意：step_trace_time.csv 有 %d 行，只统计最长的 step %s" % (nrows, st["step"]))
        gap = st["comm"] - (st["comm_ov"] + st["comm_no"])
        if abs(gap) > max(1.0, st["comm"] * 1e-3):
            print("  注意：Communication != Overlapped + Not Overlapped（差 %.3f ms）" % ms(gap))
        summary["stage"] = st

    section("[2] 算子 Top-%d  rank%d" % (args.top, ref[0]))
    op_rows = read_csv(os.path.join(ref[1], "op_statistic.csv"))
    if op_rows:
        op_rows.sort(key=lambda r: -num(r.get("Total Time(us)")))
        print("  -- op_statistic.csv（按 OP Type 聚合，含通信类）")
        print("  %-46s %-9s %7s %12s %8s" % ("OP Type", "Core", "Count", "Total(ms)", "Ratio%"))
        for r in op_rows[: args.top]:
            print("  %-46s %-9s %7s %12.3f %8s" % (r.get("OP Type", "")[:46], r.get("Core Type", ""),
                                                    r.get("Count", ""), ms(num(r.get("Total Time(us)"))),
                                                    r.get("Ratio(%)", "")))
        summary["op_top"] = [{"op": r.get("OP Type"), "core": r.get("Core Type"),
                              "count": int(num(r.get("Count"))),
                              "total_ms": round(ms(num(r.get("Total Time(us)"))), 3)}
                             for r in op_rows[: args.top]]
    else:
        print("  缺 op_statistic.csv")

    kern_rows = read_csv(os.path.join(ref[1], "kernel_details.csv"))
    if kern_rows:
        agg = defaultdict(float)
        cnt = Counter()
        core_sum = defaultdict(float)
        comm_sum = 0.0
        for r in kern_rows:
            core = r.get("Accelerator Core", "")
            dur = num(r.get("Duration(us)"))
            core_sum[core] += dur
            if core == "COMMUNICATION":
                comm_sum += dur
                continue
            name = r.get("Name", "")
            agg[name] += dur
            cnt[name] += 1
        print("  -- kernel_details.csv（按 Name 聚合，已排除 Accelerator Core=COMMUNICATION）")
        print("  %-52s %7s %12s" % ("Name", "Count", "Total(ms)"))
        for name, dur in sorted(agg.items(), key=lambda kv: -kv[1])[: args.top]:
            print("  %-52s %7d %12.3f" % (name[:52], cnt[name], ms(dur)))
        print("  核类型分布(ms): " + ", ".join("%s=%.1f" % (k or "?", ms(v)) for k, v in
                                              sorted(core_sum.items(), key=lambda kv: -kv[1])))
        print("  通信核合计 %.3f ms（与 step_trace_time 的 Communication 对账）" % ms(comm_sum))
        summary["kernel_top"] = [{"name": n, "count": cnt[n], "total_ms": round(ms(d), 3)}
                                 for n, d in sorted(agg.items(), key=lambda kv: -kv[1])[: args.top]]
        summary["kernel_comm_sum_ms"] = round(ms(comm_sum), 3)
    else:
        print("  缺 kernel_details.csv")

    section("[3] 未覆盖通信与 Wait vs Transit  rank%d" % ref[0])
    if st:
        tot = st["stage"] or 1.0
        print("  三分：计算 %.2f%% / 未覆盖通信 %.2f%% / 空闲 %.2f%%"
              % (100.0 * st["compute"] / tot, 100.0 * st["comm_no"] / tot, 100.0 * st["free"] / tot))
        print("  判据：只有未覆盖通信才是设备在等通信；Overlapped 已藏在计算里。")
    comm_path = os.path.join(ref[1], "communication.json")
    comm_top = []
    if os.path.isfile(comm_path):
        try:
            with open(comm_path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        for step_key, step_val in data.items():
            coll = (step_val or {}).get("collective") or {}
            rows = []
            for full_name, body in coll.items():
                if full_name.startswith("Total"):
                    continue
                info2 = (body or {}).get("Communication Time Info") or {}
                rows.append((num(info2.get("Elapse Time(ms)")), num(info2.get("Wait Time(ms)")),
                             num(info2.get("Transit Time(ms)")), full_name))
            rows.sort(key=lambda t: -t[0])
            print("  -- communication.json %s：collective op %d 个" % (step_key, len(rows)))
            print("  %-44s %10s %10s %9s %8s" % ("op", "Elapse", "Wait", "Transit", "Wait%"))
            for elapse, wait, transit, full_name in rows[: args.top]:
                ratio = 100.0 * wait / elapse if elapse else 0.0
                print("  %-44s %10.3f %10.3f %9.3f %7.2f%%"
                      % (full_name.split("@")[0][:44], elapse, wait, transit, ratio))
                comm_top.append({"op": full_name.split("@")[0], "elapse_ms": round(elapse, 3),
                                 "wait_ms": round(wait, 3), "transit_ms": round(transit, 3)})
            total_elapse = sum(t[0] for t in rows)
            if total_elapse:
                print("  合计 Elapse %.3f ms / Wait %.3f ms / Transit %.3f ms -> Wait 占比 %.2f%%"
                      % (total_elapse, sum(t[1] for t in rows), sum(t[2] for t in rows),
                         100.0 * sum(t[1] for t in rows) / total_elapse))
                print("  判据：Wait 高 = 在等别人（rank 倾斜 / 上游计算）；Transit 高 = 真在搬数据。")
    else:
        print("  缺 communication.json")
    summary["comm_top"] = comm_top

    db_summary = {}
    db_path = find_db(ref[1])
    if db_path:
        print("")
        print("  用到的 db: %s" % os.path.basename(db_path))
    if args.no_db:
        section("[4][6] 已用 --no-db 跳过 sqlite 查询")
    elif not db_path:
        section("[4][6] 缺 ascend_pytorch_profiler_*.db，跳过 sqlite 查询")
    else:
        cur = None
        con = None
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
            cur = con.cursor()
        except sqlite3.Error as exc:
            section("[4][6] sqlite 打不开：%s" % exc)
        if cur is not None:
            tables = set(r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'"))
            db_summary["tables"] = sorted(tables)
            section("[4] 设备空闲缺口与显存  rank%d" % ref[0])
            if "OVERLAP_ANALYSIS" in tables:
                def union(iv):
                    iv = sorted(iv)
                    total_u = 0
                    cs = ce = None
                    for s, e in iv:
                        if cs is None:
                            cs, ce = s, e
                            continue
                        if s <= ce:
                            ce = max(ce, e)
                        else:
                            total_u += ce - cs
                            cs, ce = s, e
                    if cs is not None:
                        total_u += ce - cs
                    return total_u
                unions = {}
                for tid, label in ((0, "COMPUTE"), (1, "COMMUNICATION"),
                                   (2, "COMM_NOT_OVERLAP_COMP"), (3, "FREE")):
                    iv = [(r[0], r[1]) for r in cur.execute(
                        "SELECT startNs,endNs FROM OVERLAP_ANALYSIS WHERE type=?", (tid,))]
                    unions[label] = union(iv)
                    print("  union %-24s %10.3f ms  (%d 段)" % (label, ms_ns(unions[label]), len(iv)))
                if st:
                    for label, key in (("COMPUTE", "compute"), ("COMM_NOT_OVERLAP_COMP", "comm_no"),
                                       ("FREE", "free")):
                        diff = ms_ns(unions[label]) - ms(st[key])
                        print("  与 CSV 对账 %-24s 差 %+.3f ms %s" % (label, diff,
                              "OK" if abs(diff) < max(1.0, st[key] * 1e-6) else "不一致"))
                free_rows = cur.execute(
                    "SELECT startNs,endNs FROM OVERLAP_ANALYSIS WHERE type=3 "
                    "ORDER BY (endNs-startNs) DESC LIMIT ?", (args.top,)).fetchall()
                t0_row = cur.execute("SELECT startNs FROM STEP_TIME").fetchone()
                t0 = t0_row[0] if t0_row else None
                if free_rows:
                    print("  -- 最长的 %d 个空闲缺口（相对 step 起点）" % len(free_rows))
                    for s, e in free_rows:
                        rel = (s - t0) / 1e6 if t0 else 0.0
                        print("     t+%9.3f ms  时长 %9.3f ms" % (rel, ms_ns(e - s)))
                db_summary["overlap_union_ms"] = {k: round(ms_ns(v), 3) for k, v in unions.items()}
            else:
                print("  没有 OVERLAP_ANALYSIS 表")

            if "MEMORY_RECORD" in tables:
                alloc, resv, activ = cur.execute(
                    "SELECT MAX(totalAllocated),MAX(totalReserved),MAX(totalActive) FROM MEMORY_RECORD").fetchone()
                print("  显存峰值 allocated %.2f GiB / reserved %.2f GiB / active %.2f GiB"
                      % ((alloc or 0) / 2 ** 30, (resv or 0) / 2 ** 30, (activ or 0) / 2 ** 30))
                db_summary["peak_gib"] = {"allocated": round((alloc or 0) / 2 ** 30, 3),
                                          "reserved": round((resv or 0) / 2 ** 30, 3),
                                          "active": round((activ or 0) / 2 ** 30, 3)}
            else:
                print("  db 无 MEMORY_RECORD：核对采集开关、导出内容与训练日志中的峰值。")
            print("  分配重试用训练日志或计数器的窗口内数值，不能用匹配行数代替。")

            section("[6] db 关键查询（PF 表 = PYTORCH_API + STRING_IDS 切步）")
            if "PYTORCH_API" in tables and "STRING_IDS" in tables:
                print("  PYTORCH_API.startNs 的 sqlite 类型是 text，比较必须 CAST：")
                print("    错: WHERE startNs > 999999999999999999      -> 0 行（按字符串比）")
                print("    对: WHERE CAST(startNs AS INTEGER) > ?")
                ids = cur.execute("SELECT id,value FROM STRING_IDS WHERE value LIKE 'ProfilerStep#%'").fetchall()
                for pid, label in ids:
                    bounds = cur.execute(
                        "SELECT MIN(CAST(startNs AS INTEGER)),MAX(CAST(endNs AS INTEGER)) "
                        "FROM PYTORCH_API WHERE name=?", (pid,)).fetchone()
                    if bounds and bounds[0]:
                        print("  %s 窗口 %.3f ms（用它把 API/TASK 切到同一步）"
                              % (label, ms_ns(bounds[1] - bounds[0])))
                api_total = cur.execute("SELECT COUNT(*) FROM PYTORCH_API").fetchone()[0]
                print("  PYTORCH_API 总条目 %d（type 枚举: 50001=op 50002=queue 50003=trace）" % api_total)

            if set(("COMMUNICATION_OP", "TASK", "COMMUNICATION_TASK_INFO")) <= tables:
                ops = cur.execute(
                    "SELECT s.value,o.connectionId,o.rankSize,o.startNs,o.endNs "
                    "FROM COMMUNICATION_OP o JOIN STRING_IDS s ON s.id=o.opName "
                    "ORDER BY (o.endNs-o.startNs) DESC LIMIT 5").fetchall()
                print("  -- 最长的 5 个通信 op：按 op 窗口拆 Wait / Transit")
                for name, cid, rsize, s, e in ops:
                    rows = cur.execute(
                        "SELECT s.value,COUNT(*),SUM(t.endNs-t.startNs) FROM TASK t "
                        "JOIN COMMUNICATION_TASK_INFO c ON c.globalTaskId=t.globalTaskId "
                        "JOIN STRING_IDS s ON s.id=c.name "
                        "WHERE t.startNs>=? AND t.endNs<=? GROUP BY s.value", (s, e)).fetchall()
                    print("     %-40s conn=%s ranks=%s 窗口 %.3f ms" % (name[:40], cid, rsize, ms_ns(e - s)))
                    if not rows:
                        print("       （无 HCCL companion：融合核，只有核内时间）")
                    for kind, cnt, dur in rows:
                        print("       %-22s %6d 个 合计 %9.3f ms" % (kind, cnt, ms_ns(dur or 0)))
                    print("       注意：task 并发，时长之和会远大于窗口，只看 Wait/(Wait+Transit) 比例")
            con.close()

    section("[5] 跨 rank 偏差（对齐各 rank 的同一个 Step）")
    ranked = [entry for entry in analysed if entry[0] >= 0]
    discovered_ranks = {rank for rank, _, _ in outs if rank >= 0}
    repeated_rank = len(ranked) != len({rank for rank, _, _ in ranked})
    rank_steps = {}
    for rank, out, _ in ranked:
        rows = stage_rows if out == ref[1] else read_csv(os.path.join(out, "step_trace_time.csv"))
        steps = rows_by_step(rows)
        if steps:
            rank_steps[rank] = steps
    shared_steps = set.intersection(*(set(steps) for steps in rank_steps.values())) if rank_steps else set()

    if repeated_rank:
        print("  同一 rank 有多个分析目录，请传入单次采集的目录。")
    elif len(rank_steps) <= 1:
        print("  只有 %d 个可识别 rank 含有效且唯一的 Step，无法算偏差。" % len(rank_steps))
    elif not shared_steps:
        print("  %d 个 rank 没有共同的有效 Step，无法算偏差。" % len(rank_steps))
    else:
        reference_rank = ref[0] if ref[0] in rank_steps else next(iter(rank_steps))
        reference_rows = (rank_steps[reference_rank][step] for step in sorted(shared_steps, key=int))
        step = max(reference_rows, key=lambda row: num(row.get("Stage")))["Step"]
        per_rank = [(rank, stage_numbers(steps[step])) for rank, steps in rank_steps.items()]
        print("  Step %s（rank %d 的最长共同步，覆盖 %d/%d 个已发现 rank）"
              % (step, reference_rank, len(per_rank), len(discovered_ranks)))
        print("  %5s %12s %12s %12s %8s" % ("rank", "Stage(ms)", "Computing", "Free", "CommNo"))
        for rank, s2 in per_rank[: args.top]:
            print("  %5d %12.3f %12.3f %12.3f %8.3f" % (rank, ms(s2["stage"]), ms(s2["compute"]),
                                                        ms(s2["free"]), ms(s2["comm_no"])))
        if len(per_rank) > args.top:
            print("  ... 另有 %d 个 rank" % (len(per_rank) - args.top))
        comps = sorted(s2["compute"] for _, s2 in per_rank)
        stages = sorted(s2["stage"] for _, s2 in per_rank)
        if comps and comps[0] > 0:
            print("  Computing  min %.3f / max %.3f ms  偏差 %.2f%%"
                  % (ms(comps[0]), ms(comps[-1]), 100.0 * (comps[-1] / comps[0] - 1)))
        if stages:
            print("  Stage      min %.3f / max %.3f ms  偏差 %.2f%%"
                  % (ms(stages[0]), ms(stages[-1]), 100.0 * (stages[-1] / stages[0] - 1)))
        slow = max(per_rank, key=lambda t: t[1]["stage"])[0]
        print("  此步已采样 rank 中，Stage 最长的是 rank %d。" % slow)
        summary["rank_skew"] = {"step": step, "n": len(per_rank),
                                "compute_min_ms": round(ms(comps[0]), 3),
                                "compute_max_ms": round(ms(comps[-1]), 3),
                                "slowest_rank": slow}
        if not args.no_db and args.skew_ranks > 1:
            offsets = []
            for rank, out, _ in [entry for entry in ranked if entry[0] in rank_steps][: args.skew_ranks]:
                dbp = find_db(out)
                if not dbp:
                    continue
                try:
                    with closing(sqlite3.connect("file:%s?mode=ro" % dbp, uri=True)) as c2:
                        v = c2.execute("SELECT MIN(CAST(startNs AS INTEGER)) FROM TASK").fetchone()[0]
                except sqlite3.Error:
                    continue
                if v:
                    offsets.append(v)
            if len(offsets) > 1:
                base = min(offsets)
                deltas = sorted(v - base for v in offsets)
                p90 = deltas[int(0.9 * (len(deltas) - 1))]
                print("  采集区间首任务启动偏差：采样 %d 个 rank，P90 %.3f ms，max %.3f ms"
                      % (len(deltas), ms_ns(p90), ms_ns(deltas[-1])))
                summary["start_skew_ms"] = {"p90": round(ms_ns(p90), 3), "max": round(ms_ns(deltas[-1]), 3)}

    if args.json:
        summary["db"] = db_summary
        try:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(summary, fh, ensure_ascii=False, indent=2)
            print("")
            print("JSON 摘要写入 %s" % args.json)
        except OSError as exc:
            print("JSON 写入失败：%s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
