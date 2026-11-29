# PR 验收与门禁

用目标版本的 `AGENTS.md`、`CONTRIBUTING.md`、`docs/maintenance.md`、`ci/OVERVIEW.zh.md` 和实际工作流确定必需检查。准备 PR 时就把本地证据和官方 CI 分开记，Draft 缺项明确写待补。已完成的检查与评审状态按仓规记录。

## 按改动范围选验证

| 变更 | 验证动作 |
| --- | --- |
| 文档、配置或纯逻辑 | 运行适用的静态、文档或 CPU 检查。新配置实际解析并确认选择了目标模型、override 和参数。 |
| 修复、重构、算子或训练路径 | 用基线与候选分别复现，验证实际算子、分支、前后向和相关边界。改训练入口、状态或并行时加对应设备、真实进程组和短训练或续训验证。按 [precision-alignment](../../precision-alignment/SKILL.md) 固定输入、初态和精度规则。 |
| 训练优化或影响性能与显存 | 通常同时交付数值对照、端到端步时或吞吐、峰值显存与官方门禁。用 [A/B 清单](../../../../docs/a5/ab-validation.md) 固定两组的实际配方和依赖、指定窗口、重复计时并保留显存分项和分配重试。组件数据、整网数据和真实路径命中分开写。 |
| CI 覆盖 | 按实际工作流核对设备、卡数和测试清单。用完整 pytest node ID（含参数化）验证收集与执行，确认目标算子和 dtype 生效。CI 未覆盖的设备验证单独附实际命令、设备和证据。 |

每项至少记录受测本仓与上游 SHA、比较对象、可复跑命令、实际配置与环境、关键结果或日志。用源码覆盖预构建包时，分别记录实际加载的 Python 源码提交、原生库制品或提交，以及本次覆盖的路径。适用但未运行（含 skip）记未执行。性能比较注明单项 A/B 或组合累计结果，只有对应对照成立时才报告独立 PR 的收益。修复和性能改动合在一起时，比较设计应能区分两者。PR 正文使用仓内模板并链接已有证据。最小复现及前后结果可写正文或 issue，专用复现脚本是否入仓按本次需求及项目测试习惯处理。

## GitCode compile 门禁

1. 从目标版本的 `.gitcode/workflows/` 核对触发事件、检查项和跳过条件。用户授权触发后，确认仓库、PR 号、head/base SHA 和触发时的 merge ref，先查有无覆盖该版本的排队、运行或成功记录。使用 `^compile$` 的工作流需要新启动时，发独立顶层评论 `compile` 并记录评论 ID 和时间。响应不明确时先回读评论和流水线。
2. 用 `scripts/gitcode_pr.py comments <编号> --repo Ascend/torchtitan-ascend --json` 查评论关联的机器人回执，记录 run 链接和 ID。通过 Actions 页面或 [run/jobs 接口](../../../../docs/a5/gitcode.md#3-回读字段)核对 PR 归属、触发时间和 job 结论。跟进到终态。取消或被抢占时，确认接替的 run 是否覆盖当前提交。
3. 从适用 job 的 checkout 日志或制品核对实际受测提交。工作流 checkout `refs/merge-requests/<编号>/merge` 时，核对实际合并提交的父提交与源 head、目标 base。不同时点 checkout 的关键 job 分别确认版本。日志只有 ref 时，可根据覆盖 checkout 时段的 ref 快照推断并说明依据。单次事后 ref 查询或 run 元数据用于定位。
4. 汇报 run 链接、受测提交、各适用项的结果及 skip。失败时定位首个失败 job，保留日志，区分代码、环境、排队取消或缺证据；修复后按授权核验新 run。遇到无法取得日志或提交映射时报告仍待确认。新推送或目标分支变化涉及测试合并结果时，重新确认对应门禁证据。另核 PR 的精度、性能、显存及评审状态，记录仍缺的验收项。

触发可用 GitCode PR 页面或顶层评论接口。API 请求体为 `{"body":"compile"}`。可复用 `gitcode_pr.py` 的 `request`，接口要求时使用 `token_in_query=True`。 [GitCode 评论接口](https://docs.gitcode.com/docs/apis/post-api-v-5-repos-owner-repo-pulls-number-comments/)
