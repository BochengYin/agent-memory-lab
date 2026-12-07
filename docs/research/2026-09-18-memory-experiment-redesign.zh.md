# Agent Memory Lab 实验重设计讨论稿

日期：2026-09-18。依据：当前含未提交改动的工作树、已有 learning-v1 artifacts、本文链接的一手研究。本文是研究与规划，没有执行新模型调用或实验，也没有修改现有协议。时间、规模和阈值建议均待小样本校准。

用户的目标是：让 coding agent 把过去的经验积累成外部记忆，提高未来任务的成功率或降低完成成本，同时控制原本通过的、不相关测试发生回归的风险。

## 当前实现与目标的关系

当前设计以完整 MemoryMechanism 为比较单位，包含 capture、storage、retrieval、update、maintenance、instructions、tools、skills 和 hooks。这个设计能比较产品配方的整体表现；定位某一组件的作用需要另建消融实验。依据：[设计目标](../design.zh.md#目标)。

| 实现 | 存什么 | 如何读写 | 实验地位 |
| --- | --- | --- | --- |
| NoneMemoryMechanism | 无外部持久记忆 | 不安装记忆贡献 | 当前矩阵的无记忆基线 |
| AIWikiNoRouterMemory | repo `ai-wiki/**` 与隔离 home 的记忆 | managed instructions、skills、受控 CLI；主线程读取与写回，当前 profile 没有 hooks | 当前矩阵正式比较的机制 |
| SelfImprovementLoopMemory | `.learnings/**` 与 `PROMOTED.md` | 开场提示、prompt 提醒、shell 错误提醒；agent 决定读写 | 当前矩阵正式比较的机制；自动生成新 skill 已禁用 |
| SeededReadonlyMemoryMechanism | 带来源的只读预置材料 | workspace overlay | 已实现的诊断参考；未进入当前完整生产矩阵 |
| SyntheticSetupMechanism | 人工构造状态 | 确定性挂载与 overlay | 测试装置，不衡量真实记忆学习 |
| SessionExtraction / Chat2Skill | 尚无经验证的完整集成 | 文档讨论 | 不应列为已完成的实验方法 |

来源：[当前三组矩阵](../../src/agent_memory_lab/experiment_orchestrator/learning_production_planner.py)、[AI Wiki 与 Self Improvement 的配方](../design.zh.md#aiwikinoroutermemory)、[memory implementations](../../src/agent_memory_lab/implementations/memory_mechanisms)。

## 重跑前需要解决的测量问题

1. **成功经验缺少统一提炼。** `learning_evaluation.py` 在 target 与 regression 都通过后直接返回 `capture=None`；专门 capture 发生于重试后仍 unsolved 的路径。机制在普通任务中仍可能自主写入，但这不保证“失败多次后终于成功”的经验得到相同质量的采集。新的实验应分别记录 success-after-failure、first-try success、unresolved failure；第三类只产生带未验证标记的诊断假设或失败规避条目。[代码](../../src/agent_memory_lab/experiment_orchestrator/learning_evaluation.py)
2. **生产读取观测不可用。** `learning_production_source.py` 构造候选时显式设置 `memory_use_observed=False`。下游 reducer 把这种情况归为 UNKNOWN。已有状态中的 recall/application 为 0，不能解释成“记忆未被使用”。[生产投影](../../src/agent_memory_lab/execution/learning_production_source.py)、[reducer](../../src/agent_memory_lab/experiment_orchestrator/learning_evaluation.py)
3. **N+1 不是可靠的迁移目标。** 当前 trace 只观察 `source.task_position + 1`，而数据中有显式 `pair_map`。例如 Django 的 `exp-14017` 在位置 1，其配对 `rel-32450` 在位置 9。应按 source→target 关系观察，另测间隔长度，避免把不相关的下一题当作 recall 失败。[Django 元数据](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-django-16/private/source_metadata.json)
4. **现有 planner 拒绝子集。** 完整矩阵是 2 agents × 3 methods × 45 positions，共 270 个 task positions、最多 810 次 diagnostic attempts。快速筛选需要单独版本的 probe suite/planner，不能把删题后的结果混入 learning-v1。[planner](../../src/agent_memory_lab/experiment_orchestrator/learning_production_planner.py)
5. **反复修复后的全量重跑不构成独立重复。** adapter、gateway 或 protocol 改动后，应先通过针对性的复现与端到端小样本。正式比较需要固定整套版本和配置，避免把不同基础设施版本的结果合并为机制优劣。

## 为什么现有实验会跑几天

已检查的 `closed-loop-78ae7c-20260827/cycle-0014` 状态有 24 planned / 23 started / 9 complete / 14 partial / 1 not-started，147 completed positions。包含活动 partial 的阶段投影累计 337 diagnostic attempts、agent 约 25.71 小时、evaluation 约 9.12 小时。这里是跨 lane 的阶段时间之和，不是墙钟时长，也不包含所有未被阶段投影记录的开销。

只统计已完成 positions 的评测阶段，约 30,111 秒中 Django 占 29,037 秒，即约 96.4%；部分 Django 单次阶段约 875–894 秒。其余场景的评测成本明显更低。14 个 cycle 还出现大量 close、agent execution、no-progress 等 partial。详细统计与口径见[运行审计](2026-09-18-learning-runtime-audit.md)。

优化顺序建议：

1. 冻结版本，先复现并解决会让整个链条失效的 runtime 问题；不要用完整矩阵做每次修复的 smoke test。
2. 用短 source→target episodes 筛选机制，先选已有 evaluator 路线中评测较快的任务，单独维护慢测试轨道。最终确认必须覆盖先前排除的任务类型。
3. source 经验只生成一次，冻结成带来源的记忆库；第一轮不同读取策略共用同一份记忆。在线写入的端到端成本留到后续测量。
4. 第一轮 target 每题一次提交，保留模型内部工具调用与可见测试；把对 hidden evaluator 的二次修复机会留给单独的 recovery 指标。
5. 预热已有镜像和只读依赖，按任务、环境、测试计划的精确 hash 缓存安全可复用的静态准备。任何候选代码变化都需要对应的真实评测。
6. 保留现有 unchanged-candidate 精确评测复用；不要把它算作尚未实现的新优化。若加测试选择，只能用于开发筛选；每个纳入比较的最终 patch 仍须运行完整的既定 target+regression 集合。
7. 先量化每阶段 p50/p95，再为 fast suite 设置更短预算。合法的长测试不能被当成 agent 无进展。超时、不可评测和基础设施失败单独报告。
8. 不依赖增加同 provider 并发获得首轮加速。已有 provider 隔离先保留；独立 episodes、只读准备和适合并行的本地评测可在资源验证后并行。

## 如何处理 effort

建议以同一个 agent/model 的 **low reader effort** 做机制初筛，同时为 source 生成和提炼保留明确、独立、计费的预算。把三个角色分开记录：source solver、memory writer、target reader。首轮若固定 writer，其结果只回答 reader 读取固定记忆后的表现；不能据此宣称整个 low-effort 自学习系统有效。

当前 runtime 不能只改一个 YAML：Claude 分支让 diagnostic/capture 共用同一个 gateway profile，代码注释称冻结 CLI 对两个 effort flag 的已观测 provider 参数相同；Codex 分支则将 diagnostic=`medium`、capture=`low` 写死。因此新 suite 必须让参数贯穿配置、CLI、gateway、manifest，并验证实际请求承诺。不能仅凭 UI 或字符串 low 判断推理成本已经降低。[runtime 映射](../../src/agent_memory_lab/experiment_orchestrator/learning_production_runtime.py#L89)

第一轮 low 的结果只适用于该配置。若所有组几乎都做不出，或都轻易做出，应调整开发集难度或 effort 后重新冻结筛选配置。候选方法最终要在目标使用 effort 上做配对确认；降低 effort 不保证方法排名保持不变，也不保证总耗时更低。

## 把 memory 拆成可单独检验的组件

写入侧问：从哪些证据中提炼什么知识，它的适用范围和可信程度是什么。读取侧问：面对当前任务或错误，选哪条、何时提供、如何约束应用。长期累积再增加失效与更新策略。

| 变量 | 最小候选值 | 第一轮是否展开 |
| --- | --- | --- |
| 采集时机 | 每题；失败后成功；相关错误重复出现 | 先固定为已验证的失败→成功 |
| 经验来源 | 最终结果；可见动作与反馈；失败/修正对照 | 固定来源后比较表达 |
| 写入准入 | 全部；source 测试确认；加入适用范围检查 | 先用人工核验的诊断库 |
| 内容表达 | 最终摘要；带前提的经验卡；步骤型 skill | 先摘要 vs 经验卡 |
| 存储组织 | Markdown；索引；向量；关联图 | 先用简单文件和可枚举 ID |
| 作用域 | 全局；repo/version；模块/符号/症状 | 第一版就携带范围 |
| 检索选择 | 全量；人工指定；规则；相似检索；agent 自选 | 先指定上界，再自动选择 |
| 读取时机 | 任务开始；进入相关代码前；第一次相关失败后 | 第二阶段比较 |
| 注入方式 | 直接内容；目录+按需读；工具返回 | 与触发时机分开记录 |
| 维护方式 | 只追加；去重；失效撤回；容量控制 | 在线积累阶段再展开 |

Markdown、RAG、hooks、skills 属于不同维度。一个机制可以同时使用它们。Pi 的 `before_agent_start`、`context`、`tool_call/tool_result` 能提供不同注入时机；`agent_settled` 可以提供停稳事件，但测试是否成功要由 evaluator 判断。Pi 的持久化 custom entry 与进入上下文的 custom message 也是两个不同动作。[Pi 官方接口](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md)、[研究笔记](2026-09-18-pi-memory-mechanisms.md)。

应先在现有 harness 内验证这些受控实验是否容易实现。更换到 Pi 会同时改变 agent 工具、上下文管理和执行行为，属于额外变量；可以后续做兼容层或小型实现验证。

## 什么时候值得 accumulate

“很多次 trial-and-error 后成功”可作为采集优先级。它只能说明 source 任务里有值得检查的经历，不能自动证明最终方案可迁移。耗时也可能来自权限、网络、环境故障或错误测试；把这些写成普遍 coding 规则会增加噪声。

建议每条候选经验保留：

```text
memory_id / version / source_task / source_commit
trigger: 何种症状或代码条件下考虑使用
scope: repo、版本、模块、前置条件
failed_approach: 可观察的尝试与失败
correction: 后来发生的具体变化
explanation: 可检验的解释；推断需明确标注
validation: 当时可见检查 + evaluator 的允许发布状态
preserve: 哪些既有行为不能改变
do_not_apply_when: 反例与不适用条件
status: candidate / source-validated / stale / retired
```

source-validated 只表示该经验来自一次经过验证的 source 结果。transfer-validated 应独立记录在开发集上的证据，不能直接升级为对所有任务有效的规则。未解出的任务可以记录被证伪的路径或尚未确认的假设，不能把猜测标成正确修复。无需保留模型私有思维链；可观察的工具动作、代码改动、可见反馈和允许发布的测试状态足以构造此实验。

记忆的收益需要对照：同一个 target 初始代码、相同 agent/model/effort 和预算，有该记忆与无该记忆时，是否更容易安全完成、是否更快、是否少走已知错误路径。模型自报“这条记忆很有用”仅能作为辅助记录。

## 第一轮：先验证收益，再拆写入与读取

下面是建议的顺序，不把所有维度做笛卡尔积。

**阶段 0：运行与可观测性验证。** 用一条 source→target 小流程确认：成功后可采集、跨 session 保存、读取/注入事件可查、target 与 regression 能分别判定、超时能正常清理。所有资源和输出固定身份，输出失败时不自动扩大到全量重跑。

**阶段 1：固定记忆内容，判断这个任务集是否能测出收益。** 从原始 pair_map 预选 4 个 source families，形成 8 个 target：4 个 related、2 个 unrelated、2 个表面相似但前提不符的反例。筛选时检查 source-target 的时间方向、共享 PR、重复 patch 和答案重叠，区分近乎同题复现与真正迁移；source 证据在设定的 target 开始前已经可得。反例需要单独审核，不能仅用随机不相关任务代替。使用一个固定 agent/model，三个条件：

| 条件 | 注入内容 | 回答的问题 |
| --- | --- | --- |
| A | 无记忆 | 基线能力和成本 |
| B | 人工按事先定义的任务关系提供匹配记忆；无匹配时不提供 | 理想选择下的受控收益上界 |
| C | 同格式、近似等长但不适用的记忆 | 错选记忆导致的干扰风险 |

B 的选择只基于 source 证据与预先声明的关系；不能根据 target 的 hidden 测试结果挑卡。人工指定是 diagnostic oracle，不能与自动检索机制混称生产排名。B 在 unrelated 上不注入，因而在这些任务上与 A 相同；这只代表理想拒绝注入，不能证明自动选择器会拒绝不适用记忆。C 的故意错配是压力条件，也不能代表自然检索错误率。后续必须把自动选择器放到同一套 unrelated 与反例任务上实测。自动检索阶段需另加常识性通用提示或空库条件，检查多给一段建议文本本身的作用。

这个首轮有 8 × 3 = 24 个 target rollouts，每个只向 authoritative evaluator 提交一次候选；一次 rollout 内仍允许多次模型调用、工具操作和可见测试。target agent 预算若暂定 5 分钟，24 次最多贡献 120 分钟 agent 阶段和。另为 4 个 source、写入、评测和清理分配预算，整体以 4 小时为首轮上限目标，实际开始前依据预热评测和 source 成本估算；预算不足时先缩为 2 families、12 个 rollouts，不延长成跨日全量任务。这是规划预算，不是速度承诺，也不是统计可靠性承诺。

source 若已有合法可读、经验证的经验材料，可冻结复用；现有 payload-free activity 日志不能还原语义轨迹。材料不存在时，需要单独的 source 采集，不得从未来 target 答案或 hidden tests 填补记忆。source 生成一次的成本与摊销后的 reader 成本都需报告。

若 B 没有显示任何收益，先检查 task 难度、迁移关系、记忆内容、实际曝光和预算；少量样本中的零提升不能证明记忆无效。若 C 产生明显伤害，读取的范围检查和拒绝注入就成为优先实验因素。

**阶段 2：分开测试读取时机与选择器。** 阶段 2a 固定记忆 ID、正文、长度和注入通道，只改变开始时注入、进入相关模块前注入、第一次相关失败后注入。记录触发是否发生，按全部分配任务比较，避免仅分析触发成功的样本。进入相关模块前可以预防错误；第一次失败后读取可能节省无关注入，却无法改善本来不该发生的首次错误，两种成本要分开。阶段 2b 固定时机、候选库、最大条目数、token 预算与内容注入通道，再比较范围/词法选择、相似检索、agent 自选，并测实际错选及拒绝注入率。若比较目录自读与直接正文注入，应单列为 discoverability/注入形式实验；不能把这些同时变化的配方解释成纯时机效应。

**阶段 3：固定读取，比较写入。** 对完全相同的 source 证据比较：最终成功摘要、失败/成功对照、带适用条件和反例的经验卡。使用相同 token 上限，并检查实际长度差异；必要时增加长度匹配对照，同时报告自然长度下的效果与成本，避免把信息量更多解释成结构更好。严格隔离数据，避免某组看到更多 source attempts 或额外的标准答案。提炼方法的额外模型调用计入成本。可以加入“不做独立总结，直接保留允许使用的动作记录”作为更强的简单基线。

**阶段 4：在线积累。** 只将筛选后的 1–2 个机制与 none、固定库条件进入长序列。分别观察新记忆条目增长、去重/失效、token 预算和性能变化；在事先固定的 checkpoint 用独立探针检查旧能力。探针运行关闭写入，防止测量改变记忆。开发探针用于迭代；最终确认集在配置冻结前保持未查看。最后再在第二个 provider、更高目标 effort、Django 慢测试和长距离迁移上验证。

## 主指标与因果解释

三个风险分开计算：

| 指标 | 定义 | 用途 |
| --- | --- | --- |
| SafeSuccess | 所有既定 target tests 和 regression tests 同时通过 | 首轮主要收益指标 |
| PatchRegression | 至少一个本来通过的既定 regression test 变失败 | 用户直接关心的无关功能破坏 |
| NegativeTransfer | 配对条件下 baseline 成功、memory 失败 | 捕捉记忆干扰；与模型随机性结合解释 |
| Retention / interference | 相同探针对不同阶段 memory snapshots 的表现 | 观察累积后旧能力是否变差 |
| 成本 | agent、writer、retriever、evaluator、setup、cleanup、等待的时间和调用量 | 识别真实加速与成本转移 |

同时报告“多少个 patch 有回归”和“多少个测试出现回归”，避免大量容易测试稀释少数受损任务。对无法评测或基础设施中断的任务报告独立覆盖率和原因；预先固定意向评估口径与有效评测口径，不能通过排除困难失败获得更好分数。相同模式的基础设施故障连续出现时停止批次，用具体复现修复。

对安全性的确认，应在事前确定容许的 regression-rate 差异，再估计配对差异及其不确定性。首轮可以用“发现额外回归即调查”的工程筛选规则；24 次测试中的零回归不能证明长期风险没有增加。共享 source 的多个 targets 存在相关性，统计时按 source family 聚合或重采样。重复 runs 应随机交错条件顺序、固定模型版本及预算，并记录 provider 限流和缓存状态。没有 seed 接口时，不应宣称完全相同随机性。

最小事件集建议为 `memory_candidate_created`、`memory_admitted`、`memory_selected`、`memory_exposed`、`memory_superseded`，绑定 task ID、memory ID/hash、scope 版本、触发类型、时点、token 数与 evaluator 结果引用。文件可见、文件读取、内容进入模型上下文和改动是否受其影响是不同层级；后者只能结合动作证据与配对消融推断。继续保留 UNKNOWN，不能为了好看补成 0 或自报成功。

## 一手研究给出的约束

- [SWE-ContextBench](https://arxiv.org/html/2602.08316v1) 已是本仓库的数据来源。其 oracle summary 在 headline resolved 上优于 baseline，但 PASS_TO_PASS task 表现较低；两列分母和含义不同，本文不会把它们乘成联合通过率。应直接计算 SafeSuccess。
- [ReasoningBank](https://arxiv.org/html/2509.25140) 与 [ExpeL](https://arxiv.org/html/2308.10144) 支持将成功/失败提炼和读取分别研究。其环境、反馈与额外推理计算不能直接转成本文的预期收益。
- [Memory Transfer Learning](https://arxiv.org/html/2604.14004v1) 比较具体轨迹、流程、摘要和抽象 insight，明确讨论 negative transfer。抽象程度与适用范围值得作为独立变量。
- [ACE](https://arxiv.org/html/2510.04618v3) 提供条目化更新与整理思路。其主要证据不等于 coding 的无关测试回归保证。
- [SWE-Bench-CL](https://arxiv.org/abs/2507.00014) 提供顺序任务、迁移和遗忘的评估思路；[DreamBench-SWE](https://arxiv.org/abs/2608.20664) 用跨会话软件任务测量记忆干扰、过期知识等问题。后者也明确限制对机制优越性的结论。

具体论文比较与局限见[相关研究笔记](2026-09-18-coding-agent-memory-related-work.md)。目前没有一手证据足以保证某种通用机制既持续积累收益又永不增加 coding regression。

## 下一次实施的边界与验收

优先做四件事：

1. 新建独立 probe suite/plan，支持显式 source-target edges、小规模子集、独立 source/writer/reader 预算与总墙钟上限。
2. 接通可靠的 selected/exposed 事件与 UNKNOWN 口径；把 capture 绑定到经过 evaluator 确认的结果，并覆盖失败后成功。
3. 复用镜像、隔离、候选快照、target/regression evaluator 和安全清理，完成 stage 0 小流程，再运行预先冻结的 A/B/C 筛选。
4. 生成逐任务配对表，能看出改善、退化、无变化、不可评测，以及每阶段成本；先解释差异，再增加方法或任务。

本轮尚待用户选择的事项：第一批结果的时间预算；最终希望确认的 agent/model/effort；最终 regression-rate 不劣效界限。本文先提出 2–4 小时的小型诊断目标，没有以这些假设启动执行。
