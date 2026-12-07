# Pandas Astra high：1800 秒总预算校准

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

用户要求将 Astra medium 改为 high，检查能否在 1800 秒内完成。此轮从相同的干净 Pandas all-methods 基线开始，不注入或写入 memory。

- stage：`goal-astra-high-001`；run：`pandas-goal-7d9c0ea95ad24e1f`。
- 模型：`gpt-6-astra`，`high`；300 次模型请求上限，最多 6 个外层 turn。
- 总预算 1800 秒，包括 setup、求解、评测与清理。单轮配置上限 1800 秒，但 controller 预留 480 秒用于评测和收尾，因此初始实际 supervisor 求解上限约 1320 秒；这是带收尾预留的总预算试验，不是给模型完整 1800 秒再额外评测。
- 原有断网、固定模型网关、资源限制、目标和既定回归选择保留。
- 未改变 1 MiB 网关请求体上限；上一轮 HTTP 413 问题仍是独立限制。
- 215 项相关检查通过；原生 CLI 在同镜像、断网、无凭据 mock 中实际发送 `reasoning.effort=high`。CLI 仍使用 fallback Astra metadata。

冻结计划（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/plan.json`） · 结果（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/result.json`） · 预检（`artifacts/pandas-goal-v1/preflight/goal-gateway-proof-008.json`）

## 结果：首轮成功，20 分 19 秒

Astra high 在 **1218.691 秒**内完成，低于 1800 秒总预算。实际求解 **1196.91 秒（约 19 分 57 秒）**，正式评测 **14.96 秒**，仅 1 个外层 turn、**74 次模型请求**，无预算拒绝。目标通过、4 个基线已通过的既定回归文件组通过，`source_gate_passed=true`、`cleanup_proven=true`。

实际网关记录确认模型为 `gpt-6-astra`、effort 为 high；74 个请求通过 local-tools-only 网络策略检查。精确 run 标签的容器、网络和卷已全部消失。未遇到 HTTP 413。资源观测无 PID 上限事件、无 zombie、无 OOM；记录到 294 次 memory.max 事件，不能描述为完全没有内存压力。

成功冻结快照哈希为 `6f05d2865dca30c63df620c6c52357136be4e1c9b4d4b6522bf17f5d81dfb3f7`，已重新计算验证。运行后 live 工作区整树哈希不同，不将其视为成功 source；导出的 patch 涉及文件已逐一与成功冻结快照核对一致。后续 source 必须使用 `private-candidate-snapshots/position-1/attempt-1`。130 条公开工具事件完整保留，无事件遗漏。

成功过程包含可见测试失败与后续修复，可作为后续提炼方法的共同 source 经历；本轮未写入任何 memory，也没有执行 accumulate/reuse 对照。

- 简明结果（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/summary.json`）
- 成功 patch（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/successful-candidate.patch`）
- 公开工具轨迹（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/public-tool-trace/turn-01.public-tools.json`）
- 清理审计（`artifacts/pandas-goal-v1/codex/goal-astra-high-001/cleanup-audit.json`）

这证明该任务在当前环境下可解，不能再仅据 medium 的失败称任务不可完成。但它只是一次 high 成功；medium 与 high 的总预算设置不同、轨迹有随机性，而且 medium 后期遇到 413，不能把单次结果解释为严格证明 high 必然优于 medium。通过的是既定回归子集，不是 Pandas 全库或长期零回归证明。
