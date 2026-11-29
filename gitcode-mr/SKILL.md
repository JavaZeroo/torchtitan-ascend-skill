---
name: gitcode-mr
description: 准备、更新或检查 TorchTitan-Ascend 的 GitCode MR，处理合入冲突、回填验证证据、触发或跟进 compile。
---

# GitCode MR 工作流

正文结构、检查范围和合入条件以目标版本的 `.gitcode/PULL_REQUEST_TEMPLATE.md`、`CONTRIBUTING.md` 和 `docs/maintenance.md` 为准。

## 确认目标与验证

- 核对目标仓、base、源 fork、源分支和实际 head。`Ascend/torchtitan-ascend:main` 是常用目标，已有 MR 按远端当前目标。看检出的 HEAD、跟踪分支和本地改动，再检查相对目标基线的 diff、暂存范围与 `git diff --check`。提交前用 `git var GIT_AUTHOR_IDENT` 和 `git var GIT_COMMITTER_IDENT` 核对身份。
- 按影响明确真实入口、对照与通过标准。训练或算子优化按适用范围分别记录精度、性能、峰值显存与官方 CI。算子库接口变更核对实际依赖制品、安装入口和覆盖范围。复杂变更查[验收矩阵](references/validation-and-ci.md#按改动范围选验证)。
- 用受测检出的测试入口和 `.pre-commit-config.yaml` 选择检查，复查 hook 产生的改动。CI 按完整 node ID 核对实际执行和 skip。修复类 MR 用覆盖原问题的用例交代改前失败和改后结果。按目标版本模板记录命令、环境、相关提交和结果。Draft 可注明确的待补证据。

## 推送和创建

在工作区根运行。以下变量按本次确认的目标赋值。

```bash
python3 scripts/gitcode_pr.py dup-check --repo "$target_repo" --fork-path "$source_fork" --branch "$source_branch"
python3 scripts/gitcode_pr.py create --repo "$target_repo" --base "$target_branch" \
  --fork-path "$source_fork" --head-user "$source_owner" --branch "$source_branch" \
  --title "$title" --body-file "$body_file" --expect-head-sha "$tested_sha" --draft --dry-run
```

- `dup-check` 返回 3 时确认已有 MR 是否是本次目标。返回 0 只表示本次查询范围内无 open MR。
- 用户授权发布后，推送受测提交到已确认的源 fork。HTTPS 需要显式凭据时查[推送说明](../../../docs/a5/gitcode.md#7-推送源分支)。核对 dry-run 的仓库、base、head、draft 和正文，再创建并回读。响应不明确时先回查同源分支再决定后续动作，记录 MR 链接、受测 SHA 与待补验证。

## 跑门禁

用户授权跑远端门禁后，按 [PR 验收与门禁](references/validation-and-ci.md#gitcode-compile-门禁) 触发或跟踪当前 head 对应的 `compile` 流水线，核对实际测试提交与各阶段结果。跟进已启动的门禁可直接只读。请求评审、打 `/lgtm` 等远端动作按各自授权执行。

## 回填指定 MR

保存编辑所依据的原正文和完整受测 head SHA，仅更新模板中的相关内容。正文用短句写当前问题、修法、兼容限制、受测结果及待补项，详细命令和原始数据可链接到已有证据。旧路径或旧验收过程有追溯价值时留在原讨论或实验记录。`show --json` 可以取得当前 head 和正文。

```bash
python3 scripts/gitcode_pr.py patch-body "$number" --repo "$target_repo" \
  --body-file "$new_body" --expect-body-file "$old_body" --expect-head-sha "$tested_sha" --dry-run
```

授权写入时去掉 `--dry-run`。脚本备份旧正文，发送前确认 head 和正文，写入后回读。普通 PATCH 存在并发窗口。发现不一致时保留备份，重读并合并后再决定是否补写。

## 解决冲突、判断可合入性

- 以 MR 的实际 head 和 base 预演冲突，用合并或 rebase 与测试确认。目标分支或注册机制变更时，回读远端目标和 base，按目标基线核对目录约定、注册入口和加载条件。定向用例应证明迁移后的实现实际命中。仅要求本地复现时，记录原 MR head、指定 base、实际受测提交和影响行为的冲突取舍。
- 在本任务自己的检出解冲突和重跑相关用例。授权更新源分支时核对旧远端 SHA，改写历史时用带旧 SHA 的 lease。推送后回读当前 head/base。用 GitCode 的 [合入字段](../../../docs/a5/gitcode.md#3-回读字段)报告冲突和服务端阻塞原因，再按仓规核对当前受测组合的必需检查、评审和其余合入条件。

用户要求盘点现有 MR 时，按目标仓和创建者分页，区分草稿、实际阻塞和当前版本状态。拟关闭已被覆盖的 MR，先核实目标分支已含其有效改动，取得授权后回读关闭状态。
