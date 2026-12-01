# 固定评审版本与变更范围

本文件提供受审版本、比较基线、源码位置与讨论背景的取证步骤。

## 读取 GitCode PR

将链接中的目标仓 `owner/name` 和 PR 编号分别赋给 `repo`、`number`。只给编号时，目标仓用 `Ascend/torchtitan-ascend`。在外层 A5 工作区根目录运行以下命令。认证与 API 字段见 [GitCode API 事实卡](../../../../docs/a5/gitcode.md)。

```bash
set -euo pipefail
pr_cli="$PWD/scripts/gitcode_pr.py"
pr=$(python3 "$pr_cli" --repo "$repo" --json show "$number")
head_sha=$(jq -er '.head.sha | select(test("^[0-9a-f]{40}$"))' <<<"$pr")
base_sha=$(jq -er '.base.sha | select(test("^[0-9a-f]{40}$"))' <<<"$pr")
jq '{title,body,state,draft,html_url,source:.head.repo.full_name,branch:.head.ref}' <<<"$pr"
python3 "$pr_cli" --repo "$repo" --json comments "$number"
```

评论用 `--json` 读取。每个根评论保留 `id`、`discussion_id`、位置和 `resolved`，并展开其 `reply[]`，用回复自己的 ID、作者、正文和 `created_at` 还原讨论顺序。作者答复、提交变更通知和线程关闭分别记录。评论条数达到 `--pages` 上限时继续翻页。

## 检出源码

1. 将 `source_repo` 设为目标仓已有的自有、非浅、非稀疏检出的绝对路径。没有这样的检出时，在本任务的新目录执行 `git clone "https://gitcode.com/$repo.git" "$source_repo"`。向目标仓取 PR 的 head ref 和已记录的 base 提交，核对本次 fetch 返回的第一个提交。

   ```bash
   git -C "$source_repo" fetch --no-tags "https://gitcode.com/$repo.git" \
     "refs/merge-requests/$number/head" "$base_sha"
   test "$(git -C "$source_repo" rev-parse FETCH_HEAD)" = "$head_sha"
   ```

   head 不一致时重新读取 PR 元数据，再按新快照抓取。取不到对象时报告目标仓、编号及缺少的提交。

2. 用 `git -C "$source_repo" worktree list --porcelain` 找 HEAD 等于 `$head_sha` 的自有工作树。用第 3 步的命令检查候选根目录、HEAD、工作区状态及稀疏配置。找到合格目录时，用它的绝对路径作为 `review_dir` 并进入第 3 步。没有合格目录时执行下列创建命令，Git 按固定提交检出完整源码。

   ```bash
   review_dir=$(mktemp -d "${TMPDIR:-/tmp}/pr-${number}-XXXXXXXX")
   git -C "$source_repo" worktree add --detach "$review_dir" "$head_sha"
   ```

3. 进入选定工作树，确认版本、干净状态和完整检出，再独立求两个提交的共同基线。

   ```bash
   cd "$review_dir"
   test "$(pwd -P)" = "$(git rev-parse --show-toplevel)"
   test "$(git rev-parse HEAD)" = "$head_sha"
   test -z "$(git status --porcelain --untracked-files=all)"
   test "$(git config --type=bool --default=false --get core.sparseCheckout)" = false
   merge_base=$(git merge-base "$base_sha" HEAD)
   git diff --name-status "$merge_base" HEAD
   ```

   任一检查失败时先补齐检出。缺少 merge-base 时说明无法确定的比较范围。验证通过后，在该工作树中读取完整源码。收尾只移除本任务新建且仍干净的临时工作树，复用的工作树留在原处。

## 本地分支和独立 RFC

- **本地分支。** 记录目标 base、merge-base、HEAD 和工作区状态。以 `git diff <merge-base> HEAD` 核对已提交改动。要求包含工作区时，用 `git status --short --untracked-files=all` 清点，再分别读暂存、未暂存和未跟踪内容。只审暂存内容时，从索引读文件和行号。
- **独立 RFC。** 固定受审正文版本及关联 issue、PR 或实现版本。涉及源码的主张沿对应提交核对。

## 复审范围

从上次完整评审的 head 追到当前 head，包括为处理旧意见新增的代码。沿用旧讨论或前一场聊天时，带上用户纠正过的支持范围、已撤回的判断及其依据。即使 head 相同，也回读嵌套回复、PR 正文中的新证据及 CI。作者说已处理时，对照所指代码或实际运行的用例更新旧意见。base 变化或历史重写时，比较两轮各自相对 merge-base 的 diff。旧版本无法还原时，重审当前完整 diff，并把比较范围记入结论的评审对象。

## 交付前确认快照

回读 GitCode PR 的 base/head。head 更新时先检出新版本。任一端更新都重新确定 merge-base、变更范围及哪些旧讨论仍对应当前源码。
