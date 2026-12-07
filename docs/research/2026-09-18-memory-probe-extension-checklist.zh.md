# Five-stage probe 后的最小外部验证清单

这是独立 review 提出的后续最小清单，**不是已经执行的结果**。每个扩展单独冻结 batch，避免同时改变 provider、effort、任务难度与记忆内容。沿用三个分开指标：safe success、patch regression、配对 negative transfer，并保留不可评测分母。

## Codex medium reader：8 个 target

固定当前已经验证的 synthetic source bank、模型 ID、注入正文、token envelope、读取时机、solver 镜像、测试和原 reader 时限；只改 reader effort 为 medium。固定以下四题，各执行 none 与冻结的 scoped card，共 8 个 target：

- `numeric-related-v1`
- `render-related-python-v1`
- `numeric-counter-v2`
- `render-counter-sql-v2`

反例仍提供旧 family 卡，目的是查看 scope 文本能否抑制误用；不要把自动拒绝注入组混进这个问题。用实际 gateway observation 确认 medium，不能只看 CLI 参数。若要给 medium 更长预算，另起 budget-controlled batch，不能把原结果当纯 effort 消融。此实验固定 writer，因此只回答 reader effort 的敏感性。

## 第二个 provider：先协议 smoke，再同样 8 个 target

当前 `ProductionProbeBackend` 显式拒绝非 Codex agent；必须先完成 provider 特定 runtime 接线、实际 model/effort 参数观测及清理证明。不能删除拒绝条件后假定第二个 provider 已受支持，也不能假设两家的 low/medium 具有相同计算量。

协议 smoke 最小覆盖 source solve → capture → persisted card → new target session → confirmed exposure → 两组评测 → cleanup。然后使用**与 Codex 相同的冻结卡**和以上四题的 none/scoped 条件执行 8 个 target，隔离读取端 provider 差异。独立报告第二个 provider 自己写的 smoke 卡；不要用它替换跨 provider 对照的正文。时机 gateway 当前只适用于 Codex Responses，第二 provider 首轮只验证 task-start 注入，不声称时机消融已移植。

小合成题很可能有 ceiling effect；8 次只用于协议与方向检查，不支持 provider 优劣排名。

## 慢 SWE-Context Django：1 个 source + 2 个 target

公共 `pair_map` 已确认 `swe-context-django-16/exp-14017 → rel-32450`。Source 的公共 issue 是 `Q` 与 `Exists` 组合的非对称 TypeError；target 是 `Q` 组合时 `dict_keys` 不可 pickle。这是一条关于表达式组合的相关候选边，**不是已经证明适用的记忆**。历史可用时间与 reference byte-overlap 尚需只读审计；这里没有读取 private target tests 或 reference 解答。

1. 先用 unchanged baseline 做一次完整 evaluator 预检，分别测 target/regression 耗时及基础设施可用性；确认公开 solver 依赖可用。
2. 维持全部原有 selectors，不缩测试。当前 probe bindings 对整个 evaluation 设 180 秒硬上限；不能把 Django 正常慢测试的超时当成 agent/memory 失败。需要另行冻结允许完整测试完成的慢评测预算，例如先按实测取总 phase 上限 1,200 秒，再合理分配 invocation，不沿用快速轨道的 120/180 秒。
3. Source 独立最多 2 次候选，每次 solver 300 秒；成功后写卡，计入 source、writer、evaluator、setup 和 cleanup 全部成本。没有合格卡时，保留 source-unavailable，不从参考答案造卡。
4. Target `rel-32450` 执行 none 与人工确认 scope 后的同一冻结卡，各一个候选、同一 reader effort、同一公开工具预算，完整正式 evaluator 只提交一次。

按 1,200 秒 phase cap 估算，此最小批次最坏评测成本仍可达约 80 分钟（source 2 次 + target 2 次），另加生成和提炼。它能回答慢轨道是否可运行及一个配对诊断，不能成为长期 memory 安全性证据。第一次先单并发，避免把 provider 或 Docker 资源争用计为方法差异。

## 进入这些扩展前应保留的证据

- 原始 stage plan 的规范化 seal、task projection/evaluator catalog/model runtime hash、solver image digest、tokenizer 真实数据 hash。
- Source card 的实际来源、source outcome、正文 hash；每个 reader 的选中/曝光证据。不能把 selected 当 applied。
- Stage 5 的独立 policy banks、每个 checkpoint 前后相同的 bank hash、checkpoint 禁写；原始在线顺序与重复任务身份。
- Source/reader/writer 的实际 effort、各阶段时间及请求数，失败与缺失的独立原因。
- 明确区分确定性卡片字段裁剪的 representation 实验和独立 LLM writer prompt 实验；前者完成不意味着后者已做。
