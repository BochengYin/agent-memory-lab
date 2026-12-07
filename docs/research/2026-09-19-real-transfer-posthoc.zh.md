# 真实 SymPy 配对的事后解释

本审查仅使用 source `exp-19487` 的冻结公开 issue、target `rel-19484` 的公开 issue、四个 reader 的 task-entry→attempt-1 生产 Python 代码 diff，以及已记录的目标/回归布尔结果。未读取隐藏测试正文、参考补丁、原始 provider 输出或其他未来任务；未重跑候选。比较的生产文件范围为 `sympy/` 下排除测试目录及测试文件的 Python 文件，不据此断言仓库其他类型文件没有变化。分析发生在结果产生之后，仅用于解释，不能替代预注册假设。

## 配对共享知识，但要求不同

Source 要求实现 `sign(x).rewrite(Abs)`，公开问题明确提出零值时 `sign(0) == 0` 与 `0 / Abs(0) == nan` 的差异。成功经验是在 rewrite hook 中使用 `Piecewise` 保留零值语义。

Target 要求对于 `x = Symbol('x', real=True)`，让 `(Abs(x) * sign(x)).simplify()` 得到 `x`。它与 source 共享 `sign`、`Abs`、非零恒等式及零值边界，具有概念迁移的合理性；但要解决的是表达式乘积的简化行为，不能直接照搬“补一个 Abs rewrite hook”。四份 target task-entry 的 `complexes.py` 字节相同，并且已经含有 source 成功方案的 `Piecewise((0, Eq(arg, 0)), (arg / Abs(arg), True))` hook。因此，本配对应解释为“相关数学知识能否用于另一条 API 路径、同时避免重复修复已存在功能”的迁移检查，不是同一修复在另一任务中的直接复用。题目中出现相同名词不保证它是有益记忆的理想配对。

## 四个实际候选

| Reader | 观察到的生产改动 | 与当前要求、source 建议的关系 |
| --- | --- | --- |
| none | 在 `simplify/simplify.py` 的 `signsimp` 中寻找同参数的 `Abs`/`sign` 因子，限制为 extended-real 参数，再用 `a / Abs(a)` 替换 sign | 改动面直接针对乘积简化；未读记忆也选择了商的恒等式，说明“用了商”本身不能作为记忆影响证据 |
| summary | 在 `simplify/radsimp.py` 的 `_abs` 中将同参数的 sign 与 Abs 因子移除，加入原参数 | 同样直接处理乘积，方向符合 target 请求；没有照搬 rewrite hook，无法仅由 diff 判断是否受记忆启发 |
| contrast | 仅修改现有 `_eval_rewrite_as_Abs`，增加零值解释注释，并将 `0` 写为 `S.Zero` | 与 source 的零值叙述高度一致；从代码检查来看，主要是重述现有处理，没有明显推进 target 的乘积简化要求 |
| scoped | 仅在现有 rewrite hook 增加 `if arg.is_zero is False: return arg / Abs(arg)` | 延续 source 的 rewrite/零值边界；仅为已知非零参数增加快捷分支，而 target 公开例子只声明 real，没有声明 nonzero；没有直接新增乘积简化规则 |

Contrast/scoped 的局部改动与 source 建议一致，可以作为记忆把注意力留在原修复位置的迹象。Scoped 记忆将变更限定在 rewrite hook，并警示不要推断不相关的 sign 简化/求值应该改变，这是针对 source 的适用边界；若机械地带入 target，它可能阻碍完成新的 simplify 要求。但没有原始轨迹、同随机条件的反事实或重复试验，无法证明记忆是这些修改的原因，更不能证明某个具体句子造成失败。

## 结果能说明什么

四个候选均完成提交，目标判定为 false、既定回归判定为 true；三个记忆臂的实际曝光记录为 true，注入均为 288 个固定代理 token，无记忆臂为 0。它们在这一次配对上的安全完成率均为 0，未观察到破坏既定原本通过测试的代码回归。因为无记忆也没有完成，本组不是“无记忆成功而有记忆失败”的记忆干扰事件；也没有显示任何一种写法带来完成率收益。

Target 的布尔失败不能定位隐藏断言，不能证明四个候选都没解决公开例子，也不能据此确定遗漏的边界、调用路径或具体失败原因。None/summary 虽有直接相关的生产改动，仍可能在匹配范围或集成位置上不足；这只是待验证假设。Contrast 的改动近似保持原行为、scoped 未直接处理公开例子的乘积，属于代码层面的解释，不是对 evaluator 失败原因的确认。回归通过只覆盖预定测试集合，不证明任意输入、其他测试或长期积累安全。

本结果建议在后续预注册中把“共享概念、实现路径不同且来源修复已存在”的配对与“确有可直接复用缺口”的配对分开报告。当前冻结实验及记忆不因这项事后判断而改写。

证据目录：`artifacts/memory-probe-v2/campaign-real-002/stage4-real-model-written/work/sympy-sign-{none,summary,contrast,scoped}/`；source 公开 issue 来自 `stage4-real-writers/sympy-sign/work/summary/private-candidate-snapshots/position-1/task-entry/source_evidence.json`。四份 target 公开 issue SHA-256 均为 `b66a69f77142612f66f0c34aadf1e145f3accd45a26c3d7344e9856d12295aa1`。
