# 参数实例化使用协议：R3 开发对照

本轮只新增使用协议 `transferable-lesson-parameter-v1`，以 R2 的 `transferable-lesson-paths-v1` 为父对照，不再把原 v2 放进本轮 main9。R3 在父协议第 3 步末尾追加一个要求：公开证据足够时，用默认类型及有依据的假设，把适用不变量的输入参数替换为一个小的结构化输入；先记录构造并推导期望行为，再求值，修复后复用同一检查。证据不足时应说明局限，不能补造需求。

这是指令与输入选择策略的干预。自报“先记录”“未改检查”或“已运行”不构成执行观测，也不证明检查的不可变性；正式质量仍以原评测、实际请求元数据和清理证据为准。既有其他工作流已经要求 expected-before-actual，本轮的新差别是对不变量形式参数做结构化实例化，不宣称该通用原则是新发现。

顺序和固定配置：

1. `parameter-qualification-targets.json`：公开 3 格为 numeric-related 的 NONE、新协议正命中、render-related-python 的新协议零命中。复用已闭合 numeric 卡 `1e0b9975c51ab5e60330558750b137e07757bd80d3b8c45696c6ee808df4de70`。必须验证新正文实际被输送及零命中时不输送正文；这些控制不算原题质量样本。
2. 公开 3 格整体终态、全部专属资源退出、报告及独立审计通过后，才可准入 `parameter-development-rel19484-three-arms.json`。
3. main9 固定交错 NONE → paths-v1 → parameter-v1，重复 3 次。两个记忆条件都用同一张已形成的 exp-19487 卡 `3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9`，本轮没有 source cell，不重捕获 source，不改变写回提示、来源池、概念选择器或卡片字节。

两份配置均沿用 `codex01591-memory-v2` / `codex-sol61-medium-memory-v2`、同一固定 solver lock、gpt-6.1-sol MED4、每次最多 100 请求、并发最多 4。每格必须是全新工作区、会话、尝试和评测，solver 各 900 秒、idle 800 秒、最终 evaluation 各 120 秒、单次目标尝试。公开 3 格 solver 上限合计 2700 秒、原题 9 格合计 8100 秒，另计评测及生命周期成本。保留的 `source_seconds=900` 和 `source_attempts=1` 是纯 target 配置中的未使用字段；旧 source 的 MED 求解和额外 LOW/90 capture 成本仍属于原记录，不制造新的 source 总预算。

来源与决策见新 artifacts 目录中的 `preparation-001.json`：绑定 R3 决定 `iteration-003-decision.json`、R2 闭合 `02c7d2ba8a15f8445975a66997731fc37fd63453a14fdc5f9229a84c8350a42c`、R2 开发诊断 `dbfe83e388527c418dbd5116b9d0a780595c014fd59d3d44b93216c058e790ab` 的元数据引用，以及两张真实卡片的文件哈希、原 source 独立审计、source 报告和严格准入记录。这里只绑定诊断文件哈希，不在配置中加入其隐藏语义。独立公开盲审产物如另行归档，以新增引用记录绑定，不修改已经封存的决定或准备文件。

当前配置准备不等于执行准入。接口落盘后可单独记录离线 `validate_config`；root 还须冻结本轮当前实现与 source pins，并生成新的 preflight。原配置、旧卡片、候选补丁、失败记录和封存哈希都保持。

后续门槛继承 R2 的 `post-main9-gates-001.json`，本轮候选指 parameter-v1：

- 候选自己的 3 次筛查全部为有效 target+regression+cleanup PASS，才可另行登记 5 次全新确认。同条件、同卡片须达到 3+5 的 8/8；失败、无效或未知都不能用替补消除。NONE 和父 paths 对照不并入候选重复次数。
- 精确单卡稳定后，才形成其余两张合格 source 卡，组建既定 3 卡银行并运行原定 36 格 retention。任务集合、全 guard 别名簇、唯一显式 replay 边、配对负迁移和 task-level 不低于 NONE 的规则均不变。单卡 8/8 不自动迁移到银行上下文。
- 机制收益须相对同时期 NONE 有开发收益，不能只比父 paths 好；还须无新增 P2P 回归、保留全部原始分母并通过既定 retention 门槛。无收益或不稳定就保留结果，另开有版本的新迭代，不继续同条件抽到通过。
- Sympy 已披露隐藏测试，R3 决策受开发诊断影响，只能算受污染的开发证据。冻结并准备具体 held-out 方案后，仍须先取得既有用户确认；不得提前进入 Django private、reference、candidate 或 eval 细节。
