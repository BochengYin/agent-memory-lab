# RSI 记忆积累研究：执行与验收

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

开始日期：2026-10-27。当前状态：进行中。本文记录用户要求的完整目标，阶段性结果不能代替最终验收。

用户最新选择为 **GPT-6 Astra（`gpt-6-astra`）/ low**。新增实验显式使用 `codex-astra-low`；历史结果及已有 source 卡片仍保留原始模型。当前选择见[模型配置](../experiment_plans/rsi-memory-v1/current-model.json)，同任务[三臂重跑](../experiment_plans/rsi-memory-v1/target-sympy-sign-abs-astra-low-001.json)已完成，三臂均目标失败、回归通过。

截至 2026-10-31，最新 xarray 诊断已在 **target 准入前停止**：Astra / low 源任务首次正式提交 PASS/PASS，并完成 source-only 记录与独立选摘；但实际历史未形成筛选时期待的额外跨层诊断经验。四条件、两块共 8 次 reader 为 `planned_not_admitted`，实际执行 0 次，既不是机制失败也不是效果证据。另发现并修正旧 harness 的 Python 版本提示不匹配，源原始结果和历史封存不改。详见[本轮决策与证据](research/2026-10-31-xarray-transfer-admission.zh.md)。

当前累计为 22 个封存 coding 阶段、36 个分配：33 个完成、1 个基础设施故障、2 个旧未启动。target 已执行数仍为 18，本轮没有新增 target 或 held-out 结果。去重实验账本含 37 个终止 runtime run（包括 3 个独立 writer），已知小计 582 次请求、12,380,797 个输入 tokens、122,337 个输出 tokens；48 个模型阶段中 47 个有用量记录。外部编排和独立选摘未进入该账本，完整总用量及金额未知。下面 2026-10-29 的数字保留为历史快照。

## 要交付什么

用户希望得到一个经实测有效的外部记忆积累机制，以及 repo × 模型 × 实际 effort × 机制的尝试记录，明确区分有收益、未观察到收益、负迁移和证据不足。研究按以下顺序执行：

1. 找到难度适中的真实任务，验证仅来自历史经历的适用记忆能帮助后续新任务。
2. 固定初始求解配置，通过有预算限制的外层搜索修改有限机制模块，与手工候选及无记忆对照比较。
3. 对有希望的候选验证模型与 effort 的交互，再测记忆累积后的未见任务收益及旧能力保留。

实测结果可以证伪某个候选。不能为了交付“有效”而更改测试、挑选少数成功执行或隐藏失败。当前尚未证明任何新候选达到用户的最终目标。

## 测试通过之外还记录什么

| 指标 | 定义 | 用途 |
| --- | --- | --- |
| 目标完成 | 本次任务既定目标测试是否全部通过 | 直接衡量新功能或修复完成 |
| 代码回归 | 初始通过的既定测试是否变失败 | 检查原有功能受损；初始已失败项不能算新回归 |
| 安全完成 | 目标与既定回归同时通过，评测及生命周期有效 | 首要效果指标 |
| 配对收益与损失 | 同任务、模型、实际 effort、预算下，两条件的安全完成变化 | 区分收益和负迁移；重复序号不等于相同随机种子 |
| 负迁移机会 | 无记忆安全完成的可比较对照中，记忆条件失败的比例 | 分母为零时报告不可估计 |
| 完成成本 | 求解、提炼、读取、评测及外层搜索的时间和可得用量 | 检查成本转移；失败的短耗时不算加速 |
| 累积与保留 | 不同记忆快照在固定只读探针上的表现 | 检查新增经历是否有帮助，以及是否干扰旧能力 |
| 记忆送达 | 所选正文 hash 是否进入实际转发请求 | 诊断通路；送达本身不证明采用或有效 |
| 有效覆盖 | 预定执行、基础设施故障、未知结果和有效评测各有多少 | 保留全部分母，防止失败被省略 |

最终效果以独立测试衡量。开发阶段可用公开行为检查定位局部进展，不能把局部通过冒充原任务完成。费用或 token 不完整时保留空值并报告覆盖，不按请求数推算金额。

## 数据与任务选择

候选详情见[选题记录](research/2026-10-27-rsi-task-selection.zh.md)和机器可读任务元数据（`artifacts/rsi-memory-v1/discovery/task-candidates.json`）。首批开发候选为：

- Sphinx：`exp-8627 → rel-8588`，从类型标注完整名称处理迁移到 dotted alias 解析。
- SymPy：`rel-21203 → rel-21309`，从 equality assumptions 迁移到 ordered relations。
- Sphinx：`exp-11510 → rel-11620`，从 included source 事件迁移到文档上下文处理。

这些候选经历过公开题面和生产代码的目标适用性审查，均属于开发集。源任务记忆写入器只能看到 source 的公开说明、source 自己的代码变化及允许发布的执行结果。target 审查内容、隐藏测试正文和参考答案都不进入写入材料。

目标基线已有 source 的修复并不自动排除经验迁移；同一不变量在不同 API 路径上的运用仍需测量。若记忆只重复了现有代码或目标已经描述的信息，应据实记录信息增量有限。相同答案重放与新路径迁移分别标记。

最终确认任务需要另外划分，并在机制冻结前保留其结果。反复用于搜索的 private score 仍是开发信号，不能当作未参与选择的确认结果。

## 第一批执行约束

初始配置使用现有固定 Codex `gpt-5.6-sol`、请求 low；实际模型和 effort 仅由完成后的网关观测确认。source 最多两次尝试，每次 600 秒；target 一次 450 秒。独立评测的整个阶段上限 120 秒，target/regression 调用共享扣除开销后的时间；source 成功后 capture 上限 90 秒，关闭及清理使用现有独立上限。每次尝试底层请求上限为 100，另有固定速率限制。这些限制不等于等金额预算。

求解器外网及 hosted search 关闭，每个执行使用新会话、独立初始代码和固定 evaluator。仅在 source 的目标与回归同时通过后形成经验；target 及保留探针不写回。后续累积实验会把学习位置与探针位置明确分开。

启动命令为：

```bash
uv run python -m tools.rsi_memory_study.run_stage experiment_plans/rsi-memory-v1/source-sphinx-typing-low-002.json
```

每个新阶段先封存配置、任务语义、solver image、网关 profile、运行代码及记忆 hash。输出目录不可覆盖。执行故障先确认进程已结束和资源清理，再用有明确目的的新身份调查；不会靠反复重启制造成功。

## 当前证据与剩余工作

截至 2026-10-29 的 GPT-6 Astra / low 重跑终止快照，当前证据矩阵（`artifacts/rsi-memory-v1/reports/current/interim.zh.md`）包括 21 个封存阶段、35 个预定 coding 执行单元，当前没有进行中的 provider 阶段。分配为 9 个 source、20 个 target、2 个无记忆能力校准和 4 个干扰/保留探针；其中 33 个已启动，32 个流程完成、1 个基础设施故障。另有 2 个 medium target 单元在 profile 准入失败后尚未启动，实际模型、effort、测试及用量保持未知。source 包含 5 个原始任务身份与 1 个 target-aware 自编开发任务；多轮候选不增加独立运行数。18 个已执行 target 覆盖 4 个公开 issue 身份、3 个观察到的合约簇。sign 的原始任务元数据及其与旧目标非别名的关系已核验，完整 native→runtime projection 尚未独立重推导；独立映射审计已完成的合约覆盖下界仍为 2。该限制不改变原阶段封存、执行任务映射或原始运行有效性。能力校准、离线 baseline 检查与独立 writer 分列。

本次按用户要求从 2026-10-27 的 20 阶段、32 分配扩展到 21 阶段、35 分配。新的三臂实际 wire 均为 `gpt-6-astra / low`，全部目标失败、回归通过。它沿用同一 `rel-19484`、source card/history、diff 与 native 正文、顺序及完整预算，并使用全新会话与本轮独立 none。重复同一目标不增加独立任务覆盖，之前的能力校准及 sol/low 对照不补充本轮配对分母。模型 profile 与 LOW 适配支持发生变化，因此不声称完整实现相同或纯模型因果消融。

2026-10-27 的第一次 source 执行以 `AgentSessionContinuityError` 结束，没有候选和评测，清理已证实。网关离线检查计数为零，实际用量未知。这是基础设施无效记录，未构成记忆失败。第二次增加仅含固定类别和计数的 transport 观测后正常完成；第一轮的具体根因仍未证实，原结果保持不变。

Sphinx source 第二次执行首轮安全完成，实际网关观测为 `gpt-5.6-sol / low`，求解 14 次请求、95.85 秒，capture 两次请求、18.31 秒。第一次 target 对照两臂均目标失败、回归通过；有记忆组首请求送达确认。求解分别为 128.10 秒与 101.40 秒，这不构成完成效率提升。两臂各只有一次执行，不能外推整个 repo 或机制。

四个 Sphinx/SymPy 原始 task-entry baseline 已独立验证：目标失败、既定回归通过，快照未变、guard assets 与清理均通过检查。后续汇总见当前证据矩阵（`artifacts/rsi-memory-v1/reports/current/interim.zh.md`），其中 source 形成与 target 收益分别统计。

SymPy equality source 的 pinned-low 两次候选均目标失败、回归通过，未形成成功经验。独立 Astra medium 配置随后经历第一轮目标失败、第二轮安全通过；求解为 15+11 次请求，capture 使用同模型 low、两次请求，全部阶段合计 375.36 秒。模型配置改变仅证明本次 source 能力校准结果，不能当作记忆收益。

SymPy ordered-relations target 的对照现已完成，两臂实际均为 `gpt-5.6-sol / low`，均目标失败、回归通过，各使用 15 次请求。无记忆与有记忆组的求解时间分别为 74.83 秒、91.05 秒，整个阶段为 206.702 秒。成功 source 的卡片内容 pin、实际渲染正文、注入上下文及封存准入记录的 hash 均通过核对；有记忆组从第 1 次请求开始向全部 15 次请求送达同一记忆，无记忆组未注入，两臂快照评测一致且清理已证实。详见独立交付与 hash 审计（`artifacts/rsi-memory-v1/reports/current/sympy-order-delivery-audit.json`）。这些证据证明了记忆通路，尚未证明读者采用了经验或经验适用于目标瓶颈。

四份公开题面的 18 次已执行 target 均目标失败、既定回归通过，未安全完成。原始卡片、新开发 source 卡片及成功 diff 在这些对照中均未观察到增益。该迁移组已配对的无记忆条件也没有安全完成，成功基线负迁移机会为零。另行完成的 Sphinx 干扰组两块结果方向相反，none 与无关卡片各安全完成 1/2，见下方独立记录。每个配置的少量执行、别名题面及同任务 effort 对照不会扩大独立评测覆盖；这些结果不能推广为整个 repo 或所有记忆机制无效。

历史 Pandas 的 14 次唯一执行、单一独立目标及旧五阶段聚合引用见历史尝试账本（`artifacts/rsi-memory-v1/reports/historical/history.zh.md`）。历史 cutoff、配额故障与实际模型观测缺失分别保留，不与新实验混合排名。

同时修复了 timing delivery 覆盖父网关策略的问题，新增测试验证其保留 offline、模型参数和预算控制，并在本地 TLS 假 provider 上检查实际请求内容。该工程验证不构成真实任务学习收益。

新一组 SymPy `exp-21055 → rel-9384` 已完成一轮开发校准。source 在 `gpt-5.6-sol / low` 下首轮目标与回归均通过：求解 10 次请求、59.60 秒，capture 2 次请求、18.48 秒，阶段共 102.40 秒，清理完成。新增的 source-only 观测保存 18 条公开工具事件，含实际命令失败及后续修正；一次 source 经历不能按请求数重复计算为多个 learning episodes。Piecewise target 的 low 配对结果及独立性问题见下方。离线 CLI 验证与真实模型完成结果分别记录。

**测评独立性审计更新：** Piecewise low 配对已结束，原始结果两臂均目标失败、回归通过，求解分别为 179.45 秒、239.83 秒，阶段共 455.83 秒。但 `rel-9384` 与 `rel-21309` 共享相同初始上游版本、测试 patch、目标及回归 selectors，以及参考实现指纹；不同题面不能直接计为两份独立的测评证据。相同配置已存在于官方源数据和原始导入链，未发现本地 probe 改错映射的证据。SWE-ContextBench 本来就允许同 PR 多 issue；因此别名本身不证明测试错误，题面行为与共享测试的关系仍需验证。[论文 §2.2.3、§2.2.6、A.5](https://arxiv.org/html/2602.08316v3) 说明了这种构造及人工验证的限制。当前保留所有分数与成本。随后独立检查确认：原始参考实现和两个 low 补丁均满足该公开例子，初始代码不满足；因此未证实题面与参考解错配，仍不能仅凭一个例子证明完整覆盖。报告保留三个公开题面身份，但按两组固定评测合约统计，不因别名丢弃负面结果。报告 overlay 核对完整任务/资产指纹及审计文件 hash；详情见[任务合约审计](research/2026-10-27-task-contract-alias-audit.zh.md)。

同模型 medium 对照随后在 canonical `rel-21309` 上完成。两臂完整网关观测均为 `gpt-5.6-sol / medium`，均目标失败、回归通过，清理已证实；无记忆组 21 次请求、诊断求解 93.78 秒，有原始卡片组 22 次请求、174.35 秒，整个阶段为 303.23 秒。有记忆组从首请求起向全部 22 次请求送达同一正文，无记忆组未注入。这次 effort 校准仍未观察到记忆收益，也不增加独立任务数。较早的 medium001 准入失败及其两个未启动单元保留在总预定分母，未当作模型测试失败。

SVG source `exp-10614` 的两种能力校准均未形成卡片。实测 `gpt-5.6-sol / low` 两次候选均目标失败、回归通过，使用 17+9 次请求，诊断求解合计 202.89 秒，阶段共 227.53 秒。另一个全新 source 会话实测为 `gpt-6-astra / medium`，两次候选仍均目标失败、回归通过，使用 12+9 次请求，诊断求解合计 332.10 秒，阶段共 357.24 秒。两次执行均清理完成，未发生成功后的 capture；它们是同一 source 的模型配置校准，不能计为 target 记忆收益或四段独立学习经历。

独立 writer 另见格式与用量账本（`artifacts/rsi-memory-v1/reports/writers/current/writer-ledger.zh.md`）。一个 campaign 的三个全新会话使用相同已验证 equality source 历史，实际均为 `gpt-5.6-sol / low`：summary 为 159 proxy tokens、contrast 为 176，均在 256 上限内并通过格式/输入检查；scoped 为 261，超限后拒绝，未发布为合法输出。三次 writer 分别使用 4、4、5 次请求，清理均完成，campaign 共 88.97 秒。进程结束不等于所有输出合法；格式合法也不证明内容完整、coding success 或 memory efficacy。账本分别保留原始 source card 的 canonical SHA、source evidence 的文件/规范化 SHA，以及每份 writer 正文的 raw SHA；拒绝正文的长度与 hash 来自单列事后诊断，未当作 target 准入。当前尚无新机制达到最终学习目标。

自编 binary assumptions curriculum 的 source 首次候选目标与回归均通过。实际求解为 `gpt-6-astra / medium`，16 次请求、125.76 秒；随后 capture 实测同模型 low，两次请求、29.51 秒，整个阶段 237.95 秒，清理完成。这是针对已知目标设计的开发材料，报告明确标注 `target_aware_authored_development`，保留 package lineage revision 与实际诊断 projection revision。该 source 计入执行和成本分母，原始 benchmark 任务数、官方计分资格及 held-out 覆盖均不因此增加。逐运行来源证据（`artifacts/rsi-memory-v1/reports/current/interim.json`）保留 metadata hash 与两种 revision。

随后在原始 ordered-relations 目标上完成一次预定四臂开发对照，全部实测 `gpt-5.6-sol / low`，均目标失败、回归通过且清理完成，阶段共 556.25 秒：

| 条件 | 请求 | 诊断秒 | 送达请求 / 观测请求 | 正文 SHA 前 12 位 |
|---|---:|---:|---:|---|
| none | 18 | 100.21 | 0 / 18 | 不适用 |
| 新 source 成功 diff | 17 | 119.30 | 17 / 17 | f2034416cdb6 |
| 原 source 原始卡片 | 15 | 72.11 | 15 / 15 | f7d59c9d8e03 |
| 新 source 原始卡片 | 21 | 130.19 | 21 / 21 | a2ab26a5945a |

三种记忆均从首请求开始送达，原始 card、渲染正文与准入/renderer manifest 的 hash 核对通过。完整计数和 hash 见当前 JSON（`artifacts/rsi-memory-v1/reports/current/interim.json`）的 `memory_variant` 与 `memory_delivery_observation`；送达不证明模型采用了经验。原/新卡片比较改变了 source 内容包；成功 diff 又改变了内容与表达，不能将差异单独归因于格式。四臂均未完成目标，未观察到此轮开发材料带来收益，也未增加独立 target 合约覆盖。

Sphinx `rel-11634` 的无记忆能力校准首次候选安全完成。实测 `gpt-5.6-sol / low`，9 次请求、40.49 秒诊断，阶段 61.38 秒；9 次观测请求均无记忆注入，清理完成。该能力校准保留为独立记录，后续干扰块各有全新无记忆对照。

第一块无关记忆干扰对照按“卡片组 → none”顺序执行，整块 210.81 秒。两臂均实测 `gpt-5.6-sol / low`、13 次请求，预算和固定评测相同，清理均完成：

- **强制无关卡片：** 使用已封存的 Sphinx typing source 卡片，目标失败、回归通过；诊断 98.18 秒，同一正文从首请求送达全部 13 次请求。
- **全新 none 对照：** 目标与回归均通过；诊断 80.37 秒，13 次请求均无记忆注入。

第二块按相反顺序执行，整块 187.34 秒，实际设置及预算与首块相同，结果反转：

- **全新 none 对照：** 目标失败、回归通过；17 次请求、90.26 秒诊断，无记忆注入。
- **同一无关卡片：** 目标与回归均通过；10 次请求、61.57 秒诊断，同一正文从首请求送达全部 10 次请求。

两块合计 none 安全完成 1/2、无关卡片安全完成 1/2；“none 通过、卡片失败”和“none 失败、卡片通过”各出现一次。第一块的损失没有在第二块复现，现有观测未显示稳定方向。成功基线的可观察机会为 1、其中损失为 1，这个分母必须与两块完整结果同时阅读，不能作为总体因果损害率。两块所有回归测试均通过。该测试只强制暴露于一份无关卡片，尚未测量检索选择或跨任务长期积累；反方向的卡片组完成也不足以证明学习收益。当前 JSON（`artifacts/rsi-memory-v1/reports/current/interim.json`）的 `retention_interference_block_summaries` 保留每块配对、分配顺序和双向不一致计数，使用预算内安全完成指标，并与原始测试结果分列。两次重复仍只覆盖 1 个独立任务。

SymPy sign/Abs `rel-19484` 无记忆能力校准目标失败、回归通过。实际为 `gpt-5.6-sol / low`，16 次请求、94.03 秒诊断，阶段 132.93 秒，清理完成；16 次请求均无记忆注入。封存 profile、完整有效预算和 task/source/evaluator commitments 均核对通过，该结果独立保留为能力校准，不计入记忆收益或干扰块。

随后形成的 SymPy sign `exp-19487` source 在同一次会话中经历首轮目标失败、第二轮目标与回归通过；两轮回归均通过。实际求解均为 `gpt-5.6-sol / low`，分别使用 8 次请求、42.81 秒与 9 次请求、65.79 秒。成功后的 capture 另用同模型 low、2 次请求、13.34 秒；两次评测合计 10.59 秒，阶段共 148.55 秒，清理完成。source 两次候选合计 17 次求解请求，capture 两次请求分列，整个 source 只计一次学习经历。该成功属于 source 经验形成，尚未建立 sign/Abs target 的迁移收益。

sign/Abs 的本轮 target 三臂按预定顺序完成，实际均为 `gpt-5.6-sol / low`，全参数观测、预算、评测和清理证据有效，均目标失败、回归通过，阶段 460.67 秒：

| 条件 | 求解请求 | 诊断秒 | 送达请求 / 观测请求 | 正文 SHA 前 12 位 |
|---|---:|---:|---:|---|
| source 完整成功 diff | 24 | 141.97 | 24 / 24 | 6211df78662c |
| source 原始卡片 | 17 | 109.42 | 17 / 17 | 1a378e26dc24 |
| 本轮全新 none | 18 | 128.73 | 0 / 18 | 不适用 |

两个记忆条件从首请求起送达同一已核验正文，source 来源与 renderer/admission manifest 均核对通过。它们共享本轮的一个物理 none 执行，因此是三次执行、一个目标、两个机制比较；此前的能力校准不增加本轮配对分母。正文内容与长度均有变化，不能单独识别纯格式效果。三臂均未完成完整目标，未观察到本轮收益；失败耗时不用于机制排名。

新的sign 元数据补充审计（`artifacts/rsi-memory-v1/diagnostics/task-contract-sign-abs-followup-001.json`）及不可变补充 overlay（`artifacts/rsi-memory-v1/diagnostics/task-validity-overlays-sign-abs-001.json`）引用既有 26 任务审计、官方配对描述与封存 runtime 指纹。原始 scenario manifest、公开题面、生产版本、test patch hash 和 selector 元数据相符，确认原生任务与旧目标非别名。完整运行时投影独立重建仍缺原加载器从 test patch 派生的文件路径元数据；未通过重读隐藏测试或参考答案补全。该限制只缩小独立审计覆盖，不删除任何 FAIL 分数或改变执行有效性。旧审计及原 overlay 的 hash 保持不变。

2026-10-29 的 Astra / low 三臂也已完成，全部目标失败、回归通过且清理完成，阶段共 484.23 秒。三个 diagnostic 的实际模型及 low 参数均完整捕获：

| 条件 | 求解请求 | 输入 / 输出 tokens | 诊断秒 | 送达请求 / 观测请求 |
|---|---:|---:|---:|---:|
| source 完整成功 diff | 19 | 301,958 / 2,252 | 143.23 | 19 / 19 |
| source 原始卡片 | 14 | 222,395 / 2,325 | 126.07 | 14 / 14 |
| 本轮全新 none | 12 | 178,564 / 1,837 | 112.57 | 0 / 12 |

本轮共 45 次请求、702,917 个输入 tokens、6,414 个输出 tokens。两个记忆条件均从首请求开始送达；两项机制比较共享本轮一个物理 none，总共三次执行、一个既有任务。source/capture 已发生在旧 source 执行中，本轮没有重计。

逐臂可比性审计（`artifacts/rsi-memory-v1/reports/current/sign-abs-astra-low-comparability-audit.json`）确认新旧任务资产指纹相同；排除 run-specific request context 后，固定评测语义也完全相同。正文、source/history、完整预算、agent image 与 offline/local-tools 控制相同，封存文件的 hash 核对通过。模型 profile 与 LOW 适配支持改变，封存 execution helpers 中的 `profiles.py` hash 也不同，故这些核对不代表完整实现相同。两种 reader 配置各只有一块同任务对照，目前均无完整目标收益；不能据单块结果推广为更强模型或记忆机制普遍无效。详见[本轮重跑记录](research/2026-10-29-sympy-sign-abs-astra-low-rerun.zh.md)。

研究用量账本（`artifacts/rsi-memory-v1/reports/research-cost/research-usage.zh.md`）按实际模型、effort 与阶段角色分组，去重后纳入 36 个已终止 runtime run，其中包括 3 个独立 writer。已知小计为 572 次请求、12,249,560 个输入 tokens、120,976 个输出 tokens；46 个模型阶段中 45 个有用量记录，第一次 source 基础设施故障的用量仍未知。两个旧未启动单元也不补零，因此没有完整总用量。记录的 phase wall 合计 4,890.51 秒，另列 campaign wall 5,414.60 秒，二者范围不同，不能相加。source/capture 和共享 none 均按实际 run 计一次，失败与拒绝输出的用量保留。账本不计算美元，历史 Pandas 与未记录的准备/人工分析单列在统计范围之外。

当前阶段判断与后续准入建议见[sign/Abs 三臂结束后的决策](research/2026-10-27-rsi-memory-decision-after-sign.zh.md)。尚未执行真实完整 RSI 外层闭环，也没有机制达到最终积累学习目标。

尚需完成：

- 找到能区分候选的真实迁移收益信号；首批 source 与合法经验已形成，现有 target 对照尚无正收益。
- 根据有效执行结果校准真实任务难度，扩大到独立任务族。
- 受约束 RSI 候选提出、筛选和与简单搜索的成本比较。
- 候选在多模型、实际 effort 上的配对验证。
- 在线积累、过期或冲突处理、旧能力只读探针和独立最终确认。
- 最终结果矩阵及全部尝试账本，含无效和负面结果。
