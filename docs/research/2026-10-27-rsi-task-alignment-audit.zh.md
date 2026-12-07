# RSI 开发任务：来源对齐、评测别名与选题更正

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-10-27。本次只新增审计材料，没有修改旧候选、实验、helper 或分数，也没有调用模型。机器证据见 task-alignment-audit-001.json（`artifacts/rsi-memory-v1/discovery/task-alignment-audit-001.json`） 及其 hash manifest（`artifacts/rsi-memory-v1/discovery/task-alignment-audit-001.manifest.json`）。审计 JSON 的 SHA256 为 `81f295ef5a995b2601f391ceef666268a7bb82fed5b3df23751f18462a6d3262`。

七条开发候选的十二个唯一任务，公开题面、源码上游 revision、测试 patch hash、fail-to-pass 及八项 pass-to-pass 样本，均逐项对应官方历史数据行。**其中 `rel-9384` 与 `rel-21309` 是不同公开问题使用同一 PR 评测合同的别名，不能作为两个独立 target。** 该事实支持暂时隔离 `rel-9384` 的主收益结论；它不单独证明导入错位，也不证明官方评测无法覆盖 Piecewise 问题。

我先前的[选题笔记](2026-10-27-rsi-task-selection.zh.md)根据不同题面和生产路径，把 `exp-21055 → rel-9384` 推荐为宽迁移候补，没有检查对应 PR 与完整评测合同是否重复。这是选题审查遗漏。旧笔记和 candidate JSON 保留原状作为历史记录；其关于 Piecewise 的适用性推断不能继续支持“新增独立任务”或 Piecewise learning 的收益结论。

## 核验了什么

范围严格限于这七条已经曝光的开发候选，没有读取预留确认任务的题面、生产源码或结果。公开题面仅比较规范化正文的 hash；hidden patch 和官方 reference patch 只计算 SHA256，没有显示、解释或导出其正文，也没有读取 reference solution 源码。本文和 JSON 都是 target-aware 的 harness 审计，不能交给 source writer。

本地官方表位于相邻 `membench/worlds/swecb-django/source/`。Experience、Related、Relationship 三个原始文件的 hash，分别与 Hugging Face 历史 revision `5bec275a2095768a53ac804ae4fdf90b1723b8af` 的 LFS oid 完全一致。JSON 记录了文件路径、字节数、完整 hash、官方固定链接、零起始行号、关系表 URL，以及本地 scenario/spec/guard 的独立 hash。原始官方表入口见[历史数据目录](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/tree/5bec275a2095768a53ac804ae4fdf90b1723b8af/data)。

本次还按相同十二个 ID 核对官方最新 revision `12c65bd15e2559bc808065565e941ee7bbbd008f`。十二个 ID 均仍存在；题面、base/environment revision、reference/test patch hash 和完整 selector 元数据均未改变。八行仅发生 version 字段的标量表示变化：数值变字符串，或 null 变空字符串。`rel-9384` 没有在此次更新中删除。该[官方提交](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/commit/12c65bd15e2559bc808065565e941ee7bbbd008f)日期为 2026-09-21，message 为 `remove duplicates`；不能从该 message 推断所有合同别名都已去除。

## 七条边的对齐结论

| 候选 | 来源对齐与独立性 | 当前用途限制 |
|---|---|---|
| Sphinx `exp-8627 → rel-8588` | 两端均精确对应官方行；这十二个任务中无其他相同合同 | 可继续作开发诊断；hash 对齐本身不证明 issue 覆盖完整 |
| SymPy `rel-21203 → rel-21309` | 两端均精确对应官方行；边是本项目新组成，非官方关系表原边；target 与 `rel-9384` 同合同 | 以 `rel-21309` 作为该合同的一个代表，不能再把 `rel-9384` 计为独立复现 |
| Sphinx `exp-11510 → rel-11620` | 两端均精确对应官方行；target issue #11620 对应 resolver PR #11657 | 公开 docname 需求与完整事件 API 合同的范围仍需单独审查，不能由来源一致推导完整语义一致 |
| Sphinx `exp-10614 → rel-11634` | 两端均精确对应官方行；相同测试函数名但 revision、patch、合同均不同 | 可作开发/保留探针；不能凭测试名相同判断重复，也不能凭名字不同判断独立 |
| SymPy `exp-21055 → rel-21203` | 两端均精确对应官方行，合同不同 | 与下一段 equality → order 共享任务，汇总时按相关短链处理 |
| SymPy `exp-21055 → rel-9384` | 来源精确对应；target 是 `rel-21309` 的评测合同别名 | 暂不进入主收益排序；保留原始正式 verdict、成本和公开行为探针，等待 issue 层合同解释 |
| Sphinx `exp-8265 → rel-9364` | 两端均精确对应官方行；revision、patch、合同不同 | 可作开发/保留探针，既有高完成率限制主要准确率收益空间 |

官方关系表本来就允许多个 issue 使用同一个 resolver PR。论文的数据构造部分明确将这种 multi-issue resolution 纳入任务扩展方式，因此“同 PR”不能自动判成数据导入错误。[SWE-ContextBench 论文 §2.2.3](https://arxiv.org/html/2602.08316v3#S2.SS2.SSS3)。本轮十二个任务只有一组完全相同的官方合同 fingerprint：`rel-21309` 与 `rel-9384`。共十二个任务 ID、十一个合同；七个 target ID、六个 target 合同。这是所审计范围内的计数，不代表全库不存在其他别名。

## SymPy 别名的确切证据

历史 Related 行 92 是 `sympy__sympy-21309`，行 98 是 `sympy__sympy-9384`。二者公开正文 hash 不同，但下列字段相同：

- base 与 environment revision：`70cd4ffd093ac224fc0226c1be58f9163e2c800a`。
- reference patch SHA256：`c170b15b4208c0de0c8ac0b5206fa909575a0d35cd7b3886be7e034e1343dc76`。
- test patch SHA256：`8511caf243f088594cbb264decda86809386bb140a3919afb05185c6ba680a19`。
- 两项 fail-to-pass selector 和全部 320 项 pass-to-pass selector；本地八项样本也相同。
- Relationship 行 93、94 都指向 [SymPy PR #21309](https://github.com/sympy/sympy/pull/21309)，issue URL 分别指向 #21309 与 #9384。

官方完整合同 fingerprint 为 `46a83c917ecedc3b118224732d130d5100e74ed93b1748a37cd40dff87b7db75`。排除任务 ID、asset path 和 position 后，本地 native 测试合同 fingerprint 同为 `0911e90a95c7ca1d6ca1f62377573068950be9abbaeefe3399c60f13fb945a38`。这不要求两个运行的 runtime projection 或 evaluation semantic hash 相等：那些承诺包含不同的任务绑定和挂载路径，应由报告另行逐次核对。

公开 Piecewise 示例的行为结果与完整 PR guard 的结果必须分别保留。即使补丁通过公开示例但未通过 PR guard，也只能先记录这种范围差异，不能把后者直接解释为“模型没有学会 Piecewise”，更不能把替换后的测试结果倒写成原实验成功。

## 后续任务 admission 与独立性标准

1. 预先冻结官方数据 revision、原始文件 hash、唯一 instance row、公开题面 hash、source/target upstream revision、reference/test patch hash 与完整 selector hash。重复 ID、同 PR、同合同、同公开正文分别标记；它们是不同问题。
2. 使用去除任务名称与路径后的合同 fingerprint 做重复检查，并同时保留 source revision、test runtime、完整与采样 selector 的版本。换名字、wrapper 或 snapshot commit 不会生成新的独立样本。同一 resolver/合同下不同 issue 可以保留为不同提示条件，但有效独立任务数按合同簇计算。
3. 在模型实验前由独立 evaluator 验证 pristine baseline 与正式 reference-positive 对照，并针对公开需求明确记录“公开行为探针”和“完整 PR 合同”的关系。二者不一致时先标记范围未决；保留两套 verdict，禁止事后挑选较有利的一套作为主终点。
4. source repair 已在 target 中并不必然排除不变量、定位经验或搜索成本的迁移；source 与 target 复用相同问题/同合同则须标成重复或重放控制，不能与新增缺口的迁移混算。共享 source、target 或 resolver 的边在汇总时按关联 family/合同簇处理。
5. 确认集只按元数据与事先规定的 admission 条件确定，不能根据模型效果换题、扩预算或挑成功案例。确认结果曝光后如继续调机制，该批任务转为开发集；下一次确认应使用新的合同簇。

目前的三条预留确认候选仅完成了初步元数据发现，尚未通过这套合同去重与公开需求 admission。本文没有查看它们的新材料，也没有把它们宣布为已验证的独立确认集。
