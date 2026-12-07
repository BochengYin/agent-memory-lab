# Pandas 三题的公开任务关系审计

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-09-19。结论：三题可组成一次有限的相关任务复用诊断，但不能直接当作已经验证的、彼此独立的长期迁移链。`all-methods → describe` 有共同缺失函数；`all-methods → info` 的公开目标函数则已经全部存在于 info 的初始代码。两种情况需要分别解释。

本审计只读取三份公开任务描述，以及 scenario 明确给 solver 的三个初始 revision。没有读取 hidden assertions、reference solution 或任何正式目标结果。公开接口用 Python AST 提取；初始树只检查这些公开接口并集里的定义是否存在。定义存在不证明行为正确，定义缺失也不直接证明它属于最终 evaluator 的必需覆盖。

可复核元数据：public-task-pair-audit.json（`artifacts/pandas-memory-v1/preflight/public-task-pair-audit.json`）。其中保存公开描述 hash、bundle hash、初始 revision、接口集合与交集；没有保存其他任务的实现正文作为记忆输入。

## 三题分别在做什么

三题共享 upstream `82fa27153e5b646ecdb78cfc6ecf3e1750443892`，但 solver 初始 revision 不同，代码缺口也不同。

| 任务 | 公开接口规模 | 公开描述与接口的主要关系 | 初始 revision |
|---|---:|---|---|
| all-methods | 2 个路径、29 个去重函数接口 | GroupBy 聚合、统计、累计、填充与 shift；关注 NA、dtype、索引对齐及 Series/DataFrame 行为 | `d4b6dbfb135a2405e5989d844a635c2d77c54b89` |
| info | 22 个路径、42 个去重函数接口 | GroupBy 初始化、grouper、splitter，外加 concat、数据构造、dtype 与扩展数组基础设施；关注 dropna、observed、sort、分组键及索引关系 | `fc4b4437055651a7147103f9df5048b75f77a3c9` |
| describe | 11 个路径、25 个去重函数接口 | 接口实际包含 GroupBy.describe / std、apply / 输出包装与 concat；开头泛述还提到类型转换和验证，不能仅依标题推断实际代码缺口 | `1cff5efc49266c5e1668c4aa406db77ea94f0f43` |

这些计数是公开接口清单，不是已证明必须修改的文件数或真实实现工作量。

## 重叠不是只有“同一个 repo”

| 任务对 | 公开接口路径交集 | 同名公开接口交集 | 两个初始树都缺失的定义（限三题公开接口并集） |
|---|---|---|---|
| all-methods / info | `pandas/core/groupby/groupby.py` | 无 | `pandas/core/reshape/concat.py::_get_concat_axis_series` |
| all-methods / describe | `groupby/groupby.py`、`groupby/generic.py` | `GroupBy.std` | 7 个，见下文 |
| info / describe | 8 个路径，涉及 groupby、reshape、dtypes 和 common | `consensus_name_attr`、`concat_compat` | 同左两个函数 |

all-methods 与 describe 同时缺失的 7 个定义是：

- `pandas/core/groupby/groupby.py::GroupBy.std`
- `pandas/core/groupby/groupby.py::GroupBy._python_apply_general`
- `pandas/core/groupby/generic.py::DataFrameGroupBy._wrap_applied_output`
- `pandas/core/groupby/ops.py::BaseGrouper._get_splitter`
- `pandas/core/groupby/ops.py::BaseGrouper.apply_groupwise`
- `pandas/core/groupby/ops.py::_is_indexed_like`
- `pandas/core/dtypes/inference.py::is_nested_list_like`

后六个不都在 all-methods 自己的公开接口清单里；不能据此要求 source solver 实现未来任务。它们只是初始树层面可观测的重叠风险。如果 source 的实际成功 patch 修到这些位置，相关经验可能包含 describe 的部分直接答案。

反过来，info 的初始树已包含 all-methods 公开要求的全部 29 个定义；describe 已包含其中 28 个，缺少的是 `GroupBy.std`。因此，“让 agent 重新实现 source 中那个方法”的经验对 info 未必有帮助，甚至可能诱发重复修改。方法层面的 NA、dtype、索引、分组顺序经验仍有可能迁移，但必须核对当前缺口和适用条件，不能把它当成已知有效的 oracle memory。

## 前提需要写得比 GroupBy 更具体

以下只列公开任务支持的候选前提，不是已经从成功经历学到的结论：

- `dropna` 与 `observed` 控制分组成员和 categorical 组是否出现，不能与某个聚合方法自己的 `skipna` 规则混为一谈。
- 聚合结果的 group index、transform 的原输入索引、apply/describe 的多层输出索引，不是同一个对齐条件。
- Series 与 DataFrame、单列与多列，以及 numeric / extension dtype 可能走不同路径；一次成功的 dtype 处理不能无条件推广。
- `as_index`、`sort`、`group_keys` 与空输入条件可能改变结果结构；源任务未观察到的条件只能标未知。

经验卡需要指出实际遇到的条件和证据。仅共享 `groupby.py` 或关键词 `missing` 不能证明适用。

## 首轮可以运行的有界安排

如果当前 all-methods 安全成功，可以先执行以下单 provider 诊断；所有角色保持最低 effort、禁止联网。

1. **共同 seed：**all-methods 的成功经历只提炼一次，固定证据、来源忠实度审计与候选卡。四组使用相同初始来源；none 不注入。
2. **C0：**将 info 作为训练之外的固定 probe，各运行一次 none 和 fixed。此时 append、maintained 与 fixed 的初始 bank 相同，不额外复制三个等价条件。
3. **一次共同 update：**describe 作为训练任务，在独立 session 和自己的初始树上执行。为使共同经历来源清楚，使用预先声明的无记忆条件生成这次更新经历；最多 2 个候选、每个 600 秒。成功后只提炼一次，把同一批新卡提供给 append 与 maintained。fixed 保持原 seed；curator 不接触 info 的结果。
4. **C1：**info 的原始基线、公开 query 和正式 guards 保持不变，none / fixed / append / maintained 各运行一个全新 session、一个正式候选。重新运行 none 和 fixed，不能把 C0 的随机结果当作 C1 的确定基线。

总计最多 4 次 source 候选提交、6 个 probe 候选提交；按每次求解最多 600 秒，求解时间上限约 100 分钟。两次 capture 加最多三次 curator，分别限 180 秒，另加最多 15 分钟。正式评测、清理与基础设施启动单独计时；这些是预算，不是完工保证。

必须保留的停止条件：

- all-methods 未形成安全成功来源：不启动空库四组比较。
- writer 未产生合格卡：记录“没有获得可用 seed”，不把后续等价组当作方法无效。
- describe 未成功或没有合格新增卡：append 没有真实新学习材料；不要声称完成了 accumulation 效果比较。保留失败与成本，可结束这一轮或只做预先声明的诊断。
- C0 / C1 probe 完全禁止写入；probe 的成功、失败、patch 和反馈不得进入 writer/curator。研究者可查看，但不能据结果调整卡片、query 或检索参数后沿用原计分。

这是同一 info 实例在两个 checkpoint 的重复探针，不是两道独立目标，也不是长期积累。

## 这轮能解释什么

它可以检查：复杂 source 能否成功、真实经验是否被提炼、固定经验是否影响另一个复杂任务、增加一次共同经历后是否改变同一 probe 的行为，以及整理是否改变曝光/弃权/成本。

它不能单独证明纯粹的跨问题泛化。describe 和 info 同时缺少 `consensus_name_attr`、`concat_compat`，所以 C1 的提升也可能含相同依赖函数的修复复用。应在看正式结果前冻结任务对的重叠标记；再按实际卡片及 patch 证据，区分直接实现复用、已有实现上的重复修改、适用条件/调试原则迁移。不能仅因为 session 和 task ID 不同，就把完整旧 patch 或同一缺失函数的修复称为抽象 learning transfer。

不要把其他任务 baseline 中已存在的实现正文交给 source solver、writer 或 curator。主试验也不注入完整 source patch。即便只用文字卡，详细到足以重建同一缺失函数的步骤仍可能是部分答案复用，不能依靠“不是代码”这个形式排除。

若要把纯迁移作为主要结论，仍需新增独立确认任务：预先检查不存在共同缺失实现，同时让某条真实 source 原则在新代码缺口上确有适用空间。还需要真正无关任务和前提相反任务。现有三题不能覆盖这些类别，更不能支持长期 regression risk 的结论。
