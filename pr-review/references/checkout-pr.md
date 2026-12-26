# 固定评审版本与变更范围

本文件提供受审版本、比较基线、源码位置与讨论背景的取证步骤。

## 读取 GitCode PR

在外层 A5 工作区使用[评审取证脚本](../scripts/review_pr.py)。编号默认属于 `Ascend/torchtitan-ascend`，其他仓传完整 GitCode 链接。

```bash
pr_cli=.agents/skills/pr-review/scripts/review_pr.py
python3 "$pr_cli" 309
```

概览给出标题、源分支、完整 base/head、状态、标签、平台 CI 字段及人工讨论与嵌套回复索引（默认不输出 PR 正文，评审只以实际代码 diff 和讨论记录为准）。首行是本轮完整 JSON 快照的路径，后续命令将该路径作为 `snapshot`。需要跨日保留时，首次调用前将 `TMPDIR` 指向任务证据目录。

- 按评论、回复或讨论 ID 用 `python3 "$pr_cli" --read "$snapshot" --thread <ID>` 读取整条讨论。
- 索引折叠已知机器人、纯流程命令和代码更新通知。回查历史 CI 评论用 `--read "$snapshot" --activity` 找到记录 ID，再用 `--thread` 看原文。快照中的 `.comments` 保留全部原始记录、`discussion_id`、`diff_position`、`resolved` 及嵌套 `reply[]`。
- 单查版本或评论时可直接给编号加 `--refs`、`--comments` 或 `--thread <ID>`，仅请求该项所需接口。位置字段可能只有行号或 `binary`，按同版 diff 与线程内容核实，无法定位时给线程链接并说明。仅在用户明确追问 PR 正文时传 `--body`。 [GitCode API 事实卡](../../../../docs/a5/gitcode.md)

## GitCode Actions

```bash
python3 "$pr_cli" 309 --actions
python3 "$pr_cli" 309 --run 77c60afdb88b4cecb990cd85ace728d6 --job sca-pr
python3 "$pr_cli" https://gitcode.com/Ascend/torchtitan-ascend/actions/runs/b4e3d44b7a2044b2b08d06c00555d3bd --job UT_CPU --case 'test_enable_profiling_override'
```

按 PR 公开号直接查询 Actions v8。需要鉴权时按[本机凭据](../../../../ENVIRONMENT.md#本机凭据)加载 `GITCODE_API`。默认列出最近 5 条运行及总数，展开首条运行的各 job 状态。用 PR 编号加 `--run` 定位旧运行时，脚本会核对它所属的 PR。多个 job 失败时按结束时间报告最早的一项，并列或缺少时间也会注明。

只对指定的 `--job` 下载日志。用完整 job ID 区分重名任务。受测版本逐 job 看 checkout 步骤。如果日志只给 merge ref，就记录该 ref 和「实际 SHA 未确认」。运行元数据里的 `head_sha` 单独报告。用 `--case` 筛选 pytest 的具名结果或集成配方命令的退出码，输出含步骤日志行号。多条命令组成的配方需要逐条核对，只有外层成功回执时仍缺执行证据。

## 检出源码

从目标仓已有的完整检出开始。用 `--local` 从本地提交对象计算 merge-base 和文件清单，避免从 API 再读一份 patch。首审可直接运行 `python3 "$pr_cli" 309 --local "$source_repo"`；已有快照时运行：

```bash
python3 "$pr_cli" --read "$snapshot" --local "$source_repo"
```

1. 缺少对象时，从目标仓抓取 `refs/merge-requests/<编号>/head` 和快照的 base SHA，核对抓到的 head 与快照一致后重试；两者不同就刷新快照。缺少完整检出时，在本任务新目录克隆目标仓。
2. 脚本报告工作树与 head 一致、干净且非稀疏时，直接复用。从其他检出核对单个已提交文件可用 `git -C "$source_repo" show "$head_sha:<仓内路径>"`。完整评审或运行测试需要源码目录时，用 `git -C "$source_repo" worktree list --porcelain` 找到相同 head 的自有检出，再以该目录运行 `--read "$snapshot" --local "$review_dir"` 确认状态。
3. 缺少合适检出时，在任务临时目录用 `git -C "$source_repo" worktree add --detach "$review_dir" "$head_sha"` 创建完整工作树。收尾只移除本任务新建且仍干净的工作树。

## 源码扫描

从技能目录按已核实的共同基线和受审提交读取 Git 对象。两端均有完整源码归档时也可以直接比较目录，二选一。

```bash
python3 scripts/review_coverage.py --repo "$source_repo" "$merge_base" "$head_sha"
python3 scripts/review_coverage.py "$base_dir" "$head_dir"
```

[扫描脚本](../scripts/review_coverage.py)用 Python 3.10+ 定位继承、替换、算子注册、异常和测试线索。对改动文件列出 `cann_ops_transformer` 的直接导入和常见字面量加载位置（含未改行）。作用域只提示从哪里追，首次加载需沿调用链确认，另查未改文件、其他扩展与动态导入。归档模式只传纯源码目录。脚本按方法名关联仓内父类，直接读参只列本仓模型和 override 中的 `self.<组件>.weight/bias`。核对导入、别名和实际调用，手查外仓、动态注册、删除、未解析的文件及工作区额外改动。局部追问和仅润色可跳过。

## 本地分支和独立 RFC

- **本地分支。** 记录目标 base、merge-base、HEAD 和工作区状态。以 `git diff <merge-base> HEAD` 核对已提交改动。要求包含工作区时，用 `git status --short --untracked-files=all` 清点，再分别读暂存、未暂存和未跟踪内容。只审暂存内容时，从索引读文件和行号。
- **独立 RFC。** 固定受审正文版本及关联 issue、PR 或实现版本。涉及源码的主张沿对应提交核对。

## 复审范围

复审以**上次完整评审**的 base、head 和讨论为起点。查状态、单点答疑和局部评审不更新这个起点，也不能据此批准整个 PR。覆盖此后全部新增和改写的提交，包括作者采纳的评审建议。无法确认上次完整范围时重审当前完整 diff。

有完整评审快照时运行 `python3 "$pr_cli" --refresh "$snapshot" --local "$source_repo"`，只查讨论可省略 `--local`。也可把上次完整评审的提交传给[本地脚本](../scripts/review_git.py)的 `--previous-head` 和 `--previous-base`。

1. **刷新讨论与版本。** 即使 head 相同，也逐条展开新增或有变化的嵌套 `reply[]`；base 变化或历史重写时比较两轮各自相对 merge-base 的 diff，旧版本无法还原时重审完整 diff 并记入评审对象。
2. **核对代码与验收证据本身。** 作者回复“已处理”或贴截图/日志时，逐项核对当前 head 源码、`ci/testlists/` 以及截图末行的完整配方名、并行组合与完成步数。
3. **沿用已拍板前提。** 继承旧线程或前序对话中用户已确认的支持范围、保留写法及已撤回判断。

## 交付前确认快照

即使 head 和共同基线未变，目标分支推进时也检查两轮 base 之间的依赖、接口与路径交集。存在交叠时可用 `git merge-tree --write-tree <base> <head>` 核实实际冲突。区分原评审时的结论与当前可合入性，旧选区和验证结果只沿用仍适用的部分。

完整在线评审交付前用 `--refresh` 复核代码和讨论，展开影响结论的新回复或截断内容。任一端更新时重算 merge-base、范围、行号与证据适用性。前置 PR 已合入时，区分单独 head、当前目标分支与实际合并结果。只问版本用 `--refs`。
