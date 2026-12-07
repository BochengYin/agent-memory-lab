# 较难 repository / task 的本地历史证据

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-09-19。本次只读取已有协议、公开任务描述和运行结果元数据；没有启动新实验，没有读取隐藏测试正文或 reference patch。结论用于下一轮选题，**不是 repository 难度排行榜，也不是 memory method 的正式排名**。

历史记录确实包含更难的任务。最符合“复杂功能实现”的现成候选是 **FeatureBench / Pandas 的三个 large feature tasks**；SymPy 的部分任务也持续未解出，适合补充算法推理型难题。Sphinx 有一组稳定未解出的任务可以作中等规模对照。Django 既有困难题，也有显著的评测成本，必须把“难解”和“测试慢”分开。

用户已指定今后使用 Codex 最低 effort（用户称 light；实际支持名称及请求参数以执行前验证为准）和 Claude Code low。**下面是历史配置的结果，不是该新配置的校准结果。** 当时 diagnostic 声明为 medium，最多三次提交，每次绝对上限 1,800 秒 / 无进展上限 600 秒；capture 为 low / 90 秒。模型是 `gpt-5.6-sol` 和 `claude-sonnet-4-5-20250929`。旧 Claude runtime 的 medium / low 标签曾映射到相同 provider profile，不能据标签推断实际思考预算。

证据：[协议与预算](../learning-v1.md#canonical-per-position-workflow)、实际冻结 model bindings（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/protocol-manifest.json`）、[effort caveat](2026-09-18-learning-runtime-audit.md#measurement-and-effort-caveats)。

## 最近完整保留的 engineering cycle

取 `closed-loop-78ae7c-20260827/cycle-0014`，不把 14 次修复循环当成独立重复实验。该 cycle 为 24 planned / 23 started / 9 sequence completed / 14 partial / 1 not started；完成 147 个 task-positions，其中 73 solved、74 ordinary unsolved。`protocol_complete=false`，`formal_score_allowed=false`。

下表按每份已完成 `position-*.json` 计数，**分母是跨方法的已完成位置，不是不同问题数**；未完成位置、timeout、基础设施中断和 not-started 不冒充解题失败。三个方法为 none、AI Wiki、self-improvement，不构成三次同配置独立重复。

| Agent / scenario | 已完成位置 / 原计划位置 | Solved / 已完成位置 | 已完成位置内 diagnostic attempts | Run 覆盖情况 |
|---|---:|---:|---:|---|
| Claude / Pandas | 9 / 9 | 0 / 9 | 27 | 三方法均完整完成 3 题，均 0 / 3 |
| Claude / SymPy | 18 / 30 | 4 / 18 | 46 | self-improvement 完整 2 / 10；none 前 8 题 2 solved 后中断；AI Wiki 无完成位置 |
| Codex / SymPy | 18 / 30 | 5 / 18 | 46 | 三方法分别完成 5、8、5 题，均为 Partial |
| Codex / Sphinx | 32 / 48 | 17 / 32 | 63 | none 完整 9 / 16；self-improvement 完整 8 / 16；AI Wiki 无完成位置 |
| Claude / Sphinx | 0 / 48 | unavailable | 0 | 无已完成位置，不能判断题目难度 |
| Claude / Django | 40 / 48 | 24 / 40 | 81 | self-improvement 完整 9 / 16；AI Wiki 完整 10 / 16；none 前 8 题 5 solved 后中断 |
| Codex / Django | 28 / 48 | 23 / 28 | 40 | self-improvement 完整 11 / 16；另两方法均前 6 题 solved 后中断 |
| Codex / Pandas | 2 / 9 | 0 / 2 | 6 | 只有 AI Wiki 完成前 2 题；其余及后续为 timeout / no-progress Partial |

这里的 `0 attempts` 仅指**完成位置内**没有 attempts，不能理解为 provider 未运行。status 还保留了未完成位置中的工作，因此全 status 是 337 diagnostic attempts，完成位置内合计 309。

计数来源：dispatch-status.json（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/dispatch-status.json`）、protocol-manifest.json（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/protocol-manifest.json`）、runs 位置文件示例（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/001/position-001.json`）。预算、覆盖、timing 的既有审计见 [2026-09-18 runtime audit](2026-09-18-learning-runtime-audit.md)。

## 具体候选任务

### 1. FeatureBench / Pandas：最直接的复杂实现候选

[long-v1 当时就把它定义为 fewer, larger feature tasks](../long-v1.md#suite-contents)。三个实例均已经有离线 repository scenario 和 evaluator route；不是现在才假设需要引入的新 repo。

| 本地 task ID / 上游 instance ID | 公开要求概括 | 公开接口声明规模 |
|---|---|---|
| `large-test-info` / `pandas-dev__pandas.82fa2715.test_info.d8a64ebf.lv1` | GroupBy 分组、分割、Grouper、分类类型和索引关系 | 22 个不同 Path 声明、42 个 def 签名；公开题面 2,989 行 |
| `large-test-all-methods` / `pandas-dev__pandas.82fa2715.test_all_methods.c74b49a1.lv1` | GroupBy 聚合、统计、累计、shift、fill、transform 等行为 | 2 个不同 Path 声明、29 个 def 签名；公开题面 2,687 行 |
| `large-test-describe` / `pandas-dev__pandas.82fa2715.test_describe.3b919815.lv1` | 数据类型和存储后端、转换、索引验证、分类数据等 | 11 个不同 Path 声明、25 个 def 签名；公开题面 1,518 行 |

接口计数排除了题面中的 clarification 示例，统计的是**公开声明**，不是实际应修改的文件数、patch 大小或 reference solution 规模。

公开题面：[info](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-info.md)、[all-methods](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-all-methods.md)、[describe](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-describe.md)。上游 ID 和版本见 [source metadata](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/private/source_metadata.json)。

难度信号来自 Claude 三个完整 runs 的 ordinary unsolved，而不是 Codex 的中断。Claude 每题每方法都用了 3 次 diagnostic attempts；这 9 个位置总 agent 时间约 2.60 小时，fresh evaluator 总时间约 4.94 分钟。可见主要成本是求解。旧完整运行也说明它可能形成另一种极端：**难到 source 都做不出来**。新 minimum-effort 下需要先检查能否在适当工具/试错预算内完成一个 source。

同时，当前 Pandas scenario 的 `pair_map` 是空对象；三个任务共享 GroupBy / dtype 等主题，**不等于已经验证了记忆迁移关系**。可以先把它用作复杂单任务及 source-learning 校准，再决定后续 transfer / retention 任务，不能直接把三个连续任务称为已验证的 accumulation 链。

### 2. SymPy：有稳定失败信号的算法类题

最新 cycle 中，以下三个题在有完成结果的五个 agent × method 条件中均 ordinary unsolved，每题合计 15 次 diagnostic attempts：

- `exp-18199` / `sympy__sympy-18199`：`nthroot_mod` 漏掉零根。
- `rel-17377` / `sympy__sympy-17377`：`nthroot_mod(13, 8, 9)` 抛出异常。
- `rel-18212` / `sympy__sympy-18212`：公开题面同样是零根缺失。

这五个条件是 Claude self-improvement / none 与 Codex 三方法，不是五次同配置重复。完整的 Claude self-improvement SymPy run 为 2 / 10 solved；相关题还包括 `rel-19558`（替换无穷大触发 NaN 比较异常）、`rel-21203` / `rel-21309`（assumptions）、`rel-9384`（Piecewise refine）。

证据：[SymPy 任务映射](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/private/source_metadata.json)、[exp-18199 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/exp-18199.md)、[rel-17377 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-17377.md)、[rel-18212 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-18212.md)、Claude 完整 run 首题结果（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/007/position-001.json`）。

这是历史上的“难解”证据，不能仅凭短题面证明需要复杂跨模块实现。零根 source 与 related 的题面甚至相同，应先排除重复题及“只记住答案”的退化迁移；新一轮不应继续只选已验证有适用性问题的 `exp-19487 → rel-19484` 配对。

### 3. Sphinx：较可控的中等规模候选

Codex none 和 self-improvement 两条完整链中，下列 7 个任务均未解出，每题两条件合计 6 次 diagnostic attempts：`exp-8282`、`exp-10614`、`exp-11510`、`rel-8127`、`rel-8588`、`rel-11620`、`rel-7418`。

其中较值得进一步看公开代码依赖的是：`exp-8282` 的 overloaded callable / autodoc type hints，`exp-11510 → rel-11620` 的 source-read / include / BuildEnvironment 行为，`exp-10614` 的 SVG inheritance diagram 相对链接。已有任务映射提供候选关联，但仍需验证 source 的经验确实解决 target 的剩余缺口。

证据：[Sphinx 任务映射](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/private/source_metadata.json)、[exp-11510 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-11510.md)、[rel-11620 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/rel-11620.md)、none run 首题（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/022/position-001.json`）。Claude 在该 cycle 的 Sphinx 无完成位置，不能写为 Claude 0 / 16。

### 4. Django：有困难题，但先区分求解与评测成本

`exp-16820` 在四个已完成条件中均未解出；`rel-25916`、`rel-32260`、`rel-34525` 在各三个已完成条件中均未解出。但 Django 占最新 cycle 已完成位置 fresh evaluation 时间的 96.4%，其中 position 7 的一些评测需 875–894 秒。它适合作为慢测试外部验证，不宜仅因耗时长就成为下一轮优先复杂任务。

证据：[Django task map](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-django-16/private/source_metadata.json)、[runtime audit 中的 evaluator 成本](2026-09-18-learning-runtime-audit.md#latest-cycle-observed-work)。

## 对下一轮选题的判断

优先顺序建议为 **Pandas 复杂 feature 校准 → SymPy / Sphinx 具体困难题的适用性审查 → Django 慢测试确认**。这体现不同用途，不是按 repo 名排序模型能力。

先选一个 Pandas 大任务，在用户要求的 minimum effort 下观察 source 是否能在有限试错预算内获得可靠成功。如果始终失败，先调任务范围、工具反馈或时间预算，不能靠无限重试创造学习素材；也不能把正式任务拆分后的成功写成原任务成功。能完成后再选择不同但有共享机制的 target，同时保留不相关与前提冲突任务。已有大任务和失败记录足以支持走这条路线，无需再用合成小题作为主要能力证据。

历史 long-v1 的“前九个 runs 都在第一题耗尽五次 attempts”属于旧 fail-fast 协议事实，后一个 run 为 infrastructure abort。它没有覆盖整条任务链，也不能替代上述逐位置结果；见 [learning-v1 为什么改协议](../learning-v1.md#why-the-evaluation-question-changed)。
