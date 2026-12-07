# Pandas：累积记忆的 Claude Code 复现（Sonnet 5，effort max）

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

## 为什么另起一轮

[Codex 序列（v3–v5）](2026-09-20-pandas-accumulation-results.zh.md) 的六格对照只完成了四格：无记忆 0/2、固定记忆 0/2 完成目标，五组回归全部通过。两格累积记忆在 2026-09-20 被 Codex 用量上限打断（一次 757 秒、31 次请求后中断，一次只发出 1 次请求），没有得到任何有效的累积记忆执行。到 2026-09-28 仍只有 Claude Code 的额度可用，用户要求先用 Claude Code、模型 sonnet、effort max 跑完。

本轮（v6）只换求解器，其余全部沿用 v5 的封存输入：目标 `large-test-describe` 及其初始基线、五组原本通过的回归检查、三种记忆输入正文（逐字节相同：无记忆；固定记忆 690 token；累积记忆 671 token，含来自 info 的一张新卡）、提示词与 1315 秒求解截止文本、1800 秒总预算、以及"未提交则冻结代码离线评测"的计分规则。整理组与追加组正文相同，合并为累积记忆。

## 校准：Sonnet 5 与 effort max 如何进入受控网关

实验框架里 Claude 的锁定配置是 `claude-sonnet-4-5` 加固定思考预算 31999，网关逐请求校验 `thinking.type === 'enabled'`。Claude Code 2.1.185（求解镜像内的版本）对 `--model claude-sonnet-5 --effort max` 发出的是 `thinking: {type: 'adaptive'}` 加 `output_config: {effort: 'max'}`，会被冻结网关拒绝。离线抓包（本地假端点，不发真实请求）确认了这一点；同一 CLI 对 Sonnet 4.5 无论是否传 `--effort` 都只发固定预算，effort 对旧模型没有作用。

因此按 Codex 的 Astra 覆盖同样的方式，增加一个显式、哈希绑定的 Claude 校准（`claude_explicit_effort_runtime_profile`）：
- 网关声明的模型改为 `claude-sonnet-5`（请求与响应的 `model` 都是这个 id），声明参数为 `effort=max`、`max_tokens=32000`、`thinking_type=adaptive`，每一次请求都逐条比对，不符即拒绝并不计入预算。
- 进程策略只改写两个已经通过原有校验的 argv 槽位：`--model claude-sonnet-4-5 → claude-sonnet-5`，`--effort high → max`。计划字段里的 effort 仍是 `high`，因为框架的中立等级没有 max；真实的 effort 由网关观测记录。
- 不再注入 `MAX_THINKING_TOKENS`；离线网络策略、300 次位置预算、资源策略照旧。旧的固定预算路径不变，单元测试 760 项通过，其中包含在真实 Node 中对补丁后校验函数的正反例测试。
- 每次尝试的请求控制沿用锁定策略：100 次、每分钟 20 次。Codex 的四格也在同一策略下运行，只是没有触顶。

六格顺序改为交错：`none, fixed, append` 再 `append, fixed, none`。所有输入正文的 sha256 与 v5 的封存值核对一致后才冻结计划（plan.json（`artifacts/pandas-accumulation-v6/plan.json`），seal.json（`artifacts/pandas-accumulation-v6/seal.json`））。六格分两个账号用量窗口顺序执行，中间没有改动任何封存文件。

## 结果

| 单元 | 结束方式 | 总秒数 | 放行请求 | 第 100 次请求时刻 | 输出 token | 目标 | 五组回归 | 记忆送达 |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| r1-none | 1314 秒截止，冻结代码离线评测 | 1330.9 | 100 | 1312 秒 | 未记录 | 未通过 | 通过 | 不适用 |
| r1-fixed | 正式提交（CLI 在请求上限后退出） | 833.8 | 100 | 812 秒 | 81,792 | 未通过 | 通过 | 已确认 |
| r1-append | 正式提交（同上） | 950.2 | 100 | 931 秒 | 99,233 | 未通过 | 通过 | 已确认 |
| r2-append | 正式提交（同上） | 1225.8 | 100 | 1195 秒 | 115,410 | 未通过 | 通过 | 已确认 |
| r2-fixed | 正式提交（同上） | 616.6 | 100 | 596 秒 | 47,067 | 未通过 | **未通过** | 已确认 |
| r2-none | 正式提交（同上） | 944.7 | 100 | 921 秒 | 96,352 | 未通过 | 通过 | 不适用 |

| 条件 | 执行 | 目标完成 | 回归失败 | 平均总秒数 | 记忆送达确认 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 无记忆 | 2 | 0 | 0 | 1138 | 不适用 |
| 固定记忆 | 2 | 0 | 1 | 725 | 2 |
| 累积记忆 | 2 | 0 | 0 | 1088 | 2 |

五格正式提交的网关关闭证据都记录了 `resolved_model_id = claude-sonnet-5`、`effort = max`、`thinking_type = adaptive`；r1-none 因截止未生成关闭证据，但它的 100 次请求全部经过同一逐请求校验才被放行。网络策略六格均为 100 次检查、0 次拒绝。机器可读汇总见 analysis-summary.json（`artifacts/pandas-accumulation-v6/analysis-summary.json`）。

### r2-fixed 的回归失败是什么

离线复验（regression-diagnosis.json（`artifacts/pandas-accumulation-v6/regression-diagnosis.json`））显示五组回归全部在约 3 秒内失败，原因是整个 pandas 包无法导入：该格把 `pandas/core/internals/__init__.py` 改成从 `internals/concat.py` 导入 `concatenate_managers`，但停止时还没有在 `concat.py` 里写出这个函数。这是在第 596 秒用完 100 次请求时留下的半成品，与记忆卡内容（groupby 的 `_get_splitter`、`_is_indexed_like`，以及 `is_nested_list_like`）无关；r1-fixed 与 r2-append 做了同样的导入改动，但完成了函数定义。按预先定义的指标它仍计为一次代码回归。

## 观察

1. **十次执行（Codex 4 次、Claude Code 6 次）没有一次完成目标。** 有无记忆都一样；无记忆基线 0/4，因此本设计无法估计记忆的收益，也不能把干扰率报告为 0%。
2. **每次尝试 100 次请求的上限在 Claude Code 上成为所有六格的实际约束。** 用完 100 次的时刻从 596 秒到 1312 秒不等，只有 r1-none 与时间截止重合。也就是说 Claude 组的有效预算是"100 次请求"，而不是文档里写的 300 次或 1315 秒；六格规则相同，但记忆组用请求更快，拿到的求解时间更短（固定记忆平均 725 秒，无记忆 1138 秒）。这一点在解释任何时间差异时必须并列写出。
3. **记忆送达不等于被采用。** 固定记忆两格的最终代码里都没有 `_get_splitter` 和 `_is_indexed_like`；`is_nested_list_like` 与 `consensus_name_attr` 在所有 r2 格（包括无记忆）里都出现了。六格改动的文件高度重叠（dtypes/concat、reshape/concat、internals/concat、io/formats），说明求解器按自己对任务说明的理解排序，没有被三张函数卡改变工作重点。
4. **唯一的回归来自停止时的未完成编辑，不来自记忆内容。** 但它提示：请求上限截断比时间截止更容易把半成品当作正式候选，因为 CLI 是被网关拒绝后退出的，而不是自己选择停下。

## 解释边界

- 一个目标任务，每种输入两次执行；别名不是独立观测。记忆是相关任务的具体实现片段，不是抽象经验。
- 不同求解器、不同的有效请求模式，本轮不能与 Codex 的完成率作模型对比，只能作为同一记忆输入在另一求解器上的参照。
- 五组回归只覆盖 describe 初始通过的文件组，不是完整 Pandas 测试集。
- Claude Code 不产生 Codex 的 item 事件，公开工具轨迹为空；命令级证据只来自冻结代码与网关计数。
- 目标任务的公开说明覆盖 11 个文件的接口实现，而每次只读三张 250 token 的卡；整项 feature 通过与否这个粗指标可能掩盖局部帮助，但本轮的代码检查也没有观察到局部采用。

## 结论与下一步

在现有证据下，累积记忆对完成这个新 feature 没有可测量的帮助：两个求解器、三种记忆输入、十次执行全部失败；记忆已确认送达但基本没有被采用；一次回归与记忆内容无关。这个结论受设计限制：基线从未成功，说明目标与预算的组合对两种求解器都过大，实验因此没有检出能力。要得到有信息量的答案，需要改三件事中的至少一件：换一个无记忆条件能偶尔完成的目标（或放宽预算），把 Claude Code 的每次尝试请求上限提到与位置预算一致的 300 次，以及让记忆卡覆盖任务真正的瓶颈（例如实现顺序与文件映射）而不是与求解器自己也会写出的函数体。
