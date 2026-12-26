# TorchTitan-Ascend PR 检视清单

以受审提交的实际代码、仓规及锁定上游为准；忽略 PR 描述正文。

## 评审依据

### 每次评审必读

从受审版本的 Ascend 仓库根目录读取：`AGENTS.md`（含改动路径祖先目录的局部 `AGENTS.md`，如 `torchtitan_ascend/patches/AGENTS.md`）、`ARCHITECTURE.md`、`docs/maintenance.md`。关联 issue 与已采纳 RFC 提供背景（`Draft` 不代表 SIG 已决议）。

### 按改动路径读取文档

按受审提交的打包入口追到实际锁定的 TorchTitan 及依赖版本，包括动态读取的 requirements、约束与安装脚本。上游 `main` 只提供设计参考，检查项与受审版冲突时以实际契约为准。

| Ascend 改动目录 | 对应文档与核对内容 |
| --- | --- |
| 仓库根目录（`pyproject.toml`、`constraints.txt`、`overrides.txt`、`INSTALL.md`） | 对照文档、打包配置、CI 和依赖自身的默认行为，找重复覆盖、失效的旧命令和遗漏的可选依赖。按该版仓规查可选依赖的 extras、commit 或 tag，核实安装命令执行后能导入目标包，避免手配 `PYTHONPATH` 或在 CI 硬塞散装 URL。 |
| `torchtitan_ascend/`（`train.py`、`_setup.py`、`device.py`） | 按 `ARCHITECTURE.md`「启动生命周期」核对补丁安装、设备绑定、构造与释放顺序；型号查询与校验统一复用 `device.py`（`get_device_name` / `require_device`）。 |
| `torchtitan_ascend/models/`、`torchtitan_ascend_recipes/`、`docs/models/` | 对照 `docs/models/README.md` 四列索引表、对应模型文档及 `torchtitan_ascend_recipes/README.md`（按任务组织的 RL 配方对齐上游模块命名，如 `alphabet_sort.py`）。 |
| `torchtitan_ascend/config/`、`torchtitan_ascend/overrides/`、`torchtitan_ascend/extensions/` | 对照锁定上游 `torchtitan/config/README.md`、`OVERRIDE.md` 与 `override_utils.py`（优先复用支持 `kwargs` 与去重的 `add_override`）；分布式对照上游 `torchtitan/distributed/README.md`。 |
| `torchtitan_ascend/experiments/`、`docs/features/` | 实验特性（如 `graph_trainer`、`torchft`）的模型、pass 与算子归入 `experiments/<特性>/`，不塞进 `patches/`，公共 `overrides/` 不得反向导入 `experiments/`；特性文档不留未合入中间方案的迁移章节。 |
| `torchtitan_ascend/patches/`、`fixes/` | 读 `torchtitan_ascend/patches/AGENTS.md`、`patches/README.md`、`fixes/README.md`，按 `docs/maintenance.md`「补丁准入与退出」核查。 |
| `tests/`、`ci/`、`.gitcode/workflows/` | 读受审版 `tests/README.md`、`CONTRIBUTING.md`、`ci/OVERVIEW.zh.md` 和实际 workflow、`ci/run-testlist.sh`。核对设备层、复制位置、收集方式与执行目录。 |

涉及性能与 A/B 对照时，读 `docs/profiling.md`、`docs/maintenance.md`「对照与结论」及 [A/B 验证清单](../../../../docs/a5/ab-validation.md)。

## 五维检查

### 1. 架构归属与组件复用

- [ ] **查在途改动。** 新增补丁或公共组件时，按功能名、关键符号和主要文件名搜索上游在审 PR。对候选和后续替代方案核实 diff 与合入状态。对照锁定版，说明哪些可复用、本地还缺什么、何时能删。在途方案不能当作已可用的接口。记下检索词和命中项，区分未命中与无法查询。
- [ ] **从基类反查子类。** 新增基类成员或共享配置时，逐个核对直接和间接子类的语义与消费者。只有部分子类才有的概念放到对应分支。默认 `None` 或 `False` 不能证明通用。组件不替使用它的模型决定数据需求。
- [ ] **消掉全局 `@patch` 与自定义 `Trainer`。** 优先使用上游公开扩展点（如 `PASS_PIPELINE_REGISTRY`、`MEMORY_POLICY_REGISTRY`、`dist_moe_runtime`、`ActivationRematConfig`、optimizer step hook）或归属 `torch_npu`/算子库修复，避免复制独立 `Trainer` 或用 monkey patch 接管全局行为。改写 `sys.modules` 等全局符号无论写在哪里均按运行时补丁严审；临时改写注意 `finally` 恢复前的并发与跨模型影响，`deferred` patch 分别核对注册、安装、触发是否波及普通配方。若锁定版与上游新基线均无接口，核实隔离范围并登记 `patches/README.md`。
- [ ] **复用上游与 `overrides/common/` 既有实现。** Norm、SwiGLU、上游 `DenseFeedForward`、RoPE、`_SparseFlashAttention`、`lig_kl` 等不按模型复制；Eager 与 Graph 算子不维护两套 autograd 副本，优先同算子原处加 `register_fake` 或基类抽小钩子方法。
- [ ] **对照新增子类和封装。** 两套路径并存时，分别找依赖其差异的调用方。没有找到时说明能否合并、需要哪项对照才能决定。每处覆写沿 `super()` 和委托调用追到实际处理处。对新增校验，用同一反例核对父类是否已在使用前拒绝，确认能否删掉重复检查。带着实际输入、布局和开关核对返回值、精度、梯度和重算。
- [ ] **分段判断复用。** 先按操作搜公共实现和兄弟模型，再对照输入布局、返回顺序、累加精度与梯度。例如 MXFP8 的分块量化有差异，仍要单查 BF16 反向 GMM、token 排列和槽位恢复。比较不传权重的恢复与融合加权，保留必要的 FP32 有序累加。给出能共用的具体函数、保留的差异及依据。
- [ ] **补丁对普通流程的影响。** 移植补丁逐段对照原始提交与锁定版，单独验证本地增量的必要性。查普通 Eager、开关关闭、开启但图中无目标算子、编译成功或异常后同进程再调用。分别核实全局注册残留、分派命中与结果变化。对照已有原生接口或局部改图，说明全局修改是否必要、最少能删到哪里。
- [ ] **对齐上游 `Module.Config` 内嵌与职责归位。** 模型继承 `Module` 并将 `Config` 内嵌在组件类内，不单开扁平 `configuration.py`；硬件/融合算子维度约束放在对应组件或 override 的 `Config.__post_init__` / `__init__`。
- [ ] **排查通用模块边界坏味道。** 检查依赖倒置（公共模块导入可选后端迫使无关配方加载）、接口隔离（只读少数属性却传整个 `Trainer`，或靠原地修改入参回传结果）、里氏替换（override 保持受支持输入的返回值、分片布局与梯度契约）、霰弹式多处白名单、发散式混杂职责、跨层重复条件分支与 `isinstance(cfg, 某模型.Config)` 分派、Feature Envy（外部读取内部字段计算再传回），以及无消费者或纯转发中间层。
- [ ] **消除时间耦合与单开陷阱。** 必须配套使用的 override 在配方与文档中提供成组启用入口，避免单开时静默漏掉初始化、回调或通信域创建。

### 2. 单后端、单基线与 Recipe 纯粹性

- [ ] **单后端与单一锁定基线极简。** 先确认锁定版本实际调用哪条分支。删除恒定的后端判断、不可达的版本探测、多余导入兜底和空壳桩前，核对未选中的可选依赖、CPU 测试隔离及仅在锁定版本可用的接口。先分清基础模型、测试参考和显式 NPU override 的职责，再判断有无禁止的回退。
- [ ] **配置单一真源与生命周期约束。** 避免同时存在 `enable_x`、模式字符串与子配置导致生效值冲突；不用 `None` 掩盖必填字段，不在配置属性中读取进程组或环境变量；顶层导入与配置生成不触发 `torch_npu` 初始化或设备探测；选中实现时暴露真实依赖错误，配置越界用 `ValueError`，不吞异常静默回退。
- [ ] **Recipe 固定规模且不默认开实验特性。** 可选优化保持默认关闭；特定规模配方按卡数固定命名（如 `*_64p`）而不读 `WORLD_SIZE` 动态分支；改层数/专家数单独定义骨干构造函数，不先建全量模型再逐处篡改尺寸；核对 `derive()` 浅拷贝边界。

#### 可选算子的加载时机

- [ ] **收集测试、导入模块和生成配方时不加载可选算子扩展。** 沿包导出、override、装饰器、注册和模块级 `importorskip` 追到首次导入。私有实现文件有顶层导入时，查哪个入口首次执行该文件。即使依赖已安装、没有报错，也要检查无关路径是否加载了二进制。
- [ ] **选用算子并通过配置和设备校验后再加载。** 在全新进程中拦截并记录扩展导入，排除缓存和测试桩。对照基线验证未选用时不加载，配置或设备不合法时先报对应错误，合法构造时缺包应暴露真实依赖错误。若延迟到首次调用，核对报错时机和首次抓图前的注册顺序。
- [ ] **确认分派仍生效。** 若构造后严格 SPMD 会替换 `Function.apply`，检查调用时能否取到新方法，避免构造时缓存旧绑定。用真实模块入口覆盖前反向。

### 3. 正确性（聚焦真实公开训练路径）

- [ ] **选择范围和计算命中。** 对公开 transform、override 和按名称选层的接口，列出接受的目标类型，反查预置列表排除了哪些同类型节点以及原因。逐处找直接读参数再算、函数式调用或旁路。只选一个可疑节点，从校验、替换、实际算子一直查到统计或状态。区分配置已变、计算是否命中、指标是否误报。组合两个变换时，两种顺序分别检查，核实后换的后端会不会绕开先前的约束。确认允许显式指定且可达再报，列全同根因位置，注明不受影响的预设。
- [ ] **支持范围与状态变化。** 区分默认启用、文档明确支持的开关组合和手工叠加。逐项支持不自动承诺任意组合。共享状态要查跨层、跨步、异常后再进入及原地改写，必要时对照两次调用的输出和梯度。
- [ ] **替换命中与默认语义对齐。** 对照 `override` 匹配的 `target` / `exact` / `fqns` 父子冲突与命令行优先级；预期改变计算却得到完全相同数值时先确认新实现实际命中。对照上游原实现检查默认值、公式与 dtype 约定（如 `DistMuon` 传 `momentum_mode="vanilla"`、`AdamW(fused=False)` 被覆盖需 warning、`eps=None` 精度规则、FSDP2 下关键参数通过 `param_dtype_override_fn` 保 FP32）。
- [ ] **打包文档边界与共享状态隔离。** 以真实 packing 训练路径为准，核对多文档因果掩码、Top-K 选词隔离与无效槽清零；按 `cu_seqlens` 等输入张量做缓存时，检查不同参数层（如不同 `compress_ratio`）共用输入是否串 key。
- [ ] **自定义算子与并行检查。** 新增或移除 `autograd.Function`、后端和注册时，核对严格 SPMD 下实际调用的类、规则和输出标注。分别查局部与全局检查，已注册也要追分片推导是否重放、后端是否接受 meta 输入。对照 eager、图模式及正反向契约。TP 投影分别追列并行、行并行及归约前的输出。假设首处推导已通过，继续用该布局检查包装器中的转换、逐元素运算直到归约。即使 dtype 未变，也要核实检查器是否允许该操作作用于 Partial。
- [ ] **DTensor 分片、并行组合与异常一致。** 核对 TP/CP/EP/PP/HSDP 角落组合：mesh 维数或轴序写死、PP 某 stage 无目标层、`EP=1` 与 `TP>1`、FSDP/HSDP 与梯度累积及重算交互；forward 新增 `.to_local()` / `DTensor.from_local` / `local_map` 时的输入输出与梯度 placement；显式 FP32/autocast 实际执行与累加 dtype 降级；TP>1 时按实际归一化范围和梯度归约方式推导复制模块的辅助损失缩放，防止重复除以 `tp_size` 或漏除；跳步时的计数一致性、单 rank 异常时的退出与死锁风险。
- [ ] **图改写是否实际触发。** 对照真实配方的图和匹配条件，查命中次数、布局以及首个依赖该布局的消费者。例如转置改变 stride，继续追到连续化、view 或归约。区分未匹配、差异已被消除和真实错误。单个配方未命中也不能排除公开 pass 的其他用法。
- [ ] **状态恢复。** 按实际分片区分原生 checkpoint、HF 导入导出和同步、异步保存。续训从新进程加载追到优化器、随机状态、数据进度和下一步更新。
- [ ] **外部兼容。** 对照独立发布的权重和参考实现，双向核对键、形状、类型和用途，含条件分支的状态。从写出格式追到加载端如何校验、匹配和重建，查清读取器和适配器各做哪步，有无遗漏或重复转换。索引和自往返不足以证明兼容。

### 4. 性能

- [ ] **热路径零隐式同步与平方级临时张量。** 沿热路径排查 `.item()`/`.tolist()`/`.cpu()` 同步；各层不变的 CP/mask 元数据上移至批级 `prepare_*_metadata`；将随序列长度平方增长的广播布尔张量改为 `scatter_`；已知输出行数显式传入（如 `repeat_interleave` 传 `output_size`）以避免退化为动态形状；循环内逐张量 collective 查可否分桶；删多余 `flatten/reshape` 并区分新增开销与既有调用范围扩大。
- [ ] **收益归因与实测显著性。** 确认真实配方命中快路径。宣称整网收益需有关键路径证据和同基线同配置端到端 A/B，按测量波动与约定目标判断。

### 5. 测试、CI 清单与代码风格

- [ ] **测试做减法。** 旧用例扩到多种后端、精度或配方时，逐断言查新参数能独立抓住哪种回归。成功和报错路径分开查。公共校验只留一个代表，各入口的传参或特有行为可并入各自现有用例。删纯字段断言、上游副本或第三方内部测试前，点名剩余的等效覆盖或说明没有本仓行为。
- [ ] **识别假单测。** 保留能发现装配、默认值、形状或依赖回归的测试。测试替身失败要单独核对生产对象。识别只查 key 存在、mock 后只测属性非空、名为 BF16 实际跑 FP32 等假单测。核心数值或 batch-invariance 用例被删时向作者确认误差与根因。
- [ ] **反例能否抓住目标错误。** 对照各分支的实现和测试，逐项看哪些差异被断言保护。固定数值只改变一项性质，如布局、精度或是否共享存储，哪条测试会失败？一侧有断言时检查另一侧的预期。只要求保护有依据的行为。梯度只查有限值时试全零，按同一上游梯度逐项对参考。异常用例一次只破坏一个条件，核对异常来源。改训练路径时检查真实优化器首步更新，区分单算子误差、整网 loss 和参数更新方向。
- [ ] **CI 收集与实际制品。** 按受审脚本区分清单和自动收集。采用两套目录时，`tests/torchtitan/` 覆盖上游后去掉路径里的 `torchtitan/`，查清单是否按文件或 node ID 命中。`tests/torchtitan-ascend/unit_tests/{cpu,gpu}/` 下匹配的 `test_*.py` 自动收集，CPU 带 `--noconftest`，无需重复登记。旧版按实际脚本查。从文档指定的工作目录按实际安装方式解析相对路径和默认数据，确认 wheel 包含所需资产。查 CI 实际拉取的镜像是否包含本次 Dockerfile 改动。核对 `"$@"` 透传、收集、执行和 skip，查实际 wheel、CANN 制品与依赖 commit 的来源、修复和函数签名。
- [ ] **可见性、命名与文档同步。** 跨模块调用的函数去掉前导下划线或上移公共模块；新增张量逻辑维度后缀与 ASCII 代码注释遵守 `AGENTS.md`；同步模型索引表与 `patches/README.md`。
