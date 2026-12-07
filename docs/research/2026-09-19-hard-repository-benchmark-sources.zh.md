# 更复杂的仓库任务：benchmark 一手资料核查

核查日期：2026-09-19。本文只做选题研究，没有启动实验。优先结论是：**先回到已经接入的 FeatureBench Pandas Level 1，再决定是否增加新仓库。** 当前合成题的满分不能说明真实仓库都太简单；也不能由某个仓库的一道简单题推出整个仓库太简单。

本地 [long-v1](../long-v1.md) 已明确把 `featurebench-pandas-large-3` 定位为“更少、但更大的 feature tasks”，与 Django 16、SymPy 10、Sphinx 16 条 SWE-ContextBench 任务一起纳入 45 个位置。三道 Pandas 题已有固定版本和 evaluator 路由，接入成本低于新 benchmark；每题代码状态会重置，不能把这个现成序列称为持续开发同一个工作树。

## FeatureBench 提供了仓库级的复杂度证据

以下数据来自原论文 Appendix E 的 Tables 12、15、16。复杂度列是**该仓库在 FeatureBench 中的任务平均值**，并非整个仓库规模，也不是本地所选三道题的统计。两列完成率分别使用当时的 Codex + GPT-5.1-Codex **medium**、Claude Code + Opus 4.5；只能作历史选题证据，不能预测我们当前模型最低 effort 的成绩。[FeatureBench 原论文](https://arxiv.org/html/2602.10975v1)

| 仓库 | 平均待实现代码行 | 平均涉及文件 | 历史 Codex 完成率 | 历史 Claude Code 完成率 |
|---|---:|---:|---:|---:|
| Pandas | 1522.9 | 19.2 | 10.0% | 5.0% |
| Sphinx | 1025.9 | 18.3 | 20.0% | 10.0% |
| SymPy | 979.6 | 25.2 | 16.7% | 0.0% |
| MLflow | 732.9 | 16.9 | 28.6% | 24.5% |
| xarray | 847.8 | 15.8 | 0.0% | 0.0% |

FeatureBench Level 1 从现有仓库抽去目标功能，要求重新实现，并以 F2P 与 P2P 同时通过为完成条件；Level 2 是从头实现。论文全量任务的总体均值为 790.2 行、15.7 个文件，说明复杂度来自所选任务，而不只是仓库名字。[任务构造与指标](https://arxiv.org/html/2602.10975v1#S3)

**对我们的推断：** Pandas 最适合先校准，既有明显的跨模块任务，也已有本地环境。若要第二个任务域，MLflow 值得候选审查：历史完成率有一定空间，可能比直接选择历史双零的 xarray 更容易形成成功经验。但这不是记忆收益的证据，也未证明这些任务天然构成可迁移的时间序列。Sphinx、SymPy 换成 FeatureBench 功能任务，同样可能明显变难；原有 SWE-ContextBench 镜像不能直接当作新任务环境。

Pandas 本地公开任务中的 `large-test-all-methods` 涉及 GroupBy 聚合与变换、缺失值、dtype、索引对齐和 Series/DataFrame 两类对象。可从这些公开需求审查经验是否可能跨任务复用，之后再冻结 source/target；不要根据未来 target 的隐藏测试或参考解生成记忆。[公开任务说明](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-all-methods.md)

## 新版数据和快评测值得利用，但应另建版本

官方在 2026-08-24 发布 Dataset V1.1，主要修正任务描述遗漏与不一致；本地历史固定数据需要先核对公开描述差异，不能覆盖旧成绩。官方 `fast` split 含 100 题，不需要 GPU；公布的平均 gold evaluation 为 57.2 秒，但测量机器是 Xeon 8457C、944 GB RAM，**不能当作我们的耗时承诺**。[官方 README](https://github.com/LiberCoders/FeatureBench)

官方 fast 镜像列表包含 Pandas、Sphinx、SymPy、MLflow 和 xarray；这证明这些仓库有 fast 环境，**不证明我们现有三道 Pandas 题全部属于 fast split**。后续应只读取实例 ID、公开 prompt、版本和环境元数据完成核对。[官方 fast 镜像清单](https://raw.githubusercontent.com/LiberCoders/FeatureBench/main/featurebench/resources/constants/fast_images.txt)

## SWE-ContextBench 与 SWE-bench Pro 的定位

SWE-ContextBench 的优势是已有经验关系：300 个 experience task 加 99 个 related task，关系来自 issue/PR 引用或共同修复。但“存在引用关系”不等于当前缺口需要那条经验；有些配对甚至共享 PR。它适合继续找经过公开代码状态核查的复杂配对，不能把 related 标签直接当作已证明有效的 oracle memory。[SWE-ContextBench 任务构造](https://arxiv.org/html/2602.08316v1#S2.SS3)

SWE-bench Pro 的设计确实针对跨文件、长任务，但此时不宜直接用其低分筛出“最难仓库”。OpenAI 在 2026-07-08 的审计估计约 30% 任务存在缺陷，涉及未说明的测试要求、提示不完整与覆盖问题；这是该审计的结论，不是本项目复现。[审计原文](https://openai.com/index/separating-signal-from-noise-coding-evaluations/) 9 月发表的 SWE-Bench Pro Verified 提出任务修订和防泄漏措施；其适配状态及各仓库表现仍需单独验证。[Pro Verified 论文](https://arxiv.org/abs/2609.08149)

下一步选题应同时满足三个条件：最低 effort 下确实有失败与成功空间；成功经验能在另一个任务复用；基线和回归评测可靠且耗时可控。**更复杂是合理方向，但“全做不出”的题也无法提供成功后的 accumulation 样本。** 因而先校准已接入的 Pandas，再审查额外功能任务，比直接扩大模型与方法矩阵更有信息量。
