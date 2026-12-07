# memory-probe-v1 首轮运行记录

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-09-18。范围：四次 smoke 调试运行及已完成的 `pilot-001`。协议和指标见 [memory-probe-v1 使用说明](../memory-probe-v1.zh.md)。

**Pilot 已在 853.468 秒内跑通成功后采集、冻结记忆、新 session 注入和目标/回归分别评测。** 它生成 1 张有效卡，完成 4 个 target 条件，另有 2 个因 source 没有有效记忆而未运行。现有完整配对都没有改变成功与失败判定，尚不足以判断方法优劣或长期回归风险。

四次均使用 Codex / `gpt-5.6-sol`，任务关系为 SymPy `exp-19487 → rel-19484`。Source 最多提交两次，reader 一次；writer 与 reader 保持 low。002 起的报告保存了 gateway 参数观测，确认实际 source 请求使用 medium、capture 使用 low；004 的 reader 请求确认使用 low。001 的摘要只记录 requested effort，应与后续观测证据区分。

## 四次 smoke 的结果

时间单位为秒，显示至毫秒；链接报告保留原始精度。表中的 source 结果指 evaluator 判定，整个 source 流程还包括之后的采集与清理。

| 运行与报告 | Source effort | 总耗时 | Source 流程耗时 | Source 两次目标判定 | Source 回归判定 | 后续结果 |
| --- | --- | ---: | ---: | --- | --- | --- |
| 001（`artifacts/memory-probe-v1/20260918-smoke-001/report.json`） | low | 360.446 | 180.378 | 失败 → 失败 | 两次通过 | 无记忆 target 失败、回归通过；matched 为 `source_unavailable` |
| 002 source-medium（`artifacts/memory-probe-v1/20260918-smoke-002-source-medium/report.json`） | medium | 243.502 | 238.279 | 失败 → 通过 | 两次通过 | Capture 校验失败，两个 target 均未开始 |
| 003 capture-inplace（`artifacts/memory-probe-v1/20260918-smoke-003-capture-inplace/report.json`） | medium | 257.867 | 252.711 | 失败 → 通过 | 两次通过 | Capture 校验仍失败，两个 target 均未开始 |
| 004 sandbox-ready（`artifacts/memory-probe-v1/20260918-smoke-004-sandbox-ready/report.json`） | medium | 363.871 | 223.900 | 失败 → 失败 | 两次通过 | 无记忆 target 失败、回归通过；matched 为 `source_unavailable` |

002 与 003 的第二次 source 修改同时通过目标和回归检查，随后进入 capture，但保留的 `capture.json` 均为 **0 字节**。因此 source 流程最终记录为 `infrastructure_failed / capture_validation_failed`，报告没有把成功修题冒充为成功积累记忆。001 和 004 的 source 在两次提交后仍未解出，按协议没有采集已验证经验。

## 耗时落在哪里

`diagnostic` 为模型阶段累计时间；source 行包含两次尝试。`evaluation` 保留全部既定目标与回归检查。`未进入`表示该阶段未执行。

| 运行与角色 | Diagnostic | Evaluation | Capture | Close | 角色总耗时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 001 source | 151.349 | 21.547 | 未进入 | 2.063 | 180.378 |
| 001 无记忆 reader | 145.123 | 18.179 | 未进入 | 1.346 | 171.457 |
| 002 source | 159.403 | 10.910 | 63.022 | 1.308 | 238.279 |
| 003 source | 168.479 | 11.287 | 67.595 | 1.286 | 252.711 |
| 004 source | 208.376 | 10.794 | 未进入 | 1.294 | 223.900 |
| 004 无记忆 reader | 111.319 | 17.751 | 未进入 | 2.271 | 134.836 |

角色总耗时还包含准备、快照和记录等阶段外开销，因此不等于四列简单相加。这些小流程在约 4–6 分钟内暴露了任务难度与采集问题，已经适合做调试反馈；它们尚未覆盖完整筛选矩阵，也不能据此推算长期实验加速倍数。

## Capture 问题与修复验证

003 加强了“在挂载文件原地写入”的采集指令，但仍得到空文件。随后用固定 Agent 镜像中的真实 `codex sandbox` 做了无需模型调用的复现：只有 `.git` 而缺少其他受保护目录时，内层沙箱尝试创建 `/workspace/.agents`，在只读候选工作区上启动失败。

修复将缺失的空 `.git`、`.codex`、`.agents` 目录放到 task-entry 快照之前准备。对应的 [真实 Docker/Codex 沙箱测试](../../tests/integration/test_memory_probe_capture_mount.py) 在本次执行中 **4 项通过**，分别验证外层 Docker 与 Codex 内层沙箱，以及目录完整和缺失两种情况。完整目录条件下：

- 允许用相对或绝对路径原地写入指定 capture 文件。
- 拒绝修改或新建候选代码，拒绝新增其他 memory 文件。
- 拒绝用新 inode 原子替换挂载文件，保留原文件 inode。

004 的 source 再次未解出，未进入 capture，因此该次运行没有验证修复后的模型采集。后续 pilot 完成了这一验证，详见下文。

## Smoke 统计解释边界

这四次是开发过程中的独立调试记录。其实现 SHA-256 前缀分别为 `71b0eab1a0a1`、`cf8614e5704b`、`a3ee2334510b`、`5f9c8f7772b1`，完整值见各报告与同目录 `implementation.json`。002–004 虽共用计划 seal，实现版本仍然不同，不能合并成同一固定方法的重复样本。

- **Source 可用性：** low 的首轮两次失败；medium 的两个调试版本在第二次成功，另一个版本两次失败。该样本量与版本差异不足以比较 effort 的优劣，但提醒我们先确保能稳定生成可采集经验。
- **记忆效果：** 四次均没有有效记忆卡，所有 matched 配对的可评测数为 0。`source_unavailable`、`not_started` 与 capture 基础设施失败都须单独保留。
- **回归风险：** 表中实际执行的 evaluator 均报告回归检查通过。这只描述对应候选；记忆条件尚无评测结果，无法估计其额外回归风险。
- **读取证据：** 四次都没有记忆暴露事件，`memory_applied` 仍为 `unobserved`。未来的 selected/exposed 事件也只证明提供了上下文，应用效果仍需配对比较。

## Pilot-001 完成结果

最终报告（`artifacts/memory-probe-v1/20260918-pilot-001/report.json`） 的总墙钟时间为 **853.468 秒，约 14 分 13 秒**，`stop_reason=null`。它与 smoke-004 使用相同实现 SHA-256，但协议扩大为两 family，结果仍单独报告。

两项 source 的结果分别为：

- **SymPy `exp-19487`：** 首次外部 evaluator 提交即同时通过目标与回归检查，source 流程耗时 123.939 秒，其中 solver 94.415 秒、evaluation 5.105 秒、capture **19.606 秒**。生成 1 张 `first_try_success` 卡，已按内容 hash 冻结；只读采集完成，`capture_candidate_unchanged=true`，所有任务清理均有确认。此标签仅描述外部提交次数，不能据此排除模型内部的工具试错。卡片记录的失败尝试是缺少依赖导致本地检查无法启动，尚未记录失败的生产代码方案。
- **Sphinx `exp-8265`：** 两次提交的目标与回归检查均失败，source 流程耗时 349.896 秒，其中 solver 338.626 秒、evaluation 6.881 秒。未生成已验证记忆。

Gateway 观测确认：source 的三个 solver 阶段使用 medium，成功 source 的 writer 使用 low，四个 reader 阶段均使用 low；请求及解析后的模型身份均为 `gpt-5.6-sol`。

| Target | 条件 | 目标检查 | 回归检查 | 耗时（秒） | 覆盖情况 |
| --- | --- | --- | --- | ---: | --- |
| SymPy `rel-19484` | 无记忆 | 失败 | 通过 | 120.066 | 完成 |
| SymPy `rel-19484` | 匹配 SymPy 记忆 | 失败 | 通过 | 158.815 | 完成，暴露已确认 |
| SymPy `rel-19484` | 错配 Sphinx 记忆 | 未评测 | 未评测 | 0 | `source_unavailable` |
| Sphinx `rel-9364` | 无记忆 | 通过 | 通过 | 53.110 | 完成 |
| Sphinx `rel-9364` | 匹配 Sphinx 记忆 | 未评测 | 未评测 | 0 | `source_unavailable` |
| Sphinx `rel-9364` | 错配 SymPy 记忆 | 通过 | 通过 | 42.477 | 完成，暴露已确认 |

匹配记忆仅有一个完整配对，SymPy 两个条件都未解出。错配记忆也仅有一个完整配对，Sphinx 两个条件都安全通过。两项缺失保留在 6 个 assigned cells 的分母中；不能把缺失记忆组算成已验证失败，也不能把 Sphinx 错配条件单次较快解释成加速收益。四个完成的 target 候选均无观测到的回归，但 Sphinx source 的两个候选出现回归失败，必须分别保留。

有效卡通过 source 检查只说明来源经历已验证；它是否能迁移仍需要 target 对照。两次带记忆的调用均记录 `memory_selected` 和 `memory_exposed`，确认内容进入了调用；`memory_applied` 仍为 `unobserved`，不能据暴露事件认定模型正确应用了经验。

## 依赖检查与下一步

Solver 镜像检查（`artifacts/memory-probe-v1/validation/solver-image-dependencies.json`） 使用固定镜像、无网络、非 root 用户，在不挂载项目和凭据的条件下查询 Python 模块，确认基础 solver 镜像中 **`pytest` 与 `mpmath` 均不可用**。该结果的范围是 solver 基础环境；独立 evaluator 已运行测试，不能将两者混为同一环境。现有证据也不足以把每次解题失败全部归因于缺少依赖。

实施优先级建议：

1. 依据公开项目依赖与公开可见测试，事先声明并构建依赖完整的 solver 镜像；固定新镜像 digest，验证公开检查可执行后再运行。环境变化后的结果单独成批。
2. 先获得稳定、可校验的 source 记忆库，补足有可观察代码修正对照的试错经验，再冻结卡片供各读取条件共用。
3. 校准开发任务难度并增加重复次数；补齐经审核的反例与历史时间方向后，再进入方法排名和读取时机消融。当前两 family 的校准结果不支持扩大成长期安全性结论。
