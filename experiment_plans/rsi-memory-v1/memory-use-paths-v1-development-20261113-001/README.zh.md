# 使用协议 paths-v1：同卡片开发对照

当前状态：配置已准备，尚未运行任何 agent、provider 或 Docker。根协调者完成当前实现冻结、离线检查和新的 preflight 后，才可启动本轮。`preparation-001.json` 保留配置形成时的草案状态；后续离线校验另记，不覆盖历史。

本轮只改变使用协议，新增有限变体 `transferable-lesson-paths-v1`。原 `transferable-lesson-v2` 的默认文本、写回提示、概念检索、真实卡片、模型、effort 和预算均保持。新协议要求先根据公开契约和适用不变量推导结构不同的组合或嵌套检查，先确定期望行为再执行，并检查可能绕过修改的调度或提前返回路径。提前返回是待检验的公开代码假说，尚未被证明为本题实际失败原因；机制不指定模块、补丁或隐藏答案。

配置和执行顺序：

1. `paths-qualification-targets.json`：3 个公开控制依次为 numeric-related 的 NONE、同题的新协议正命中、render-related-python 的新协议零命中。复用已成功形成并闭合的 numeric 卡 `1e0b9975c51ab5e60330558750b137e07757bd80d3b8c45696c6ee808df4de70`。新协议正命中须证明实际新 body 被输送，零命中须证明没有卡片或 body 被输送。它们只验证路径，排除在原题质量样本之外。
2. 公开控制整体终态、每个实际启动 run 及协调者/keeper/observer 的专属资源无残留、报告和独立核验都完成后，才考虑启动 `paths-development-rel19484-three-arms.json`。
3. 原题共 9 格，顺序固定为 NONE → 原 v2 → 新 paths，重复 3 次。两个记忆条件使用完全相同的 exp-19487 卡 `3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9`。本轮不再包含历史 v1 pilot 条件，也不重新捕获 source。

两个配置均沿用 `codex01591-memory-v2` / `codex-sol61-medium-memory-v2`、固定 solver image lock、真实 gpt-6.1-sol MED4 参数和来源池 descriptor。每格必须是全新目标工作区、会话、单次 agent 尝试；solver 预算各 900 秒、idle 800 秒，最后一次 evaluation 各 120 秒。3 格公开控制的 solver 上限合计 2700 秒，9 格原题合计 8100 秒，另计 evaluation 和生命周期成本。配置保留的 `source_seconds=900`、`source_attempts=1` 在这些纯 target 阶段不执行；不把它们描述为新的 source 总预算。已有 source 的 MED 求解和独立 LOW capture 成本属于上一轮。

`artifacts/rsi-memory-v1/memory-use-paths-v1-development-20261113-001/preparation-001.json` 记录真实卡片文件与内容 SHA、原 source 报告、独立 source 审计、既有严格 source admission、原配置及形成证明、已闭合上一轮和本轮单组件决定的精确引用。卡片不复制或重写，不制造新 source provenance。旧来源资格说明卡片曾通过准入；新正文仍需本轮公开 target 控制验证。新的 source pins、实现清单和 preflight 由根协调者另外生成，本准备文件不能代替它们。

本轮比较的是“给定同一张卡片时，使用协议是否产生收益”。即使新协议优于原 v2，也不能单独证明卡片相对无卡片的独立收益，更不能把原失败记录替换掉。保留全部已注册启动、基础设施无效、未知、未启动和失败记录，不做重试、替补或择优。若启动前离线检查拒绝，保留拒绝并在新记录中说明；若运行已启动，不以修改配置重跑来覆盖结果。

Sympy 的开发隐藏断言和参考信息已被披露，且本轮决定结合了开发诊断，污染标记保持。这里不含 Django held-out 任务，也不准入 held-out。结果只作为开发信号；稳定通过、负迁移、回归和冻结门槛均仍须实测。进入 held-out 前继续遵守既有用户确认门槛。
