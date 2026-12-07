# Pi 的记忆机制：用于拆实验，不作为效果证据

检索日期：2026-09-18。范围：Pi 官方仓库与文档；本次不运行模型、不修改实验代码。

## 结论

这里将用户所说的 Pi agent 理解为 Mario Zechner 发起的 Pi coding agent。原官方地址 `badlogic/pi-mono` 当前重定向到 `earendil-works/pi`。以下引用使用重定向后的官方仓库；文档取自可变的 `main`，落地实现时需要固定版本与 commit。此次核实的是工程接口，并没有找到这些接口本身能降低 coding regression 的对照实验。不能把“Pi 支持 hooks”当成“Pi 已证明某种长期记忆有效”。[官方仓库](https://github.com/earendil-works/pi)

最值得借鉴的是把**持久化、筛选、读取、注入和执行时机分开**。用户提出的“识别有用记忆”和“什么时候读取”是两条主线；为了定位因果，还应拆开“记忆是否正确、在哪些任务适用、读取后以什么形式影响行为”。以下实验建议是针对本项目的推论，并非 Pi 文档声称的效果。

## 已核实的工程机制

| 机制 | 官方行为 | 在实验中对应的变量 |
|---|---|---|
| `before_agent_start` | 收到 prompt 后、agent loop 前，可注入消息或修改该轮 system prompt | 开始任务时读取 |
| `context` | 每次 LLM 调用前，可修改消息副本 | 按当前状态选择记忆、控制有效上下文 |
| `tool_call` / `tool_result` | 调用前拦截；执行完成后可修改结果 | 按文件、命令、错误触发；注意这是载入机制，效果待验证 |
| `agent_end` / `agent_settled` | 前者表示低层运行结束；后者才表示自动重试、压缩重试、排队续跑均已结束 | 定义采集边界；两者都不等于任务通过 |

这些是 TypeScript extensions 的生命周期事件，不是独立的记忆算法。核验来源：[官方 extensions 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md)。

另外四组接口提供了很清楚的实验对照：

- **常驻规则**：Pi 在启动时加载全局、父目录和当前目录的 `AGENTS.md` / `CLAUDE.md` 并组合。这相当于始终注入的一种实现，适合作为简单基线。[coding-agent README](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/README.md#context-files)
- **按需技能**：启动时只把技能名和描述放入上下文；需要时再读取完整 `SKILL.md`。官方明确承认模型不一定会自动读取。因此“有 skill”与“读取了 skill”必须分别记录。[skills 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md#how-skills-work)
- **存储与曝光分离**：session 的 `custom` entry 可以保存扩展状态而不进入 LLM 上下文；`custom_message` 才进入上下文。保存成功不是 retrieval 成功，更不是利用成功。[session-format 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/session-format.md#customentry)
- **会话压缩**：compaction 压缩旧消息并保留近期消息；`session_before_compact` 可以提供定制摘要。分支摘要则保存离开分支的相关上下文。这解决的是会话内连续性；跨任务迁移收益仍须另测。[compaction 文档](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md)

官方 `claude-rules.ts` 示例只是在 session 开始扫描规则文件，在每轮开始把文件目录列给 agent，再由 agent 决定读哪些文件。它没有实现“规则的有效性学习”。这正好展示了一个可分解的系统：索引构建、索引曝光、自主选择、文件读取。[官方示例源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/examples/extensions/claude-rules.ts)

## 建议采用的实验理论分解

不要把“Markdown memory、RAG、hooks、skills”并列成四种互斥方法。Markdown 是载体，RAG 是检索流程，hook 是触发/注入接口，skill 是可检索的程序性知识包；一个系统完全可以同时包含四者。

把每个实验臂记录成以下参数组合，即使第一版只实现其中少数选项：

| 维度 | 最小可对比选项 | 要回答的问题 |
|---|---|---|
| 观察来源 | 最终结果 / 工具动作与测试结果 / 有序尝试轨迹 | trial-and-error 的哪些信息有贡献？ |
| 写入触发 | 每个任务 / 失败转成功 / 相同错误重复出现 | 何时值得付出提炼成本？ |
| 写入筛选 | 全部保存 / 测试验证 / 再经过范围检查 | 降低噪声是否改善迁移？ |
| 表达形式 | 最终方案 / 失败原因与修正对照 / 可执行步骤 | 真正有用的是答案、因果还是流程？ |
| 适用范围 | 全局 / 仓库与版本 / 文件、符号、错误签名 | 如何防止正确记忆用错地方？ |
| 读取决策 | 全量注入 / 描述索引自主读取 / 规则触发 / 相似检索 | 哪个选择器能减少无关曝光？ |
| 读取时机 | 任务开始 / 首次进入相关代码 / 首次相关失败 | 太早污染上下文，还是太晚错过帮助？ |
| 注入形态 | 建议性证据 / 常驻规则 / 工具返回 / 按需技能 | 同一知识以不同约束强度注入有何影响？ |
| 更新策略 | 只追加 / 去重合并 / 失效撤回 | 累积到一定规模后是否恶化？ |

Hook 只能直接改变其中的“触发时机”和“注入路径”，不能替代写入筛选、作用域或正确性验证。实现 hooks 是测量这些因素的工具，不应该预先被当成最佳实验臂。

## “多次试错后成功”应怎样变成记忆

多次试错是值得检查的信号，不是有用性的标签。最后一次成功也可能依赖偶然状态、跳过了测试、顺带改动了别处，或者只适用于一个版本。建议只从可观察的动作、diff、错误和测试结果提炼，避免依赖模型私有 reasoning 内容。

一个最小记忆卡可以包含：

```text
trigger: 遇到什么代码/症状时考虑此卡
scope: 仓库、版本、模块、前置条件
failed_attempt: 尝试了什么；可观察的失败结果是什么
correction: 改了什么，哪些证据支持其有效
guard: 容易被误伤的行为；已验证的检查项
do_not_apply_when: 反例或不适用条件
provenance: 来源任务与当时代码快照
status: candidate / validated / stale
```

“失败原因”若只是模型推断，要明确标注，不能与测试观察混写。采集阶段只允许使用当时可见的反馈；不能把 hidden evaluation tests、未来任务答案或评测器内部信息写入 memory。

通过 source task 的测试，最多证明记录与这一次成功相容。是否有用，需要冻结 memory 后，去新任务测量：同样预算下是否更容易完成相关任务，以及原来通过的、不相关行为是否更容易失败。

## 避免巨大矩阵的分阶段消融

下面是顺序筛选，不是把所有维度做笛卡尔积。每阶段预先确定任务、预算和停止规则；只把候选优胜者送入下一阶段，并在独立保留集确认，避免在开发集上反复选优。

1. **先验证知识是否有用**：从已有训练轨迹建立一小份冻结的人工核验记忆。对新任务比较无记忆、精确匹配记忆、故意不匹配但同长度的记忆。人工核验只看训练证据；精确匹配用预先定义的任务标签，不能看测试结果选卡。这个阶段是受控上界，不代表自动检索效果。
2. **固定知识，测试读取策略**：同一记忆库、同一 top-k/token 上限，比较任务开始注入、按描述自主读取、由可观察文件/错误事件触发读取。记录“是否曝光、是否读到、是否实际用于动作”的差异。
3. **固定读取，测试写入策略**：用相同来源轨迹，比较最终成功摘要与包含失败/修正/适用范围的记忆卡。这样才能判断 trial-and-error 信息本身有没有增量。
4. **最后才测在线累积**：让胜出方案在连续任务中增长，观察容量、冲突、陈旧知识以及读取成本。此时再加去重和失效机制，不必第一轮就实现完整自学习系统。

建议配对覆盖三类新任务：正相关的迁移任务、明确不相关的任务、外表相似但关键前提相反的反例任务。只测正相关任务会高估收益，也无法回答用户最关心的 regression。

## 最少需要保留的观测量

- `candidate_created`、`candidate_validated`、`memory_selected`、`memory_exposed` 分开计数。
- 每次选择记录 task / memory ID、时间、触发事件、检索分数、token 数、来源及作用域版本。
- 目标任务通过率与不相关测试回归率分开报告；目标失败不能自动视为“记忆导致 regression”。
- memory 的效果用相同初始代码与任务的有/无记忆配对比较；模型随机性通过预先固定的重复策略处理。
- 总耗时包括提炼、检索、LLM、工具执行、环境准备和评测；单独计入读取引入的延迟。
- 对错误/文件触发策略记录触发覆盖率与触发精度。没有正确触发和注入后的误用，需要不同修复。

这些记录可以先在现有 Claude/Codex harness 内实现。是否切换到 Pi 应由可控性和投入决定；目前没有证据表明为了验证此研究问题必须换 agent harness。
