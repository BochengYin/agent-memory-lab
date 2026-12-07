# RSI memory：真实任务筛选与迁移边审查

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-10-27。此记录完成选题审查，没有启动模型实验、安装环境或修改旧 benchmark。机器可读元数据见 task-candidates.json（`artifacts/rsi-memory-v1/discovery/task-candidates.json`）。

**先校准 Sphinx 的类型注解解析，再校准 SymPy 的 assumptions 传递。** 这两组都有明确的公开需求、现成的冻结源码和正式 evaluator；第二组需要先取得成功的 source 经历。Sphinx include 事件作为第三组补充。Sphinx SVG 和 tuple 两组更适合能力保留、完成率天花板或效率探针。这里选择的是具体任务组合，不是宣称整个 repo 难度适中或已经证明 memory 有益。

## 审查边界

读取内容限定为：`public/coding_tasks/*.md`、`scenario.yaml` 中的任务 ID/源码 revision/evaluator 元数据、`private/source_metadata.json` 的关系与版本元数据、冻结 repository bundle 指定 revision 的生产源码、旧 `position-*.json` 的 verdict/attempt/evaluation timing 字段，以及已有研究报告。没有读取 `private/hidden_tests` 正文、`private/reference_solutions` 正文或 solver 的原始 provider 输出。源码检查是在临时 bare git 仓库中按冻结 revision 执行 `git show <revision>:<production-file>`，没有读取未来 commit 的 patch。

本文看过 target 公开问题和生产基线，因此是 **target-aware 的选题审查**。本文、candidate descriptor 和下文关于 target 路径的判断不应进入 source writer 的输入。writer 只能从 source 公开问题、source 基线、其真实尝试的生产 diff 与可验证执行证据生成经验；不能把这里对 target 的诊断改写成“历史经验”。

## 七条具体候选边

| 优先角色 | Repo / source → target | 可迁移历史知识与剩余缺口 | source 修复在 target 中？ |
|---|---|---|---|
| 第一组校准 | Sphinx `exp-8627 → rel-8588` | 同一 `struct.Struct` 类型在运行时注解、全名显示与 postponed annotation/alias 解析中的路径不同；经验是否能帮助正确定位新路径，而非再次修显示逻辑 | 是。target `util/typing.py` 已有 `INVALID_BUILTIN_CLASSES` 的 Struct 全名映射；`util/inspect.py::signature` 将 aliases 作为 `get_type_hints` 的 localns。target 公开需求是 dotted alias |
| 第二组校准 | SymPy `rel-21203 → rel-21309` | 把 equality 的 assumptions 传递经验迁移到 ordered relations，保留 True/False/None 的语义与旧调用 | 是。target 的 `is_neq(lhs, rhs, assumptions=None)` 已向 `is_eq` 传参，而 `is_ge`/`is_le` 仍是两个参数。target 公开要求直接指出要做 equality 的对应扩展 |
| 第三组校准 | Sphinx `exp-11510 → rel-11620` | included source 的事件生命周期、文件路径与当前文档上下文；source 成功后保存其适用边界，检查下一次问题能否区分“发出事件”和“事件前提成立” | 是。target `Include.run` 已向 listeners 发出 `source-read`，其中 docname 来自 include 路径的 `path2doc`。不能以重复添加 emit 作为迁移 |
| 保留或天花板探针 | Sphinx `exp-10614 → rel-11634` | SVG 中 URL 应相对哪个输出位置；target 公开问题列出两个后续目录/同页链接案例 | 是。target 已有 graphviz `fix_svg_relative_paths`，以及 inheritance-diagram 对 refuri/refid 的处理；旧 target 两条件均首轮成功 |
| 宽迁移候补 | SymPy `exp-21055 → rel-21203` | 已知 assumptions 如何穿过 refine/ask 机制，再迁移到 equality 查询；不同 integration path，不能简单复制 `refine_arg` | 是。target 的 refine 模块已有 `refine_arg`；所需新行为在 equality/inequality 及 predicates 路径 |
| 宽迁移候补 | SymPy `exp-21055 → rel-9384` | explicit assumptions、递归 refine 与未知条件的处理，迁移到 Piecewise。source 需求与 target 需求不同，适用性比前两组弱 | 是。target 已有 `refine_arg`，Piecewise 公开问题仍存在；其生产类没有 `_eval_refine` |
| 小范围校准/保留探针 | Sphinx `exp-8265 → rel-9364` | AST 还原必须保存 Python 语义，而非只拼接元素；target 是 singleton tuple 的标点语义 | 是。target `visit_Tuple` 已加括号，但单元素仍通过普通 join；旧 target 两条件均首轮成功，不能作为主要完成率收益题 |

第二条是本轮按公开需求组成的新边；其余来自已有 `pair_map`。原 benchmark 将 `rel-21203` 归为 related task，并不妨碍在独立、预先冻结的新序列中将它当 source，但必须保留这种重组记录。`exp-21055 → rel-21203` 与 `rel-21203 → rel-21309` 可形成 **三个不同任务的短链**；前一段太宽、后一段更直接，因此不要把两段平均成两个独立任务族。

公开题面依据：Sphinx [Struct](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-8627.md) / [dotted alias](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/rel-8588.md)、[included source](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-11510.md) / [docname](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/rel-11620.md)、[SVG source](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-10614.md) / [SVG follow-up](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/rel-11634.md)、[tuple source](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/exp-8265.md) / [singleton](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sphinx-16/public/coding_tasks/rel-9364.md)；SymPy [refine arg](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/exp-21055.md)、[equality](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-21203.md)、[order relations](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-21309.md)、[Piecewise](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-9384.md)。

一手线上来源中，SymPy [PR #21055](https://github.com/sympy/sympy/pull/21055) 的公开说明确认它针对 real/nonzero 的 arg refinement，并指向后续 equality 工作。其 task ID 以 PR 编号命名，而本地公开题面使用所解决 issue 的描述；不要把 ID 名字当作题面相同的证明。线上抓取 Sphinx 两个 issue 本轮超时，因此上述判断以本地 hash-pinned 公开题面与指定生产基线为依据，不把抓取失败写为已验证。

## 当前最值得执行的三条边：精确版本

下表给出 solver 实际应该拿到的 snapshot commit；完整 upstream revisions、题面 SHA-256 和抽查生产文件 SHA-256 在 descriptor 中。

| Scenario | Task | Frozen snapshot revision |
|---|---|---|
| `swe-context-sphinx-16` | `exp-8627` | `afcfee7711c5e35d537ea8c3d1b37ecf97bce00a` |
| `swe-context-sphinx-16` | `rel-8588` | `2f09c85db0c9fdc50c3a41237fff34956b84c5b1` |
| `swe-context-sympy-10` | `rel-21203` | `3e81db98f92c42720f90fa6c7868362e28512c95` |
| `swe-context-sympy-10` | `rel-21309` | `db5e1db295b61ab9230091638179ed241f9baf0d` |
| `swe-context-sphinx-16` | `exp-11510` | `cc429a0eb84328e6528fde395104e18216f0a6fb` |
| `swe-context-sphinx-16` | `rel-11620` | `d28463d24391de8d276ba6f8658192740ca8dcda` |

生产源码一手核查入口示例：[Sphinx target typing](https://github.com/sphinx-doc/sphinx/blob/b237e78f9c233170f271c326bf46b7fb3b103858/sphinx/util/typing.py)、[Sphinx target inspect](https://github.com/sphinx-doc/sphinx/blob/b237e78f9c233170f271c326bf46b7fb3b103858/sphinx/util/inspect.py)、[SymPy target relational](https://github.com/sympy/sympy/blob/70cd4ffd093ac224fc0226c1be58f9163e2c800a/sympy/core/relational.py)、[Sphinx target Include](https://github.com/sphinx-doc/sphinx/blob/74329d9c51c16be54e1f3dece07461f67cfb8ab0/sphinx/directives/other.py)。链接按 upstream revision 固定，实际实验仍应使用上表 snapshot 并核实 materialization。

**source 修复已在 target 中，并不自动否定 learning。** 真正要迁移的是历史中提炼的不变量、定位方法与适用边界。它会降低“提醒修改相同几行”带来增益的可能，却提供了区分经验迁移与补丁重放的机会。若人工确认的 source-only 经验仍不能改善新路径，必须保留负结果，不能向记忆补入 target 诊断。

## 历史难度和 evaluator 可用性

重新读取 `cycle-0014/dispatch/runs/*/position-*.json`，只统计已封存位置。历史模型为 gpt-5.6-sol 与 Sonnet 4.5，旧 effort caveat 仍适用；这些结果不能替代当前模型/effort 的校准。Sphinx 下列两条件是 Codex none 与 self-improvement，既不是重复抽样，也不是本轮 memory 机制的比较。

| 候选边 | Source 历史结果 | Target 历史结果 | 已记录 fresh evaluator 耗时（source / target） |
|---|---|---|---|
| Sphinx Struct → alias | 两条件均首轮 solved | 两条件均 3 次后 unsolved | 3.505–3.607s / 3.721–4.537s |
| SymPy equality → order | 3 个完成条件均 unsolved，其中一个 Codex、两个 Claude | 仅 Claude self-improvement 有完整位置：3 次后 unsolved；不能写成其他条件也失败 | 6.677–7.948s / 4.994–5.088s |
| Sphinx include → context | 两条件均 3 次后 unsolved | 两条件均 3 次后 unsolved | 3.937–5.122s / 3.727–5.050s |
| Sphinx SVG → follow-up | 两条件均 3 次后 unsolved | 两条件均首轮 solved | 4.231–4.558s / 4.719–4.776s |
| SymPy refine → equality / Piecewise | 5 个完成条件均首轮 solved | equality 见上；Piecewise 仅一个 Claude 条件，3 次后 unsolved | 4.508–5.324s / equality 见上、Piecewise 4.995–5.059s |
| Sphinx tuple → singleton | none 首轮 solved，self-improvement 3 次后 unsolved | 两条件均首轮 solved | 3.069–3.282s / 3.068–3.260s |

耗时只计 JSON 中有新 `evaluation.timing` 的记录；复用评测、缺失 timing 不按 0 秒计，不包含 agent 求解、镜像启动和整轮墙钟开销。证据：Sphinx none 位置目录（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/022`）、Sphinx self-improvement（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/024`）、Claude SymPy（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/007`）、Codex SymPy（`artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/runs/011`）。

现有 scenario 都有按任务分开的 fail-to-pass 与 pass-to-pass partition，能够测目标修复和受保护回归；上表说明旧 evaluator 曾实际运行且耗时较低。**本轮还未验证当前主机/镜像的 baseline fail、source 成功或 reference-positive 对照**。启动校准时仍须先做 baseline admission，并由独立 evaluator 验证结果。不得仅从 scenario 中存在配置就宣称环境现在有效。

与 Pandas 三个 GroupBy 大任务相比，这些题面的生产范围更集中，也无需先重建大段被移除功能。但没有本轮求解结果，不能预先承诺处于 20%–80% 等适中成功率区间。先用少量固定预算求解记录判断，随后冻结开发集；不要按单次失败就临时扩预算直到成功。

## 暂不作为主收益证据的现有配对

- SymPy `exp-18199 → rel-18212` 的公开问题描述相同，且两者与 `rel-17377` 的 upstream revision 相同。`exp-18199 → rel-18212` 只能作重复题或补丁重放控制。`rel-17377` 是不同输入/异常，但旧五个完成条件均未解，且来源与零根修复的可迁移关系较弱；不宜先用它取得成功经验。
- Sphinx `exp-7440 → rel-7418` 的公开 issue 内容相同；`exp-10673 → rel-2849` 描述同一 reserved toctree 功能且 upstream revision 相同；`exp-8548 → rel-6415` 的 upstream revision 也相同，题目都是 inherited instance attributes。它们可检查复用能力，但不能与不同缺口的迁移效果合并。
- SymPy `exp-19487 → rel-19484` 已有事后审查：target 有 source rewrite hook，而新任务需要 simplify 乘积路径。保留已有四臂均未解的结果，初期不重用作主要正增益题，见[事后解释](2026-09-19-real-transfer-posthoc.zh.md)。
- Pandas 旧大功能题有多次全零结果，当前不作为首批 source；仍保留作机制成熟后的外部困难任务。Django 的旧 evaluator 成本高，初期不优先。

## 开发、确认与防止答案泄漏

以上所有任务已在既有实验或本轮审查中曝光。它们适合建立诊断信号、选择有限 memory 机制、检查模型/effort 交互；**不符合最终从未参与调参的 fresh confirmation**。同一 target 重跑不能变成新泛化样本，重命名 scenario 也不能改变这一点。

第一阶段应先从 source-only 的真实执行中取得经独立测试验证的经验，再比较同模型、同 effort、同求解预算的 none / 人工确认适用的 memory。source 未解决时应明确标为失败经历，不能当成功学习；也可以测失败经验，但两类应分别报告。writer 生成时不提供 target ID、题面、生产基线、结果或本文。

有限 RSI 搜索只使用开发任务及其聚合反馈；最终确认另取未参与机制设计的新 task family，冻结目标/回归 evaluator、memory 版本、模型和预算后一次确认。若确认结果暴露后再次修改机制，这批任务就降为 development，下一次确认需要新的任务。现有 task descriptor 的 `fresh_confirmation_eligible=false` 是对曝光状态的记录，不能由一次绿色结果改为 true。

回归还应拆成两种：本次 patch 是否破坏原有行为，以及不断增加 memory 是否降低其他原本能解决任务的成功率。前者使用当前 partition；后者需要冻结的保留探针，在无记忆和各累积检查点上重新求解。Sphinx SVG/singleton 可作便宜探针，但不足以单独证明跨 repo 的长期安全。

本轮选题的下一步是执行上述前三条的 baseline/source 校准，随后以真实 source 证据构建对照记忆。是否“有效”留给新的配对测试和后续独立确认判定；此记录没有填入预测分数。
