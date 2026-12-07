# 五阶段记忆实验：执行协议与状态

**最终状态（2026-09-19）：本轮诊断规模的五阶段及 medium、Claude、慢 Django 扩展均已执行完成。** 结果、耗时、保留的失败与解释边界见 [五阶段实验结果](2026-09-19-memory-five-stage-results.zh.md)。下方续跑检查点保留为历史记录，不代表当前状态。

用户于 2026-09-18 授权实际完成五阶段测试。本文件记录本次诊断规模；结果不能与旧 learning-v1 或第一轮 pilot 混成方法排名。每个阶段开始前另保存机器可读 assignments、任务 projection / evaluator catalog / image / model / tokenizer hash、实现源码归档与预算。

## 本次覆盖

1. **完整通路**：两道合成 source 在真实 Codex 中解题，成功后同会话只读提炼；保存后给全新 target session，分别评测 target/regression 和清理。另生成四个预选真实 SWE-ContextBench source。
2. **固定记忆**：合成集 6 个 target × none/matched/mismatched = 18 次；包含 2 相关、2 同模块不相关、2 显式前提冲突。真实集 4 个 target × 3 条件 = 12 次。人工匹配在不适用时 abstain；真实 task 缺 source 记忆会保留为 unavailable。
3. **读取时机与检索分别测**：2 个合成相关任务 × 4 条件（none/start/before-public-check/after-public-check-failure）× 2 重复 = 16 次。三种记忆条件同正文、同 gateway user-message 通道、同公开测试 barrier。之后固定 start 比较 none、词法 Jaccard、公共 scope metadata 过滤：6 × 3 = 18 次。scope 标签是显式公共条件，不是学习到的适用性判断。
4. **独立 writer**：将每个 source 的公开问题、各次已评测候选的生产代码差异与 source 判定冻结为同一份记录，分别给 3 个全新 writer session；只改变最终摘要、失败成功对照、适用条件卡的提示，共 6 次 writer。输入不包含原记忆卡的模型自述、不包含未来 target、隐藏测试正文或参考答案；不是完整原始私有轨迹，也不补造未观测的内部失败。对 2 相关 + 2 前提冲突 target，比较 none 和三种实际 writer 输出，2 重复，共 32 次 reader。另对预先选定的真实 SymPy sign 来源做 3 个独立 writer 与 4 条 reader 对照，检验真实失败修正经历；不根据 target 成败选择来源。正文按固定 o200k_base 代理 tokenizer 等长填充，保留自然长度；这不声称精确等同 provider 计费 token。
5. **累积**：none/fixed/append/scoped 四组各 12 个连续位置，8 个不同 training tasks 加显式复访，版本切换 v1→v2→v1。0/4/8/12 checkpoint 各 2 个未写入训练序列的旧条件迁移探针，共 32 次探针；48 次在线任务，成功的 append/scoped 任务才写卡。每任务新 session/重置代码，只有外部记忆持续；容量 2048 代理 token，审计库保存全部记录。checkpoint bank before/after hash 必须相同。此处是短期纵向诊断，不是数月长期风险证明。

执行器中的 stage5 序列与早先 synthetic-stage-design 草案不同：实际机器计划明确 12 positions / 8 distinct training tasks，并把两道 retention 题始终保留为不写入探针。以 stage5/plan.json 的预注册顺序为准。后续还单独做 medium reader、第二 provider 与慢测试可行的最小外部确认，不能用 synthetic 结果替代。

## 预算与可解释性

合成 source 默认 medium，最多 2 次、每次 180 秒；reader low，每次 120 秒、仅一次 authoritative 提交；source capture / independent writer low、90 秒。公开工具和可见测试可在同一次提交内重复。真实任务 source 每次 300 秒、reader 180 秒。评测默认每任务合计 120 秒，既定 guards 不删减；慢测试需独立预算。每个 campaign process 上限 6 小时，启动下一任务前预留 1200 秒；这不代表承诺运行满 6 小时。所有 source/capture/writer 成本单独保留，不把固定库当免费。

触发时机测的是指定公开测试执行前或其实际失败后。所有 timing 条件要求先检查 baseline 再编辑。未触发保留分母；barrier 绕过、历史压缩、观察未知不能伪报曝光成功。工具入口/最终 hash 只证明这两个快照完整，不证明抵抗主动伪造 stdout。

三个主指标分别为 SafeSuccess（两组测试都过）、PatchRegression（已评测 patch 的既定回归失败）、配对 NegativeTransfer（同任务 none 安全完成而记忆组不安全完成）。不可评测、超时、未开始都不冒充普通测试失败或通过。低样本、强模型全通过时只能发现执行问题或 ceiling effect；零额外回归不证明非劣效。

## 环境校准

- 新增独立镜像 `sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41`，不改旧冻结镜像。
- 添加公共依赖与 Python 3.9.23，历史 SWE 公开测试统一使用 `python3.9 -m pytest`；harness 保持默认 Python 3.11。
- 在真实 Codex sandbox 内：SymPy source 22 / Sphinx source 8 / Sphinx target 8 个选定公开测试通过。没有向 solver 镜像复制项目代码或隐藏测试。
- `campaign-synthetic-001` 只发生预检失败（旧构建 tag 移动后 Docker 无法解析 digest），没有 provider cell。保留该记录；实际合成实验为 `campaign-synthetic-002`。

实际结果、时间、缺失格与结论现已汇总至 [五阶段实验结果](2026-09-19-memory-five-stage-results.zh.md)；本协议保留执行前的设计与历史检查点。

## 2026-09-19 历史续跑检查点（当时尚未完成五阶段）

当前实际证据：合成 source 2 次、新 session target 2 次，均目标与回归通过且清理可证；真实 SymPy exp-19487 两次候选后通过并生成 `success_after_failure` 卡。不得将这些结果写成阶段 2–5 已完成。

真实 Sphinx exp-8265 达到 300 秒上限后，probe runtime 把原始 diagnostic operation 直接交给 supervisor，超时分支需要的 `begin_revoke` 不存在，产生 AttributeError。已改用 production 的 `ProductionLearningDiagnosticHandleAdapter`，同时完成真实 operation + adapter + supervisor 的无 provider 截止时间复现。旧失败 cell 保留；其正常 cleanup 未证实，紧急清理 continuation_safe。按该精确 run label 核查，container/network/volume 均为空；这不等于旧认证 rotation 已获证明。

实际重新启动被项目 OAuth `credential_state_uncertain` 拦下。Codex 与 Claude 的项目 source 均不处于 READY；Claude 的此前状态原因未确定，不能归因于这次 Codex 异常。需要各自完成官方重新登录，禁止直接修改状态或从宿主 ambient credential 回填。

本次 probe 与 effort 单元验证：329 passed。汇总器现在分别报告通路状态、最后候选 patch 质量、真实曝光、未知曝光和各项已知/未知成本；提炼或清理失败不会抹掉已经存在的正式 patch 判定。

续跑脚本为 `artifacts/memory-probe-v2/execution/run-remaining-004.py`，在登录恢复后以 `PYTHONPATH=. .venv/bin/python artifacts/memory-probe-v2/execution/run-remaining-004.py` 启动。它先恢复原四个来源中未完成的三个（已完成 SymPy 不重跑），然后依次执行固定记忆、时机、检索、writer、reader、累积及外部确认。失败后停止并保留所有记录；不允许通过重复调用跳过 infrastructure failure。脚本 001–003 的启动/停止记录保留，其中导入路径与认证预检失败没有新增模型调用。

当前结果快照：`artifacts/memory-probe-v2/reports/interim-auth-blocked-002/study-summary.zh.md`。这是中间状态，不能据此声称完成全部实验或证明记忆不会增加回归。

2026-09-19 用户同意后，Codex 与 Claude 均通过官方 fresh login 修复到 READY，generation=1，临时凭据容器清理有证明。无宿主 ambient auth 读取。`run-remaining-004.py` 已启动，按新 recovery stage 保留原先失败并继续；登录阻塞已解除。

在 stage4 首次 dispatch 前，依据来源卡审计补强 writer 输入：改用来源问题、实际候选 diff 和逐次正式判定，不把已有卡片的自述直接作为事实。三种 writer 使用完全相同的冻结输入，源码归档也移到第一次 writer 调用之前；已运行的 stage1–3 卡片和结果均不变。
