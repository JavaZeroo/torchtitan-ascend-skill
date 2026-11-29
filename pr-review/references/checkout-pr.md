# 读取 PR 与检出源码

## 读取 GitCode PR

把目标仓的 `owner/name` 赋给 `repo`，把 PR 编号赋给 `number`。以下命令在同一个 Bash 会话中执行，使用环境中的 `GITCODE_API` 读取元数据。

```bash
set -euo pipefail
api="https://api.gitcode.com/api/v5/repos/$repo/pulls/$number"
get_pr_json() {
  curl --fail --silent --show-error --retry 2 \
    --header "Authorization: Bearer ${GITCODE_API:?需要 GitCode API 凭据}" "$1"
}
pr=$(get_pr_json "$api")
head_sha=$(jq -er '.head.sha | select(test("^[0-9a-f]{40}$"))' <<<"$pr")
base_sha=$(jq -er '.base.sha | select(test("^[0-9a-f]{40}$"))' <<<"$pr")
jq '{title,body,state,draft,html_url,source:.head.repo.full_name,branch:.head.ref}' <<<"$pr"
for ((page=1; ; page++)); do
  comments=$(get_pr_json "$api/comments?per_page=100&page=$page")
  jq -e 'type == "array"' <<<"$comments" >/dev/null
  jq -c '.[]' <<<"$comments"
  if (( $(jq length <<<"$comments") < 100 )); then break; fi
done
```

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
