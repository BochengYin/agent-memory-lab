# 两条真实 source 记忆的内容审计

结论：两条卡的核心“失败修改 → 修正 → 正式评测通过”均有证据；卡中的完整试错叙述、因果解释和泛化边界并未因此全部得到验证。`source-validated-memory` 在这里证明来源任务通过，不等于逐句事实验证，也不证明对后续任务有效。本次不修改卡、候选、评测或运行记录。

## 范围与证据

仅核对 `campaign-real-002/cells.json` 指向的卡、各自 source 公开 issue、`task-entry/attempt-1/attempt-2/capture-after` 快照及 source telemetry 的结构化判定。未读取未来 target 内容、隐藏测试正文或 reference solution；未调用 provider、credential 或正式 evaluator。

| Source | 记忆 SHA-256 | 正式提交结果：目标 / 回归 |
| --- | --- | --- |
| SymPy `exp-19487`，`stage1-real-sources` | `52b54223ac74a0d6d258574f20fbd3fa5d03b4c80ace0b5aac2a7f686ac2f286` | attempt 1：false / true；attempt 2：true / true |
| Sphinx `exp-8265`，`stage1-real-sources-recovery-003` | `da937d4554a9df41c4fda4d5cb1dd549f631c25809ba7f7277adc9aedb218cc6` | attempt 1：false / false；attempt 2：true / true |

两者每次提交的记录中 candidate/evaluated snapshot hash 相同，评测基础设施失败为 false；最终 capture 未改变候选，正常清理已证明。Sphinx 旧 `stage1-real-sources` 的超时基础设施故障没有已提交候选，也没有成功卡，不属于恢复 run 的正式试错经历。

## SymPy：核心经验可信，公开测试叙述待核实

- **直接证据支持**：第一次只在 `complexes.py` 增加无条件 `arg / Abs(arg)`；第二次把返回值改为 `Piecewise((0, Eq(arg, 0)), (arg / Abs(arg), True))`。公开 issue 本身明确提出非零前提，以及 `sign(0)=0`、`0/Abs(0)=nan` 的差异。`failed_approach` 的核心实现和第一次目标失败属实。
- **尚属模型叙述**：卡称 focused public tests 已通过、feedback 要求重看 edge cases，以及 agent 曾亲眼运行 substitution mismatch。本次可用的冻结快照和布尔判定没有这些工具输出或反馈原文，故不能独立确认。零点解释与 issue、代码一致，但未读取隐藏断言，不能断言这就是正式目标失败的唯一原因。
- **scope / preserve / do_not_apply**：版本、模块、零点语义和非零条件写得具体，可提醒 reader 避免机械套用。最终未修改 `Abs` 或 `sign.doit`，但“所有既有 evaluation/assumptions 行为保持”比既定回归通过的证明范围更宽。`Piecewise` / `Eq` 已存在是可核对前提；不应把此卡泛化成任意除法重写都加零分支。

## Sphinx：修正与保留项有证据，中间 opt-in 未获独立证明

- **直接证据支持**：attempt 1 仅修改 `sphinx/util/inspect.py`，新增 `_unparse_default` 并替换 positional、positional-only、keyword-only 默认值处理；正式目标与回归均失败。attempt 2 将该文件恢复原状，唯一生产改动为 `sphinx/pycode/ast.py` 的 `visit_Tuple` / `visit_Subscript`，随后两组测试通过。源码版本为 `3.3.0+`，符合卡的历史 3.x 范围。
- **尚属模型叙述或推断**：卡称反馈后曾先缩小成 Python-domain opt-in；两个冻结提交快照没有这一中间版本，不能确认，也不能算作第三次正式失败。“修在上层只是在修症状”是设计解释，不能据此否定所有上层修法。卡在 subscript 原理前明确标记 `Inference` 是好的区分。
- **scope / preserve / do_not_apply**：`ast.Tuple`、非 tuple 分组、非空 subscript 与空 tuple 的区别具体。仅加载这两个公开源码快照中的 AST helper，在本机 Python 的离线重放确认：`(1,1,1)` / `(1,)` 获得括号，`Tuple[int,int]`、`Callable[[int,str],int]`、`Tuple[()]` 保持原显示；这不是新增正式评测。`signature_from_str` / `signature_from_ast` 的文件与 API 最终未改，但它们调用的全局 AST helper 已变，因此“unrelated callers unchanged”只能证明调用代码未改，不能证明所有调用方输出不变。卡要求检查旧文本消费者是必要提示，尚无覆盖所有消费者的证据。

## 对当前实验的使用边界

两卡可以按已冻结方案继续作为待检验记忆。`scope/preserve/do_not_apply` 是自然语言建议，当前并非能自动保证检索或应用安全的约束。建议后续新增的写作协议把语句标成“快照/判定支持”“源码推断”“未经独立核实的过程叙述”；在当前实验报告中保留上述区别，不把有来源通过记录误报成记忆全文可信，更不要在看到 target 结果后回改 source 卡。

审计时原定的 stage 4 输入是已冻结的 source 卡。首次 writer dispatch 前已据此补强：三个独立 writer 改为读取同一份来源公开问题、各次已提交候选的生产代码差异和正式布尔判定，排除旧卡总结正文；输入与来源 cell、快照及最终成功卡按 hash 绑定。这样可以比较从这份可验证经历中提炼不同形式记忆的效果，但它仍不是完整内部工具轨迹，无法据此比较忠实还原全部 trial-and-error 的能力。快照之外的中间动作一律保留为 unverified；已冻结的原卡和 stage 1–3 结果不变。实际执行状态与新输入 hash 以各 writer manifest 为准。

证据入口（仓库相对路径）：

- `benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/exp-19487.md`
- `benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-8265.md`
- `artifacts/memory-probe-v2/campaign-real-002/stage1-real-sources/memories/source-sympy-sign-simplification.json`，及同阶段 `work/source-sympy-sign-simplification/telemetry.json`、`private-candidate-snapshots/position-1/`
- `artifacts/memory-probe-v2/campaign-real-002/stage1-real-sources-recovery-003/memories/source-sphinx-tuple-rendering.json`，及同阶段 `work/source-sphinx-tuple-rendering/telemetry.json`、`private-candidate-snapshots/position-1/`
