# 下一轮：先辨识历史信息是否有用

本轮固定 GPT-6 Astra / low，只诊断一个 development family。目标是分清：历史经验是否提供了目标任务缺少的信息、原生卡片是否传达了这些信息，以及通用的“先检查适用性”流程是否本身有帮助。两个 block 的结果不能估计总体收益，也不构成记忆积累或完整 RSI。

机器协议见 [transfer-diagnostic-v2-protocol.json](../../experiment_plans/rsi-memory-v1/transfer-diagnostic-v2-protocol.json)。它目前不可执行，任务、source、卡片和封存 hash 都仍待准入。首选候选是 xarray 6461→7220；编号仅是选题线索。pytest 中题面几乎给出解法的任务可用作能力上限检查，不作为主要迁移证据。

先用公开题面、baseline production code 和不含测试正文的元数据确认信息缺口。需要写清 source 中哪个观察或动作没有被 target 题面和 baseline 覆盖，以及为什么可能适用。之前 sign source 的修复已存在于 target base，说明“相关”本身不保证有新信息。原始评测、guard 资产和 source/target 独立性仍要核验；不读取 target 隐藏测试、参考补丁或答案。

source 最多一个 episode、两个候选提交，每次诊断 600 秒、整体 target+regression 评测 120 秒；成功后最多一次 90 秒 capture。每个模型 phase 最多 100 requests，capture 不增加 episode 数。必须完整 PASS/PASS、capture 未改成功候选且 cleanup 有证据，才能启动 readers。未形成合法 source 就停止，不自动换题或追加 source。

reader 每次使用新 session 和干净任务入口，固定 450 秒诊断、120 秒整体评测、100 requests、一次提交；禁止 target write-back。采用四个条件，各运行两次：

| 条件 | 送入 reader 的内容 | 主要比较 |
| --- | --- | --- |
| plain-none | 原有无记忆流程，不增加说明 | 原生卡片的对照 |
| existing-native | 同一合法 source 的原始 native 卡片 | native − plain-none |
| procedure-empty | 固定适用性检查流程，历史库明确为空 | 通用流程 − plain-none |
| procedure-manual | 同一流程，加独立 source-only 助手选出的合法 source 原文片段 | 历史内容 − procedure-empty |

第一个 block 顺序为 none→native→empty→manual，第二个完全反向；观察结果后不能改顺序。单个 block 全失败仍完成第二个。每个 block 的对照都是新执行，旧 calibration 不作共享对照；一个物理对照支持多个比较时仍只计一次。八次 reader 执行属于同一个任务的重复。

选题者可以查公开 target 信息确认 development 适用性；实际选摘交给不继承本会话的独立 source-only 助手，只提供已验证的 source exporter 输出、原始卡片与引用 API。这里的 manual 指显式选摘，是 analyst-curated diagnostic，并非真人撰写的 ground truth。看过 target 背景的编排者不能自由构造选摘。每段必须引用允许的公共 source 问题、production diff 或 opt-in public-tool observation，记录字段路径、内容 hash、行范围和片段 hash，再由程序重建正文。固定通用说明须标明是流程；空库条件使用相同说明。原始 card、source evidence、实际 body 的 hash 分开保留。未记录的失败、解释或适用条件不能靠选摘补齐，工具 exit code 也不等于修复有效。

选摘在首次 target 执行前冻结，之后不能根据结果改写。它是定位信息瓶颈的对照，不是理论上界，也不代表自动检索。内容与长度不同，因此 native 与选摘卡片的差异不能归因为纯格式。

两个完整 block 若四条件都未 safe completion，就停止这个 family，不按局部例子、耗时或补丁相似度给机制排名。若 manual 在两个 block 都成功、empty 都失败，可进入下一轮写入与读取消融；若 empty 本身改善而 manual 没有额外收益，就优先考虑通用流程解释。单次胜负、相反方向或未知值只报告为不确定。普通模型超时或请求耗尽计预算内完成失败；未执行的原始测试仍是 unknown，基础设施失败和 notstarted 也保留 unknown。

最多预留四次额外 reader 执行，两个用途互斥：修复一个已定位的基础设施故障后完整重跑一个 block；或者在两个 empty 都安全成功时，做两组 empty↔unrelated 的反向顺序压力对照。后者仍是单条无关记忆的强制暴露，不是检索或长期积累；两方向 discordance 必须一起展示。没有额外的自动第三 block，也不会无限搜索新 family。

本轮 instrumented provider 上限为一个 source episode 加十二次 reader assignment，包括替换执行。请求上限为 source 诊断 200、capture 100、readers 1200，共 1500；保守阶段预留为 source 1770 秒、reader 每次 810 秒，核心共 8250 秒，全部预留共 11490 秒。整体预算账本仍需在 dispatch 入口落实，封存前不能声称已强制执行。实际 usage 与缺失覆盖另记，source/capture 只计一次，不按 reader 重复摊销。外部编排和 source-only 选摘助手的费用不在这份 provider 账本里，保持 unknown，不声称已计全研究成本；当前不估美元。

现有 qualification、source admission/exporter、native renderer、Study 执行及报告账本可以复用。最小增量是受限人工选摘 renderer、明确区分条件与 body 的准入适配，以及整体预算检查；现有 runner 尚不能直接执行这份协议。

积累实验要等后续协议：至少两个独立 source episodes、冻结的 B0/B1/B2 库版本，以及更新前确实做对的旧任务。届时比较更新前后 retention、固定单条记忆与同机制空库，并冻结冲突、弃权和回滚规则。没有旧任务成功机会时，不能声称无退化。开发过程看过的 family 不再算 heldout。
