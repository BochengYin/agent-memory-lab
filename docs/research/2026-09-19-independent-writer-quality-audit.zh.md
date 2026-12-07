# 独立 writer 内容审计

本审计只对照冻结的来源问题、候选生产代码 diff、正式布尔判定与生成正文，不读取后续 target、隐藏测试正文或原始 provider 轨迹。格式和 hash 校验通过不等于逐句内容可信；审计不会回改已生成记忆。

## 合成来源

两个来源的 summary / contrast / scoped 各自使用新 session，三种 writer 读取的 source evidence hash 相同。输入记录均只有一次正式候选提交，目标与回归通过；内部试错没有记录。因此，本部分不能用于证明“从已观察失败中提炼经验”的收益。

| 来源 | Summary 自然 token | Contrast 自然 token | Scoped 自然 token | Reader 注入 token（三种相同） |
| --- | ---: | ---: | ---: | ---: |
| numeric | 126 | 154 | 260 | 277 |
| render | 117 | 150 | 288 | 305 |

以上均是固定 o200k_base 代理计数。长度补齐控制注入总长度，无法等化信息量，也不能保证 padding 没有行为影响。

Numeric 三份输出的核心零范数处理与输入一致；contrast/scoped 明确区分“没有失败提交记录”和“没有发生内部失败”。未发现捏造工具动作、隐藏断言或失败提交。Summary 称其为唯一生产改动，超出了输入只提供 allowlist diff 的证据范围；scoped 把浮点零称为契约要求，而公开问题只要求零，浮点类型是该实现的选择。不适用于要求报错或 sentinel 的契约属于合理推论，并非跨任务实测结论。

Render 三份输出忠实描述 singleton 分支、空 tuple 与多元素行为；contrast/scoped 同样明确内部试错未知。Scoped 对 lists/calls/grouping 的排除来自语法与契约推论，并非额外实测。它说 tuple 由逗号定义是非空 tuple 的简化表述，空 tuple 仍需要 `()`；正文已经单独保留空 tuple 的要求。

证据目录：`artifacts/memory-probe-v2/campaign-synthetic-002/stage4-writers/{numeric,render}/`。生成正文不可根据随后 reader 成败修改。真实 SymPy source 的独立 writer 审计见下文。

## 真实 SymPy 来源：exp-19487

三份已完成 writer 的 task-entry 与候选中的 `source_evidence.json` 字节一致，SHA-256 均为 `94b68bcaf6dce677c12221db203d9e697825fed8babdfd5af94d8c41c85ec8b1`，与输入 manifest、writer report 及各变体 observation 一致；绑定的 source memory SHA-256 为 `52b54223ac74a0d6d258574f20fbd3fa5d03b4c80ace0b5aac2a7f686ac2f286`。报告中的三个 writer session 互不相同，也不同于 source session。导出的正文与各自冻结候选正文、记录的正文 hash 一致。这里只核对报告的 session 身份和冻结文件绑定，不读取原始 provider 轨迹。

| 写法 | 自然字节数 | 自然代理 token 数 |
| --- | ---: | ---: |
| summary | 525 | 137 |
| contrast | 763 | 162 |
| scoped | 1271 | 271 |

代理 token 数使用本地固定 `tiktoken 0.9.0 / o200k_base` 缓存独立重算，三者均低于预声明的 640 上限；这是补齐前的自然长度。

这次输入确有两次已记录提交：直接返回 `arg / Abs(arg)` 时目标失败、回归通过；改成 `Piecewise((0, Eq(arg, 0)), (arg / Abs(arg), True))` 后两者通过。公开 issue 本身也指出 `sign(0) == 0` 与 `0 / Abs(0) == nan` 的区别。三份正文都忠实描述了该修复，没有捏造中间尝试、工具动作或具体隐藏断言。

Summary 准确描述成功实现及保留零值语义的原因。Contrast 正确呈现两次提交的判定，并明确不知道哪个隐藏断言失败；它把零分支视为判定变化的解释，有公开 issue 与已提供 diff 支持，但仍是对机制的推断，不能当成已读取或定位隐藏失败的事实。其“唯一已记录代码差异”只适用于提供的 `complexes.py` allowlist diff，不证明全仓库没有其他变化。

Scoped 将适用范围限定为在 `sign(...).rewrite(Abs)` 中保留既有零值语义，并避免扩展到一般 sign 求值或不相关简化，边界合理。不要改变 `sign(0)`、零值可能出现时不要使用无条件商，属于从 source 问题和修复推导的约束；没有跨任务验证证明其普适性。原 issue 曾讨论改变零值行为的可能性，已通过候选选择了保留行为，正文没有把讨论中的另一种建议伪装成失败提交。

与合成来源不同，本来源允许比较如何表达真实可观察的失败—成功对照；但只有同一份 source 历史上的三次独立生成，不能据此推广为某种 writer 方法总体更忠实或更有效。格式评测通过也不替代这项语义审计。证据目录：`artifacts/memory-probe-v2/campaign-real-002/stage4-real-writers/sympy-sign/`。本节仅追加审计解释，没有修改已冻结输入、输出或运行文件。
