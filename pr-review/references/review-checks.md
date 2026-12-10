# TorchTitan-Ascend PR 检视清单

以受审提交的实际代码、仓规及锁定上游为准；忽略 PR 描述正文。

## 评审依据

### 每次评审必读

从受审版本的 Ascend 仓库根目录读取：`AGENTS.md`（含改动路径祖先目录的局部 `AGENTS.md`，如 `torchtitan_ascend/patches/AGENTS.md`）、`ARCHITECTURE.md`、`docs/maintenance.md`。关联 issue 与已采纳 RFC 提供背景（`Draft` 不代表 SIG 已决议）。

### 按改动路径读取文档

“上游”指受审提交 `pyproject.toml` 锁定的 TorchTitan 版本。

| Ascend 改动目录 | 对应文档与核对内容 |
| --- | --- |
| 仓库根目录（`pyproject.toml`、`constraints.txt`、`overrides.txt`、`INSTALL.md`） | 核对单一基线依赖锁定与安装入口；可选第三方包统一放入 `pyproject.toml` `[project.optional-dependencies]`（`pip install -e '.[xxx]'`）并固定 commit/tag，不在文档要求手配 `PYTHONPATH` 或在 CI 脚本硬塞散装 URL。 |
| `torchtitan_ascend/`（`train.py`、`_setup.py`、`device.py`） | 按 `ARCHITECTURE.md`「启动生命周期」核对补丁安装、设备绑定、构造与释放顺序；型号查询与校验统一复用 `device.py`（`get_device_name` / `require_device`）。 |
| `torchtitan_ascend/models/`、`torchtitan_ascend_recipes/`、`docs/models/` | 对照 `docs/models/README.md` 四列索引表、对应模型文档及 `torchtitan_ascend_recipes/README.md`（按任务组织的 RL 配方对齐上游模块命名，如 `alphabet_sort.py`）。 |
| `torchtitan_ascend/config/`、`torchtitan_ascend/overrides/`、`torchtitan_ascend/extensions/` | 对照锁定上游 `torchtitan/config/README.md`、`OVERRIDE.md` 与 `override_utils.py`（优先复用支持 `kwargs` 与去重的 `add_override`）；分布式对照上游 `torchtitan/distributed/README.md`。 |
| `torchtitan_ascend/experiments/`、`docs/features/` | 实验特性（如 `graph_trainer`、`torchft`）的模型、pass 与算子归入 `experiments/<特性>/`，不塞进 `patches/`，公共 `overrides/` 不得反向导入 `experiments/`；特性文档不留未合入中间方案的迁移章节。 |
| `torchtitan_ascend/patches/`、`fixes/` | 读 `torchtitan_ascend/patches/AGENTS.md`、`patches/README.md`、`fixes/README.md`，按 `docs/maintenance.md`「补丁准入与退出」核查。 |
| `tests/`、`ci/`、`.gitcode/workflows/` | 必读 `tests/README.md`、`CONTRIBUTING.md` 与 `ci/OVERVIEW.zh.md`。`tests/torchtitan/` 仅放修改过的上游同名测试（清单去掉 `torchtitan/` 前缀），`tests/torchtitan-ascend/` 放新增测试（清单保留完整路径，仅无 `torch_npu` 可运行测试放 `unit_tests/cpu/`）。 |

涉及性能与 A/B 对照时，读 `docs/profiling.md`、`docs/maintenance.md`「对照与结论」及 [A/B 验证清单](../../../../docs/a5/ab-validation.md)。

## 五维检查

### 1. 架构归属与组件复用

- [ ] **消掉全局 `@patch` 与自定义 `Trainer`。** 优先使用上游公开扩展点（如 `PASS_PIPELINE_REGISTRY`、`MEMORY_POLICY_REGISTRY`、`dist_moe_runtime`、`ActivationRematConfig`、optimizer step hook）或归属 `torch_npu`/算子库修复，避免复制独立 `Trainer` 或用 monkey patch 接管全局行为。改写 `sys.modules` 等全局符号无论写在哪里均按运行时补丁严审；临时改写注意 `finally` 恢复前的并发与跨模型影响，`deferred` patch 分别核对注册、安装、触发是否波及普通配方。若锁定版与上游新基线均无接口，核实隔离范围并登记 `patches/README.md`。
- [ ] **复用上游与 `overrides/common/` 既有实现。** Norm、SwiGLU、上游 `DenseFeedForward`、RoPE、`_SparseFlashAttention`、`lig_kl` 等不按模型复制；Eager 与 Graph 算子不维护两套 autograd 副本，优先同算子原处加 `register_fake` 或基类抽小钩子方法。
- [ ] **对齐上游 `Module.Config` 内嵌与职责归位。** 模型继承 `Module` 并将 `Config` 内嵌在组件类内，不单开扁平 `configuration.py`；硬件/融合算子维度约束放在对应组件或 override 的 `Config.__post_init__` / `__init__`。
- [ ] **排查通用模块边界坏味道。** 检查依赖倒置（公共模块导入可选后端迫使无关配方加载）、接口隔离（只读少数属性却传整个 `Trainer`，或靠原地修改入参回传结果）、里氏替换（override 保持受支持输入的返回值、分片布局与梯度契约）、霰弹式多处白名单、发散式混杂职责、跨层重复条件分支与 `isinstance(cfg, 某模型.Config)` 分派、Feature Envy（外部读取内部字段计算再传回），以及无消费者或纯转发中间层。
- [ ] **消除时间耦合与单开陷阱。** 必须配套使用的 override 在配方与文档中提供成组启用入口，避免单开时静默漏掉初始化、回调或通信域创建。

### 2. 单后端、单基线与 Recipe 纯粹性

- [ ] **单后端与单一锁定基线极简。** 删掉 `device == "npu"` 判断、跨 PyTorch 版本兼容分支、无依据多路径 `try/import`、测试顶层劫持 `sys.modules.setdefault` 的空壳桩及废弃注释。
- [ ] **配置单一真源与生命周期约束。** 避免同时存在 `enable_x`、模式字符串与子配置导致生效值冲突；不用 `None` 掩盖必填字段，不在配置属性中读取进程组或环境变量；顶层导入与配置生成不触发 `torch_npu` 初始化或设备探测；显式选中的 NPU 实现缺依赖或入参越界时直接 `ValueError` 报错，不吞异常静默回退。
- [ ] **Recipe 固定规模且不默认开实验特性。** 可选优化保持默认关闭；特定规模配方按卡数固定命名（如 `*_64p`）而不读 `WORLD_SIZE` 动态分支；改层数/专家数单独定义骨干构造函数，不先建全量模型再逐处篡改尺寸；核对 `derive()` 浅拷贝边界。

### 3. 正确性（聚焦真实公开训练路径）

- [ ] **替换命中与默认语义对齐。** 对照 `override` 匹配的 `target` / `exact` / `fqns` 父子冲突与命令行优先级；预期改变计算却得到完全相同数值时先确认新实现实际命中。对照上游原实现检查默认值、公式与 dtype 约定（如 `DistMuon` 传 `momentum_mode="vanilla"`、`AdamW(fused=False)` 被覆盖需 warning、`eps=None` 精度规则、FSDP2 下关键参数通过 `param_dtype_override_fn` 保 FP32）。
- [ ] **打包文档边界与共享状态隔离。** 以真实 packing 训练路径为准，核对多文档因果掩码、Top-K 选词隔离与无效槽清零；按 `cu_seqlens` 等输入张量做缓存时，检查不同参数层（如不同 `compress_ratio`）共用输入是否串 key。
- [ ] **DTensor 分片、并行组合与异常一致。** 核对 TP/CP/EP/PP/HSDP 角落组合：mesh 维数或轴序写死、PP 某 stage 无目标层、`EP=1` 与 `TP>1`、FSDP/HSDP 与梯度累积及重算交互；forward 新增 `.to_local()` / `DTensor.from_local` / `local_map` 时的输入输出与梯度 placement；显式 FP32/autocast 实际执行与累加 dtype 降级；TP>1 时复制模块辅助损失按全局 head 归一化并缩放 `1 / tp_size` 梯度；跳步计步、checkpoint 布局及单 rank 异常退出不死锁。

### 4. 性能

- [ ] **热路径零隐式同步与平方级临时张量。** 沿热路径排查 `.item()`/`.tolist()`/`.cpu()` 同步；各层不变的 CP/mask 元数据上移至批级 `prepare_*_metadata`；将随序列长度平方增长的广播布尔张量改为 `scatter_`；已知输出行数显式传入（如 `repeat_interleave` 传 `output_size`）以避免退化为动态形状；循环内逐张量 collective 查可否分桶；删多余 `flatten/reshape` 并区分新增开销与既有调用范围扩大。
- [ ] **收益归因与实测显著性。** 确认真实配方命中快路径，整网加速须同基线同配置端到端 A/B；局部开销若整网实测影响可忽略（如 <1%），降级或撤回。

### 5. 测试、CI 清单与代码风格

- [ ] **测试做减法并识别假单测。** 主动建议删除只测 recipe 配置字段、与上游逐字节一致、或只测第三方依赖库内部行为的冗余单测（点名保留的等效覆盖）。识别只查 key 存在、mock 后只测属性非空、名为 BF16 实际跑 FP32 等假单测；核心数值或 batch-invariance 用例被删时向作者确认误差与根因。
- [ ] **CI 清单、制品真身与目录闭环。** 按 `tests/README.md` 核对双路径位置与完整 node ID 是否进入 `ci/testlists/cpu.txt` 或 `a2-*card.txt`；改 CI 脚本核对 `"$@"` 透传与预装环境假定；核对 CI 与实测实际安装的 wheel、CANN 制品或依赖 commit 是否真包含声称的修复提交与匹配函数签名，同名同版本号也需确认来源。
- [ ] **可见性、命名与文档同步。** 跨模块调用的函数去掉前导下划线或上移公共模块；新增张量逻辑维度后缀与 ASCII 代码注释遵守 `AGENTS.md`；同步模型索引表与 `patches/README.md`。
