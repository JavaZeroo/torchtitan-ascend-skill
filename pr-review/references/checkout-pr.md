# 固定评审版本与变更范围

本文件提供受审版本、比较基线、源码位置与讨论背景的取证步骤。

## 读取 GitCode PR

在外层 A5 工作区使用[评审取证脚本](../scripts/review_pr.py)。编号默认属于 `Ascend/torchtitan-ascend`，其他仓传完整 GitCode 链接。

```bash
pr_cli=.agents/skills/pr-review/scripts/review_pr.py
python3 "$pr_cli" 309
```

概览给出标题、源分支、完整 base/head、状态与标签、正文预览、人工讨论及嵌套回复索引。首行是本轮完整 JSON 快照的路径。后续命令将这一路径作为 `snapshot`。需要跨日保留时，可在首次调用前将 `TMPDIR` 指向任务的证据目录。

- 正文被截断时用 `python3 "$pr_cli" --read "$snapshot" --body`。按评论、回复或讨论 ID 用 `--read "$snapshot" --thread <ID>` 取整条讨论。复盘取原文和发布时间也用这个入口。
- 索引折叠已知机器人、纯流程命令和代码更新通知。回查历史 CI 评论用 `--read "$snapshot" --activity` 找到记录 ID，再用 `--thread` 看原文。快照中的 `.comments` 保留全部原始记录、`discussion_id`、`diff_position`、`resolved` 及嵌套 `reply[]`。查平台当前运行走下方 Actions 入口。[GitCode API 事实卡](../../../../docs/a5/gitcode.md)
- 单查版本、正文或评论时可直接给编号加 `--refs`、`--body`、`--comments` 或 `--thread <ID>`。只请求该项所需的接口。

## GitCode Actions

```bash
python3 "$pr_cli" 309 --actions
python3 "$pr_cli" 309 --run 77c60afdb88b4cecb990cd85ace728d6 --job sca-pr
python3 "$pr_cli" https://gitcode.com/Ascend/torchtitan-ascend/actions/runs/b4e3d44b7a2044b2b08d06c00555d3bd --job UT_CPU --case 'test_enable_profiling_override'
```

按 PR 公开号直接查询 Actions v8。需要鉴权时按[本机凭据](../../../../ENVIRONMENT.md#本机凭据)加载 `GITCODE_API`。默认列出最近 5 条运行及总数，展开首条运行的各 job 状态。用 PR 编号加 `--run` 定位旧运行时，脚本会核对它所属的 PR。多个 job 失败时按结束时间报告最早的一项，并列或缺少时间也会注明。

只对指定的 `--job` 下载日志。用完整 job ID 区分重名任务。受测版本逐 job 看 checkout 步骤。如果日志只给 merge ref，就记录该 ref 和「实际 SHA 未确认」。运行元数据里的 `head_sha` 单独报告。用 `--case` 筛选 pytest 的具名结果或集成配方命令的退出码，输出含步骤日志行号。多条命令组成的配方需要逐条核对，只有外层成功回执时仍缺执行证据。

## 检出源码

从目标仓已有的完整检出开始。用 `--local` 从本地提交对象计算 merge-base 和文件清单，避免从 API 再读一份 patch。首审可以直接运行 `python3 "$pr_cli" 309 --local "$source_repo"`。已有快照时运行：

```bash
python3 "$pr_cli" --read "$snapshot" --local "$source_repo"
```

1. 缺少对象时，从目标仓抓取 `refs/merge-requests/<编号>/head` 和快照的 base SHA，核对抓到的 head 与快照一致后重试。两者不同就刷新快照。缺少完整检出时，在本任务新目录克隆目标仓。
2. 脚本报告工作树与 head 一致、干净且非稀疏时，直接复用。从其他检出核对单个已提交文件可用 `git -C "$source_repo" show "$head_sha:<仓内路径>"`。完整评审或运行测试需要源码目录时，用 `git -C "$source_repo" worktree list --porcelain` 找到相同 head 的自有检出，再以该目录运行 `--read "$snapshot" --local "$review_dir"` 确认状态。
3. 缺少合适检出时，在任务临时目录用 `git -C "$source_repo" worktree add --detach "$review_dir" "$head_sha"` 创建完整工作树。收尾只移除本任务新建且仍干净的工作树。

## 本地分支和独立 RFC

- **本地分支。** 记录目标 base、merge-base、HEAD 和工作区状态。以 `git diff <merge-base> HEAD` 核对已提交改动。要求包含工作区时，用 `git status --short --untracked-files=all` 清点，再分别读暂存、未暂存和未跟踪内容。只审暂存内容时，从索引读文件和行号。
- **独立 RFC。** 固定受审正文版本及关联 issue、PR 或实现版本。涉及源码的主张沿对应提交核对。

## 复审范围

有上轮快照时用 `python3 "$pr_cli" --refresh "$snapshot"` 查变化。脚本重新读取元数据和全部讨论，只显示有变化的字段和讨论。证据变化时首行给出新快照，供下一轮比较。两端提交有变化时，可在刷新命令加 `--local "$source_repo"`，比较两轮 head 和各自的 merge-base。上轮只留下 SHA 时，用[本地 Git 范围脚本](../scripts/review_git.py)的 `--previous-head` 和 `--previous-base`。沿用旧讨论或前一场聊天时，带上用户纠正过的支持范围、已撤回的判断及其依据。即使 head 相同，也回读嵌套回复、PR 正文中的新证据及 CI。作者说已处理时，对照所指代码或实际运行的用例更新旧意见。base 变化或历史重写时，比较两轮各自相对 merge-base 的 diff。旧版本无法还原时，重审当前完整 diff，并把比较范围记入结论的评审对象。

## 交付前确认快照

只核对版本时运行 `python3 "$pr_cli" <编号或链接> --refs`，与本轮快照比较。也需要复核正文或作者最新答复时用 `--refresh`。head 更新时先检出新版本。任一端更新都重新确定 merge-base、变更范围及哪些旧讨论仍对应当前源码。
