# memory-probe-v1：快速、受控的记忆诊断

这是 [实验重设计计划](research/2026-09-18-memory-experiment-redesign.zh.md) 的第一阶段实现。
它独立于 learning-v1，结果不能与历史长跑合并。先判断通路和任务集是否可用，再逐项比较记忆的提炼方式、读取时机与选择策略。

## 运行方式

在仓库根目录，使用已有 Python 环境：

```sh
.venv/bin/memorylab memory-probe plan --stage smoke --output experiment_plans/memory-probe-v1/smoke.json
.venv/bin/memorylab memory-probe validate --plan experiment_plans/memory-probe-v1/smoke.json
.venv/bin/memorylab memory-probe run --plan experiment_plans/memory-probe-v1/smoke.json --output-dir artifacts/memory-probe-v1/smoke-001
```

计划文件及输出目录必须是新的。`validate` 仅验证协议、题目关系及原始测试语义；它不代表 Docker/provider 已经可用。`run` 使用现有固定镜像、项目 OAuth 来源和隔离 gateway，不执行凭据注册。

`smoke` 是一个 source、两个独立 target：无记忆与匹配记忆。`pilot` 是两个 source families、六个 target rollouts：无记忆、匹配记忆、跨 repo 错配记忆。后者用于校准，不等于计划中的完整 24-cell screening。

## 固定的实验行为

- source、writer、reader 的 effort 分别声明，默认都是 low。当前真实执行只支持已接通的 Codex low/medium；Claude 的 effort 对应关系未验证，拒绝静默运行。
- source 最多两次 evaluator 提交，target 只提交一次。默认每次 solver 300 秒、capture 90 秒、全部 evaluator invocations 合计 180 秒。每个 evaluator invocation 从总预算中分配时间，完整保留原始 target/regression selectors。
- 只在 source 的 target 与 regression 都通过后，在同一 source session 内采集经验。成功一次与失败后成功分别标记；未成功的 source 不产生已验证记忆。
- capture 复用只读候选工作区和独立可写文件挂载。经验卡只接收内容字段；来源与通过状态由 harness 写入。候选快照在 capture 前后必须一致。
- 在 task-entry 快照前准备缺失的空 `.git`、`.codex`、`.agents` 目录。固定 Codex 的内层沙箱需要这些受保护目录；若在只读 capture 中临时创建，命令会在执行前失败。已有目录内容不变，候选代码仍只读，记忆仅允许原地写入那个文件。
- 所有 source 先执行并冻结经验库，再运行 target。target 使用全新 session、重置代码和无可写持久记忆的环境。
- 匹配与错配通过显式任务关系指定；不存在匹配时选择器 abstain。该实验暂不评价自动检索质量。
- 记忆卡包含 trigger、scope、failed_approach、correction、explanation、preserve、do_not_apply_when。写入、解析和注入都有长度上限，卡内容按 hash 固定。
- 冻结卡通过 UTF-8 字节补齐进行长度控制。相同字节长度不等于相同 tokenizer token 数，因此成本比较仍须谨慎；当前不能声称 token 严格匹配。
- 先预留整项任务的阶段上限和清理预算，再启动。每个模型、评测和关闭阶段都有独立 supervisor。基础设施失败后停止扩量，保留当前报告。

## 输出及解释

`plan.json` 保存带 seal 的实验协议；`report.json` 每个 source/cell 完成后更新；`memories/` 保存不可覆盖的 source-validated 卡；`work/` 保存任务绑定、逐阶段 telemetry 与底层隔离运行证据。`implementation.json` 记录模块 hash，`implementation-source/` 归档对应源码。每次执行有独立 UUID，统计 cell 身份保持稳定。

报告同时保留所有 assigned cells 与可评测分母。缺失、超时、source unavailable、基础设施错误分别记录，绝不当成通过或普通测试失败。

SafeSuccess 指 target 与 regression 全部通过。PatchRegression 指已评测 patch 的 regression 未全部通过。负迁移依据同一 target 的配对结果：无记忆成功而记忆条件失败。单次观测不能证明普遍因果效果。

memory_selected 证明 harness 选中了卡。memory_exposed 只在确认携带记忆的调用完成后记录；中途失败可能已经提交，保留 unknown。两种事件都不证明 agent 正确回忆或应用了记忆。memory_applied 当前始终为 unobserved。

## 当前范围与后续 gate

[候选 inventory](../experiment_plans/memory-probe-v1/pilot.json) 包含四个真实 source→target families，排除了相同 upstream base 与字节相同参考补丁的明显复现配对。筛选只用了公开题目、元数据和补丁 hash/path，不把 target 答案交给 source。

历史时间方向和共享 PR 仍待审核；目前没有经验证的“表面相似但前提不符”反例。跨 repo 错配不能冒充反例，也不足以证明实际自动检索会引入这些记忆。

下一步顺序：端到端 smoke → 两 family 预算与难度校准 → 补齐反例及任务审查 → 固定筛选协议 → 读取时机消融 → 选择策略消融 → 写入内容消融 → 独立 held-out 确认。每个阶段依赖前一阶段有足够可评测结果，不自动启动历史全量矩阵。
