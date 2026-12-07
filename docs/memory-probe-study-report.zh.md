# 五阶段实验离线汇总器

这是只读汇总器，不启动 provider、Docker 或 evaluator。输入是明确指定的 campaign 目录，输出 `study-summary.json` 与中文 `study-summary.zh.md`。可以在实验结束后生成最终报告，也可以在运行中生成带 UTC 时间的快照。

```bash
.venv/bin/python -m agent_memory_lab.experiment_orchestrator.memory_probe_study_report \
  --campaign synthetic-formal=artifacts/memory-probe-v2/campaign-synthetic-002 \
  --calibration real-preflight=artifacts/memory-probe-v2/campaign-real-001 \
  --output-dir artifacts/memory-probe-v2/reports/latest
```

追加 `--campaign label=path` 可列出其他正式批次；外部验证用 `--external-validation label=path`。三个类别不会合并，配对严格限制在同一个 campaign、stage、dataset、scenario、task、repetition、position 与 checkpoint 身份内。历史失败校准不会被用作正式方法的 baseline。一个目录不能以两个 label 重复纳入。

分配数来自各 stage 的 `plan.json`，因此尚未出现在 `cells.json` 的任务会保留为 `not_started`。无合格 source、超时、基础设施失败、未启动与缺判定分别保留。报告同时给出分配分母和可评测分母；无有效配对的 interference rate 是 `null`，不是零。目标正确、安全完成、代码回归和配对干扰分别计算；source 的中间尝试回归也单列，避免最终成功掩盖试错中发生的回归。

通路完成与 patch 质量使用两个独立口径。`records` 保留 cell 原始 `status`、`target_pass`、`regression_pass` 与 `failure_reason`；`effectiveness` 顶层判定和 `pairing` 只计 completed 通路。`last_candidate_patch` 从 `telemetry.attempts` 的最后已提交候选恢复正式 evaluator 判定，要求明确无 evaluator 基础设施错误、目标/回归均有布尔值、candidate 与 evaluated snapshot hash 一致。它不搜索较早的成功，不把多次尝试加成多个最终 patch。`patch_quality` 与 `patch_pairing` 使用这份独立代码结果，所以 capture 或清理失败不会抹掉已测代码质量；没有最后候选评测仍为缺失。两套配对都保持同一 task 等身份和独立分母。

主报告另加 `assigned_completion` 与 `assigned_completion_pairing`，避免把“none 安全完成、memory 正常超时”的干扰漏掉。已证明 cleanup 的 `timeout` 只有在最后相应模型阶段为 `DiagnosticStopped`（diagnostic）或 `LearningOperationStopped`（capture），且不存在异常、无效 delivery 等矛盾证据时，才记为已知未完成。evaluator 超时、基础设施失败、清理未证明和缺少 stop 证据仍为 unknown。正常 capture 超时可以同时产生“通路未完成、patch 安全”两项结果。这里的 deadline 只证明模型阶段到期，不证明单次超时由记忆导致；public check 的 failure marker 也不算基础设施错误。

完成配对同时给出已分配且有基线的 pair 数、双方完成结果均已知的 pair 数、未知 pair 与缺基线数。已知配对率不会冒充完整分配配对率：存在 unknown 时，后者为 null，并给出最宽的分配分母上下界；缺基线的 cell 单列，不偷偷补成失败或无干扰。旧 `pairing` 与 `patch_pairing` 保留各自的评测分母。

曝光也与通路状态分开。原始 `cell.exposed`、telemetry exposure 字段和 delivery 证据均保留，`actual_exposed` 优先使用 timing sidecar 的 `exposed`、forwarded 请求计数及首次曝光序号。`delivery_classification` 区分 `forwarded`、`not_triggered`、`not_assigned`、`invalid` 与 `unknown`。`invalid` 可以同时 `actual_exposed=true`，例如已转发记忆后才因历史不一致而失败；未知或缺失的 timing 观测不会用 cell 默认 false 补成“未曝光”。组级 `exposure_counts` 采用实际证据，`raw_cell_exposure_counts` 单独保存旧字段计数。独立 writer 的 `writer_output_valid` 不视为 timing intervention。曝光仅证明转发，不证明模型采用了记忆。

报告核对 stage seal、实际 task projection/evaluator commitment（已有字段）、独立 session ID、清理事实和 checkpoint 前后 bank hash。无 seal 的历史记录保留成本与审计，但不进入效果指标。无效 seal、错误任务身份或 runtime commitment 不一致不会被静默当作有效评测。

成本从 `telemetry.json` 的阶段观测读取，分别保留 source solver、固定 reader、在线 solver、成功后的 capture、独立 writer、正式 evaluator、cleanup 与 setup。独立 writer 的 observation token 和 telemetry token 是同一笔计数，优先使用 telemetry，避免重复计入。缺少 token 字段、模型阶段或 session 观测时明确为 `unknown`。报告里的“已知和”是部分已观测值之和，只有完整覆盖时才给出 total。

阶段覆盖还根据终止阶段、异常代码位置与 candidate/phase 数核对。假如第一次 diagnostic 有 4 秒与 100 input tokens，第二次在 `phase_result` 前异常，报告保留 4 秒/100 tokens 的 known_sum，同时将完整时间和 token total 标为 unknown。capture 在写入观测前异常也会添加缺失 capture，而不是报告零成本。旧 runtime 的非 `CandidateCompleted` diagnostic 或未完成 capture，可能复用了上一次 gateway 计数；报告保留 `raw_reported_usage`，但将该阶段可归属计量标为未知，不重复相加。

现有 runtime 没有独立 setup duration 时，setup 为 unknown。已启动 cell 没有应有 solver phase 时，solver 也为 unknown；例如 supervisor 异常前已运行 300 秒、没有写入 phase_result，不能计作求解耗时零。缺任一应有阶段时，开销残差也标为 unknown。只有阶段观测齐全时才给出 `cell elapsed - observed phase elapsed` 的未归因区间残差，不能把它直接归给 setup。各 cell 的耗时和也不是整个 campaign 的墙钟时间。Tokenizer proxy 长度不会混入 provider 回报 token，更不会冒充计费金额。

成本只来自显式列入的 campaign 记录。已导入的 memory hash 不会让汇总器自动追溯另一个 campaign 的 source 成本；最终报告需要同时列入全部相关 source 批次。各批次成本分别呈现，效果指标仍不跨批次合并。

JSON 还包含按 stage/dataset/arm/checkpoint 的成本、paired comparisons、逐 cell 观测、writer 报告摘要与 bank trajectory，供后续画图。它不输出 memory 正文，不读取 private tests 或 provider prompt/output。图表需要使用相同的有效样本口径，并显示未知值和缺失覆盖；小样本结果不生成显著性或长期安全结论。
