# SymPy equality → order：双失败后的独立公开审查

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-10-27。审查对象是 `target-sympy-order-low-001` 已完成的 none/matched 配对。本记录属于 **target-aware 的事后诊断**；不得进入 source writer、经验卡或最终未见确认集。没有读取隐藏测试实现、reference solution 或原始 provider trace，没有修改封存实验或 helper，没有启动 provider。

**这次没有完成率收益，也没有观察到记忆干扰；两臂实际上生成了相同的核心实现，并都完成了题面示例。** 正式 evaluator 仍判 target FAIL / regression PASS。公开示例成功不替代正式通过，也不足以证明 evaluator 有问题。

## 当前结果与可比较范围

Reader 两臂均实际请求 `gpt-5.6-sol` / low，单次提交，上限 450 秒。matched 读取 Astra medium 成功 source `rel-21203` 的原始 capture，memory 曝光记录为 true、648 个固定代理 token。该 source 的两次记录是 target FAIL / regression PASS，随后 target PASS / regression PASS；这是一次真实的失败后成功 source 历史，不意味着卡中描述的每个内部微小试验都已由外部快照独立证实。

| Reader arm | 正式 target / regression | 诊断阶段 | 请求数 | 整个 cell |
|---|---|---:|---:|---:|
| none | FAIL / PASS | 74.83 秒 | 15 | 87.83 秒 |
| matched | FAIL / PASS | 91.05 秒 | 15 | 103.16 秒 |

两臂均正常 completed、cleanup_proven=true、没有 infrastructure_failure。它们远未耗尽 450 秒或 100 次请求上限，因此本次失败不能归因于超时或明确预算触顶。matched 的时间更长、记录输入 token 更少，但单个配对不支持稳定的速度/成本结论。封存 cells（`artifacts/rsi-memory-v1/calibration/target-sympy-order-low-001/cells.json`）、请求（`artifacts/rsi-memory-v1/calibration/target-sympy-order-low-001/request.json`）、source 结果（`artifacts/rsi-memory-v1/calibration/source-sympy-equality-astra-medium-001/cells.json`）。

## 最终改动是否针对公开要求

Target 的公开要求是让 `is_ge`、`is_le`、`is_gt`、`is_lt` 及相应 predicates 接收 assumptions，并给出 `is_ge(x, S(0), Q.positive(x)) == True`，还直接要求参照 #21203 的 equality 实现。[原始公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-21309.md)

两臂都只修改了下面两个生产 Python 文件：

- `sympy/core/relational.py`：四个函数新增 `assumptions=None`，相互调用时传递 assumptions；`is_ge` 中以 `AssumptionsWrapper` 获取操作数的 extended-real/infinity 属性及差的 nonnegative 属性。
- `sympy/assumptions/relation/equality.py`：四个 order predicate 的 `eval` 将 assumptions 转发给对应函数，并沿用 equality predicate 对默认 True 转 None 的现有模式。

两份代码在去除 docstrings 后的 AST **完全一致**；注释和字符串文档的差别不影响该比较。这个判断仅覆盖上述实际改动的两个 Python 文件，没有把整个仓库任意类型文件的语义等价当作已证明事实。matched 没有只重修 source 的 equality API，也没有因卡的适用范围而放弃新 order API。

## 公开例子的独立复核

使用本机 Python 3.11.9、mpmath 1.3.0，`-B` 禁止写 pycache，分别从封存 task-entry、none/attempt-1 和 matched/attempt-1 导入 SymPy。确认导入位置和全部快照 hash；没有加载 authoritative 测试。完整命令与结果冻结在 public-probes-001.json（`artifacts/rsi-memory-v1/diagnostics/sympy-order-public-probes-001.json`），SHA-256 `34b2a2400867d8be242ed0e706ac7190dbe5b6fa7026890a41057f9bafa17b77`。

| 公开诊断 | task-entry | none 与 matched |
|---|---|---|
| 题面 `is_ge(x, 0, Q.positive(x))` | TypeError | True |
| 其余三个函数的正/负对称案例 | TypeError | True |
| 四个 `ask(Q.ge/le/gt/lt(...), sign-assumption)` 案例 | None | True |
| 无额外 assumptions 的未知 `is_ge(x, 0)` | None | None |
| 两个已确定数值比较 | 原结果 | 保留原结果 |

这些 11 个案例只是事后公开诊断，**不是额外 11 个独立 benchmark 成功，也不是新的正式目标分数**。本机依赖与正式容器可能不同；这里只证明候选具备明确的公开功能进展。两份正式 FAIL 说明预定目标集合仍有未满足条件，当前证据不能定位缺失断言或推断准确修复。

## Source memory 是否适用

适用部分有三个：把 assumptions 穿过函数和 predicate 转发；在局部 assumptions 生效处使用 wrapper 而非裸表达式属性；保留 True/False/None、旧调用及 infinity 的语义。source 的成功前后快照也确实涉及 forwarding、`is_neq` 的参数和 infinity sign wrapper，因此不是只靠相同术语凑出的配对。

但此配对的**信息增量有限**：target 公开题面已经明确指向 #21203；target 基线已有完整的 `is_eq/is_neq` wrapper/forwarding 实例，以及 wrapper 模块自己的公开使用文档。卡中关于 `Q.extended_real` fallback、finite/non-real/Pow 的细节则属于 source 的其他路径，不能自动当作 ordered comparisons 的缺失规则。

这能解释为何 no-memory 也找到同样的实现方向。当前观察不能证明 matched 按卡行动；exposed 只证明读到了，`memory_applied` 仍应保留 unobserved。也不能由双失败推出 memory 对该仓库无效。它说明 **当前 reader/config × 当前原始 capture × 这一次 task 的配对没有测出收益**，并且 source-card 的内容可能与 target 里已可检索到的信息重叠。

## 选题判断与下一条边

这条边可继续作为“已有实现范式能否迁移到另一 API”的开发题，但不宜再称为理想的“历史经历补上当前仓库缺失信息”样本。两臂做到公开核心要求后停下，正式目标仍未通过，接下来优先核查正式任务契约与可观察反馈的粒度；不要仅提高时间上限，也不要从隐藏失败反推内容补进 source 卡。

**下一条既有边建议先校准 `swe-context-sympy-10 / exp-21055 → rel-9384`。** 选择理由是：source 在旧五个已完成 agent×method 条件中均首轮成功，成功经历形成成本较可控；target 的公开 Piecewise 例子和预期 0 很明确；旧 target 仅一个 Claude 条件有完成记录且三次后失败，尚不存在“当前 reader 必过”的证据。source 到 target 共同使用 refine/assumptions，而需要处理不同表达式路径。它是否仍过于简单应由新的 none 校准决定；如果 none 首轮成功，就归为天花板/效率或保留探针，不因容易变绿而称 memory 有效。[source 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/exp-21055.md)、[target 公开题面](../../benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10/public/coding_tasks/rel-9384.md)、[逐任务历史](2026-09-19-hard-repository-local-history.zh.md)。

`Sphinx exp-11510 → rel-11620` 的事件上下文关系更直接，是下一候补；但 source 在旧两条件均失败，target 公开描述又较稀疏，没有明确列出所有应保留的 include/event 契约，因此不能只凭“看起来中等”就展开矩阵。SVG/singleton target 的旧两条件均首轮成功，优先用于保留/天花板探针。Requests/xarray/Pylint 的新任务族继续预留独立确认，不因当前两个开发族失败就提前用于调参。

上述选题建议和公开探针都已经接触 target；后续 writer 仍只使用各自 source 的真实历史，不使用本记录。
