# RSI 较弱读者实验进展（2026-11-14）

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

已找到达到本轮预定门槛的较低 effort 配置：Claude Sonnet 5 LOW，两个全新会话先实现再复核，共享每次 900 秒预算，新鲜筛查 3/3、确认 5/5，固定回归和清理均为 8/8。两阶段独立核验通过，完整窗口已关闭。Codex Sol 6.1 LOW 也按新流程完成资格和三次原题筛查，目标 0/3、固定回归和清理 3/3，未达标。所有失败和两个完整窗口均已封存。

source v4 在 `exp-19487` 上真实求解和正式评测通过，随后完成独立的只读 LOW/90 秒捕获。新卡片通过严格来源准入，cohort 已关闭。卡片 canonical SHA 为 `e9857c428ee10d88ab4f559daf75d64746d9235a27d6dde7433cc672295a0ad5`。捕获产物符合字段和字节限制；模型是否实际执行了提示中的自检程序仍为 `unknown`。来源合格和迁移效果需要分别检验。证据见 source 准入（`artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/source-source-admission-001.json`）及 source 独立审计（`artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/source-independent-audit-001.json`）。准入文件 SHA：`539a3a11f5f01538d3e8880d7c38ce49bddef6f99049eae9205b09cc66f21e12`。

读者结果如下；每行只统计本轮实际启动的新鲜样本：

| 条件 | 原目标通过 | 固定回归通过 | 本轮判断 |
|---|---:|---:|---|
| Claude Sonnet 5，实际 LOW，旧 `3fb` 卡片、default-v2 | 1/3 | 3/3 | 未通过稳定性筛查 |
| 同期 Claude Sonnet 5，实际 LOW，NONE | 3/3 | 3/3 | 本轮对照结果，尚未完成独立 3+5 |
| Codex Sol 6.1，实际 MED，新 `e985` 卡片加公开执行挑战流程 | 0/3 | 3/3 | 未通过稳定性筛查 |
| 独立 Claude Sonnet 5，实际 LOW，NONE 新鲜 3+5 | 7/8（筛查3/3，确认4/5） | 8/8 | 未通过稳定性确认 |
| Claude Sonnet 5，实际 LOW，双会话实现与复核，`002` | 8/8（筛查3/3，确认5/5） | 8/8 | 达到本轮预定的稳定性门槛 |
| Codex Sol 6.1，实际 LOW，NONE 双会话实现与复核 | 0/3 | 3/3 | 未通过筛查，五次确认未激活 |

Claude 六次均为有效质量结果，清理和回归均为 6/6；独立审计的完整性检查通过，带卡片条件未获接受。旧卡片 canonical SHA 为 `3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9`。本轮结果显示该有限配置不稳定，六个样本不足以确定记忆干扰的因果机制。此前旧卡片的 3/3 和其他 NONE 条件的历史结果均不并入本轮。见 Claude 筛查独立审计（`artifacts/rsi-memory-v1/claude-low-3fb-stability-development-20261114-001/screen-independent-audit-001.json`）及 整体闭合记录（`artifacts/rsi-memory-v1/claude-low-3fb-stability-development-20261114-001/cohort-closure-001.json`）。

Codex 三次均为有效质量失败。审计验证了实际 MED 参数、两个原生子会话、两个 host 检查批次、同一 900 秒 lease、卡片进入两个实际 native 输入，以及时钟和清理证据；三次机械机制门均通过。provider 消息可见性和模型是否应用卡片仍为 `unknown`。见 Codex 唯一候选独立审计（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/candidate-independent-audit-001.json`），SHA：`fed0eb55f789caf4122316477636f1eb827b60b069809c57dbb406995c2f4433`。

Codex 后续阶段按一次注册后的资源优先级决定停止激活。已启动的候选三次全部完成并封存；旧卡片对照 3 次、NONE 对照 3 次及条件确认 5 次均保持未激活。这项决定没有改写预注册协议，也不能作为预注册的 futility 规则引用。本轮缺少同期对照，因此不作新旧卡片相对效果或增益判断。

- 未激活阶段优先级决定（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/unactivated-phase-priority-decision-001.json`），SHA：`fa533e2c28148c71a0c04e934c6b742bb88d18abb7fc2fa8e1d0c6c1e044d76d`。
- Codex 整体闭合记录（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/cohort-closure-001.json`），SHA：`5c0fba7154735501aad1c9fb6a8e78b61a041abcf6700048e4949fb5ea89674f`。

Codex 首份派生报告由系统 Python 调用，其 tiktoken 0.12.0 触发冻结验证器要求 0.9.0 的版本拒绝。该报告原字节保留；改用项目 `.venv/bin/python`、本地缓存和正确的全局 RSI artifact 根重新派生后，报告 `issues=[]`。纠正发生在唯一 FIRST 审计之前，三次 run ID 和正式判定相同，模型及正式评测重跑均为 0，668 项冻结输入全部保持一致。没有修改生产代码或验证规则。

| 留存文件 | SHA-256 |
|---|---|
| 首份调用错误报告（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/reports/candidate-invocation-python-error-001/stage.json`） | `603bbe9fc2374815b9b06ff6a34d1b726e05e4898e8a304d1280d5084eeaf7d1` |
| 纠正后报告（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/reports/candidate-002/stage.json`），与 canonical `candidate-001` 字节相同 | `8900f55a32a51238a059a158087102b7bfcf68ec559f1db02688918fe743c5eb` |
| 调用纠正记录（`artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/report-invocation-correction-001.json`） | `1313c54b888e2da4d099cd769f0de5ea24b710c2828d151d520ff9bb23799693` |

独立 NONE 验证的三次筛查全部通过，随后五次确认中第 4 次目标失败，另外四次通过。八次回归、清理、实际 LOW 参数、单 native、输入及连续时钟证据完整；两阶段独立审计都确认记录完整，确认接受结果为 false。旧 NONE 对照或更早的 7/8 均未计入这八次，也没有替换失败。见 NONE 确认审计（`artifacts/rsi-memory-v1/claude-low-none-stability-development-20261114-001/confirm-independent-audit-001.json`）及 整体闭合记录（`artifacts/rsi-memory-v1/claude-low-none-stability-development-20261114-001/cohort-closure-001.json`）。闭合 SHA：`4d2d0c9efc5464cdacff67081fe2479da899416d82e92ba49c640c891a4b2664`。

下一方法使用两个全新 Claude LOW 会话：先实现，再依据公开契约、真实工作区差异和公开测试复核，有可证实的问题才修复。第二阶段不接收第一阶段的最终解释或正式隐藏评测反馈。两阶段共享同一份 900 秒、100 请求和 4 并发限制，第二阶段只获得真实剩余预算，全部完成后只有一次正式评测。约 600 秒留时属于第一阶段的提示建议，并非硬切片；时间耗尽或缺少第二阶段不能合格。新 workflow 需要新的公开执行资格及全新的原题 3+5，尚未声称检查语义已执行、认知独立或实际质量改善。

双会话方法的 `001` 公开资格运行原始目标、回归和清理通过，两个全新实际 LOW 会话、共享预算和最终一次评测的证据也完整。不过，冻结的 `plan_support.clock_observation` 把合法阶段目录传给只接受普通文件的校验函数，导致原关闭记录为 clock-unproven。独立审计重算原始 UTC/monotonic 记录通过，但按冻结规则仍拒绝它与原关闭记录的连接，唯一 FIRST 为 `BLOCKED / accepted=false`。原题筛查 3 次和确认 5 次均未启动。这属于流程验证缺陷，不能记为模型质量失败，也不能把原资格改记为通过。见 窗口关闭记录（`artifacts/rsi-memory-v1/claude-low-implement-review-development-20261114-001/cohort-closure-001.json`），SHA：`24f0213748d2d756dc5a1ca1a93bb52bc7261ce3c67e66c8ba77a37b6be441e9`。

`002` 仅修复验证器的文件路径表达式并更新窗口身份，模型、角色文本、原题和 900 秒预算保持一致。真实闭合元数据及篡改反例的 8 项时钟检查、8 项阶段检查、3 份配置验证已通过。生产源码未改，原 116 个模块的离线验证只在当前源码字节全部一致的条件下复用。其新公开资格原始目标、回归、清理及实际 LOW 双会话链通过，独立 FIRST 为 `PASS / accepted=true`（46 项检查，时钟 verified）。见 002 资格审计（`artifacts/rsi-memory-v1/claude-low-implement-review-development-20261114-002/qualification-independent-audit-001.json`），SHA：`60493f297673e2268674a9068fe90f00ec98b068e2188c60cd9e852a7c129207`。

随后原题筛查三次的目标、固定回归、清理和实际 LOW 双会话机制全部通过，唯一独立 FIRST 为 `PASS / accepted=true`（88 项检查，时钟 verified）。见 002 筛查审计（`artifacts/rsi-memory-v1/claude-low-implement-review-development-20261114-002/screen-independent-audit-001.json`），SHA：`e959504f0521748bee9fe36f18217ddf47a1261efbc7b9f88b429df4d3fa794c`。

五次全新确认也全部通过目标、固定回归、清理及双会话证明，唯一独立 FIRST 为 `PASS / accepted=true`（130 项检查，时钟 verified）。见 002 确认审计（`artifacts/rsi-memory-v1/claude-low-implement-review-development-20261114-002/confirm-independent-audit-001.json`），SHA：`cf567951baefcad7b67408a9f6c5d76ea0b5df15bcb4d194dbe542e18914f310`；整体关闭记录（`artifacts/rsi-memory-v1/claude-low-implement-review-development-20261114-002/cohort-closure-001.json`），SHA：`ed89222fc17d9dbe6c4cfff7d428c6767501c7804ae8abf1cc71068e75b88618`。8 个原题样本均为本窗口新鲜运行，资格样本和历史成绩未并入，没有失败替换。该结果满足有限开发任务的预定门槛，尚不能归因于某一机制或声称总体可靠率、全局最弱配置。

新的 Codex 候选使用同一 Sol 6.1 模型的 LOW effort、CLI 0.159.1 和两个全新会话，仍共享单次 900 秒、100 请求和 4 并发限制，不注入卡片，不增设 host 检查器，最后仅正式评测一次。它使用独立的新 LOW4 诊断绑定；旧 MED 配置与准入规则保留。123 个受影响测试模块实际运行结果为 3719 项通过、24 项原生 CLI opt-in 测试跳过、3 项既有 warning，434 个源码与测试快照文件在运行前后保持一致，UTC/monotonic 连续。见 新源码完整验证（`artifacts/rsi-memory-v1/codex-low-implement-review-development-20261114-001/offline-validation-result-003.json`），SHA：`6d45abfabb36bb35337acc0d8966e503d618b2f8bb2ee226d459b1027b4928f5`。前两次失败验证记录保留，分别包含沙箱权限与新增配置测试分类、请求构造的遗漏；生产 wire 和网络限制断言没有放宽。以上是代码与配置证据，模型实际 LOW4、双 native 及原题质量仍须由新的公开资格和正式运行证明。

Codex LOW 新公开资格的原始目标、回归、清理通过，独立 FIRST 为 `PASS / accepted=true`（48 项检查）。实际 gpt-6.1-sol LOW4、两个全新 CLI/thread、同一 900 秒 / 100 请求 / 4 并发预算、一次正式评测及连续时钟均已验证。见 Codex LOW 资格审计（`artifacts/rsi-memory-v1/codex-low-implement-review-development-20261114-001/qualification-independent-audit-001.json`），SHA：`5ecf1205647c2507ff6b3707e2c34730d4afbf847d88aa03536dec13c13221ce`。

其三次新鲜原题筛查均为有效质量失败，目标 0/3、固定回归 3/3、清理 3/3，机械机制及实际 LOW4 证明完整。唯一独立 FIRST 的证据检查 `PASS`（90 项全过，issues=[]），质量接受结果为 `false`。见 Codex LOW 筛查审计（`artifacts/rsi-memory-v1/codex-low-implement-review-development-20261114-001/screen-independent-audit-001.json`），SHA：`1b129213459a7565904edde5b057b6596ec072eb18cf78230a9cbb2baa3c908f`；整体关闭记录（`artifacts/rsi-memory-v1/codex-low-implement-review-development-20261114-001/cohort-closure-001.json`），SHA：`eebfc99919dd110049b7942f753d9a2b17529684c10e310bcfb17f8038a8c581`。按预定筛查规则，后续五次确认未激活；没有重跑或替换失败。资格样本、Claude 样本及此前 Codex MED 成绩未计入这一组。

所有已完成原题读者样本保持单次 900 秒求解、一次正式提交及评测，使用原目标的 1 项 F2P 和 8 项 P2P。回归结论限定在这些固定检查；全项目回归、retention 和 held-out 均未在本轮取得证据。上述 Claude LOW 双会话流程可作为已达到预定门槛的开发基线；新的 Codex LOW 候选未达到相同门槛。全部自有进程和容器已退出，最终源码封存核对通过。
