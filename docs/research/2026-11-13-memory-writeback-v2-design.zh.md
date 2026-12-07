# 记忆写回 / 使用 v2：第一轮 RSI 候选（2026-11-13）

状态：已接入并通过真实公开路径资格检查；exp-19487 已生成 v2 卡片。Codex 的 v2、paths、parameter 三轮开发比较已闭合，三个候选版本分别为目标 0/3、固定回归 3/3，未达到冻结门槛。独立 Claude LOW reader 已接入并通过公开三控制资格；原题开发比较为 NONE 3/3、v2 3/3，固定回归与清理均通过，零目标通过率增益，未准入额外确认或 held-out。完整结果见 `artifacts/rsi-memory-v1/claude-low-lessons-v1-development-20261113-002/RESULT.zh.md`。
代码：`src/agent_memory_lab/experiment_orchestrator/memory_probe_memory_v2.py`
测试：`tests/unit/test_memory_probe_memory_v2.py`（与 v1 相关测试合计 116 项通过，Python 3.11）

## 为什么要改

开发集证据（sympy `exp-19487 → rel-19484`）：v1 卡片
（`artifacts/memory-probe-v1/20260918-pilot-001/memories/d9ac53ab170db9ef.json`）记录的是 source 的补丁配方，
触发条件是“sign 不能 rewrite 成 Abs”。target 需要的却是 source 确立的不变量，以及“修复要在组合场景里也成立”。
matched 组和 none 组都没有通过目标测试。既有候选语义分析见 `2026-11-12-codex-rel19484-root-cause.zh.md`。后续真实实验表明卡片正文已正确交付，候选也应用了相关恒等式；“记忆只保存补丁配方”不能作为失败的唯一已确认原因。target 已有 `rewrite(Abs)`，不存在补齐该 API 即可解决的问题。

## v2 改了什么（v1 代码与已封存的 hash 不变）

| 环节 | v1 | v2 |
|---|---|---|
| 写回字段 | trigger / scope / failed_approach / correction / explanation / preserve / do_not_apply_when | **invariant**、**concepts**、**affected_surfaces**、**verification_contexts**、trigger、change_summary（不含补丁正文）、preserve、do_not_apply_when |
| 写回提示 | 记录尝试过程与修正 | 明确要求“记录能泛化的东西，而不是如何重放这个补丁” |
| 选取 | 按实验臂固定注入 | 按 concepts 与当前公开题面的整词重叠选取，0 重叠不注入，最多 2 张 |
| 使用 | 卡片 JSON 加通用说明 | 加入固定的、与任务无关的 4 步应用协议：判断是否适用 → 优先修在不变量生效的层 → 除了题面例子，也在 verification_contexts 中、用被测代码的默认类型和默认假设做检查 → 当前需求优先 |

准入规则不变：source 的目标与回归必须都通过；身份由调用方提供；不得包含隐藏评测信息。

## 过拟合风险（必须如实记录）

第 3 步协议中“使用默认类型和假设，而不只用题面例子里的类型”这一点，是在看过 rel-19484 隐藏测试之后才写出来的。
措辞与任务无关，测试也检查了协议文本不含 sympy、sign、abs、simplify、django、sphinx 等词，但设计动机仍然受过污染。
所以它在 sympy 上的任何收益只算开发信号，有效性以 django-16 held-out 的结果为准
（见 `artifacts/rsi-memory-v1/heldout-commitment-20261112/`）。

## 开发期实验（在 Mac 上用现有运行器执行）

固定设置：Codex `gpt-6.1-sol` / medium（与此前 0/89 的基线相同），900 秒，无网络，全新会话。

1. **source**：exp-19487，用 v2 写回提示捕获卡片。只有目标与回归都通过才能形成卡片。
2. **target**：rel-19484，三个实验臂，每臂 3 次：
   - none
   - v1 原卡片（d9ac53ab）
   - v2 lesson
3. **负迁移检查**：在其余 sympy rel 题上，用 exp-18199、exp-19487、exp-21055 三张 v2 卡片累积后的状态，与 none 成对运行。
4. **冻结门槛**：v2 在 rel-19484 上优于 none、在其他 sympy 题上不低于 none、回归零新增，才冻结。
   达不到就进入下一轮 RSI，只修改写回提示、选取规则或使用协议这三个模块之一，并分别记账。
5. **held-out**：冻结后在 django-16 上按顺序运行整个序列（exp 写回、rel 使用），与 none 成对，每条件至少 3 次。

开发期可以先用 `artifacts/rsi-memory-v1/diagnosis-codex-rel19484-20261112/hidden-assertion-probe.py`
离线判定 rel-19484 候选，约 10 秒一个。最终结论仍以正式评测为准。

## 运行器接入（Codex，2026-11-13）

- source 的 `capture_format=transferable-lesson-v2` 调用 v2 提示与严格读卡；目标与回归双通过、已评测候选保持不变，才接纳卡片。
- 新增独立 `codex01591-memory-v2` 客户端及 `codex-sol61-medium-memory-v2` profile。原 NONE-only 客户端的限制不变；新路径不继承旧原生 hook 证明。
- solver 为 `gpt-6.1-sol` / MED，每个 attempt 900 秒；成功后的 source 写回是**另外的 LOW / 90 秒**阶段，成本和实际 wire 分开记录。本轮 source 每题只允许 1 个 attempt。
- v2 bank 的来源按实际 source 运行、卡片字节、capture、候选快照、清理和固定 source pool 验证。按公开题面选至多 2 张整卡；没有命中或无法完整装入预算，就与 none 一样不暴露卡片内容和应用协议。共同的历史空上下文模板保留。
- 原 v1 pilot 卡片由有限 legacy bridge 验证其原 plan、报告、capture 与三个候选树，不伪造现代 RSI 来源。它来自历史 `gpt-5.6-sol` / MED / 300 秒 source，因此 v1 对 v2 是整组条件比较，不能归因于单一写回文案。
- 报告记录完整 bank、选中 ID / SHA、概念命中、聚合注入正文摘要，以及空选取。runtime 的单卡事件仅是代表 anchor，不声称每张卡都有独立曝光事件。
- Docker 资格检查发现新 CLI 在只读 capture 上额外需要空 `.aws` mount target。仅 0.159.1 在冻结候选前预建该目录，旧准备逻辑保持默认；没有放宽 sandbox 或只读权限。新旧权限检查合计 6 项通过。

实验配置、冻结启动器及生成器见 `experiment_plans/rsi-memory-v1/memory-writeback-v2-development-20261113-001/`。生成器只从实际成功且通过准入的 source 卡片生成后续配置，拒绝占位 SHA；真实 source 和三臂比较已闭合。因目标开发门槛失败，未运行额外 source、36 格负迁移检查、确认或 held-out。完整项目测试排除会读取 django held-out 参考解的 smoke 模块；其余测试结果（包括失败）保存在对应实验 artifacts 中。


## 本轮已完成的验证与当前进度

- 完整项目测试（排除 held-out reference smoke）：7070 通过、138 失败、45 跳过。失败按既有 sidecar/native-hook 契约漂移、镜像源码闭包锁漂移、过时测试夹具分别封存，未改旧 hash；这不是全套通过。
- v2 及受影响路径的 17 个专项测试模块：571 通过，24 个旧客户端真实调用 opt-in 测试跳过。新旧写回权限 Docker 检查：6 通过。
- 真实公开资格：source 成功写出 v2 卡片；target 的 none、概念命中 v2、零命中 v2 三控制均目标/回归通过。正例真实注入 7 次，零命中 0 次。source 和 target 独立元数据审计均通过，资源退出已核对。资格只证明路径，不证明迁移收益。
- 真实开发 source `exp-19487`：一次目标/回归通过，MED 7 次请求，独立 LOW capture 2 次请求；只读候选保持不变。v2 卡片内容 SHA 为 `3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9`。独立审计通过。
- `rel-19484` 的 9 格比较按 none / 原 v1 / 新 v2 交错顺序完成，每臂目标 0/3、固定回归和清理 3/3。后续仅改使用协议的 paths、parameter 两轮也各自目标 0/3；全部失败保留，没有用补跑替换。
- 后两轮对应代码及受影响路径的离线检查为 2536 通过、24 跳过。Claude reader 及缓存观察器兼容修复后的最新检查覆盖 88 个模块，2748 通过、24 跳过；不表示完整项目全绿。跨轮证据总结位于 `artifacts/rsi-memory-v1/claude-low-clean-none-current-requalification-20261113-002/related-closed-iterations-001.zh.md`。
- Claude LOW 新 reader 的公开三控制目标/回归/清理均通过，106 项独立检查 PASS；原题六次开发比较 NONE / v2 各 3/3，188 项首次独立检查 PASS、推广接受为 false，原因是目标增益为零。478 项冻结文件直到审计完成均未变，资源已退出。此前 LOW 的 3+5 重新资格验证仍为 7/8，不与新样本合并，也没有据此宣称找到了稳定或最弱配置。

产物位于 `artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/`。Django held-out 解题、参考解或评测细节未提供给机制设计者；常规套件加载可执行不透明的资产完整性哈希，因此这里不声称文件从未被任何测试框架打开。正式 held-out 运行仍需机制冻结后按用户约定确认。
