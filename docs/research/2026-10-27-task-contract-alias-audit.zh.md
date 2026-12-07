# SymPy / Sphinx：公开任务与评测契约的别名审计

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-10-27。**已确认评测别名，尚未证实题面与参考解错绑。** `rel-9384` 的归档参考解能通过题面唯一的 Piecewise 例子；两个 low 候选也能通过该例子，同时未通过原有完整评测。应分别报告公开例子与冻结评测结果，不能据此重写原始成绩，或断言 memory / 模型缺乏解题能力。

先前把“当前 SymPy 十题 reference smoke 通过”进一步解释为排除了题意与 evaluator 的语义不一致，超出了该检查的证据范围。本审计将其收窄为：参考解能满足当时执行的冻结评测契约；它不单独证明 issue 级覆盖充分，也不校准模型难度。

审计覆盖 SymPy 10 题与 Sphinx 16 题的 `scenario.yaml`、catalog、公开题面、来源关系与 selector 名称。测试与参考文件只做不透明哈希、文件数统计；未检查或导出其正文。后续公开探针将参考 overlay 原样复制到一次性源码副本，不向 solver 或 writer 暴露内容。未调用模型，未修改既有实验和原始分数。

完整逐题数据见 metadata audit（`artifacts/rsi-memory-v1/diagnostics/task-contract-metadata-audit-001.json`）；解释、同 PR 分组及相关文件哈希见 interpretation（`artifacts/rsi-memory-v1/diagnostics/task-contract-interpretation-001.json`）。前者绑定每题公开题面 SHA、bundle / synthetic / upstream revision、image route、guard 资产哈希与 F2P/P2P 名称、参考 overlay 哈希；所有 26 题的 guard 实际哈希均与声明一致。

| 确认的完整评测别名 | 共同契约 | 参考 overlay |
|---|---|---|
| SymPy `rel-17377`、`rel-18212` | 同 base；相同 patch、F2P/P2P、runner、角色与 image | 相同；也与 `exp-18199` 的 overlay 相同 |
| SymPy `rel-21309`、`rel-9384` | 同 base `70cd4ffd…`；patch `8511caf2…`；F2P 为 `test_extract_predargs` / `test_is_ge_le`，同一组 P2P | 相同，6 个文件；不透明 overlay digest `46ec9844…` |
| Sphinx 16 题 | 未发现相同完整 guard 契约 | 未发现相同完整 overlay 指纹 |

按本次精确指纹，26 个公开任务对应 24 个不同完整 guard 契约，SymPy 为 8、Sphinx 为 16。这只是可确认的重复下界，不代表其余契约统计独立。来源 Relationship 表还明确记录：SymPy `exp-18199 / rel-17377 / rel-18212` 同 PR 18199，`exp-19487 / rel-19558` 同 PR 19487，`rel-21309 / rel-9384` 同 PR 21309；Sphinx `exp-10673 / rel-2849` 同 PR 10673，`exp-8548 / rel-6415` 同 PR 8548。不同 issue ID 不能直接算独立的后续修复。

这些别名已存在于原始 membench SymPy chain；其 SHA `abffb226…` 与导入来源 commitment 一致。导入器分别复制每个 step 的公开需求、测试 patch 与 gold overlay；单题 projection 保留该 task 的 guard 与 selectors，仅改位置和 scenario identity，catalog 再按该题冻结 revision 绑定原 image。未发现这两层把 `rel-9384` 重新映射成 `rel-21309` 的证据。

SWE-ContextBench 原设计允许同一 PR 解决多个 issue，并从 PR 提取测试与实现修改；因此同 PR 的别名本身不能证明 builder 出错。论文也承认尚无全面人工验证来保证每题描述、测试与可解性。这里确认的是共享契约与覆盖问题，是否错绑仍需更直接的语义证据。[论文 §2.2.3、§2.2.6、A.5](https://arxiv.org/html/2602.08316v3)

公开例子的独立检查使用原题表达式 `refine(Piecewise((1,l<0),(0,True)),Q.positive(l))`，期望结果 `0`。四个一次性副本均使用 catalog 的固定 SymPy image `sha256:6fcaa60b…`、`network=none`、只读源码挂载；检查 import 来自候选目录，只输出布尔值和结果类型，没有执行或读取 hidden test。

| 副本 | 公开例子等于 0 | 已有冻结评测证据 |
|---|---:|---|
| 原始 task-entry baseline | 否，仍为 Piecewise | 原有基线 target FAIL / regression PASS |
| none / low 归档候选 | 是 | target FAIL / regression PASS |
| matched / low 归档候选 | 是 | target FAIL / regression PASS |
| 不透明归档 reference overlay | 是 | 当前十题真实 reference smoke 全通过 |

公开检查 001（`artifacts/rsi-memory-v1/diagnostics/sympy-piecewise-public-reference-001.json`） 保留前三个结果及 reference 本地准备未完成的状态：复制的冻结文件仍只读，覆盖前报权限错误，尚未运行 reference 容器。没有覆盖该记录。检查 002（`artifacts/rsi-memory-v1/diagnostics/sympy-piecewise-public-reference-002.json`） 仅在新的一次性副本中开放写权限、复制原 reference，随后运行相同探针并通过。原归档均保持不变；所有本次拥有的容器均已删除，两个检查都记录 cleanup proof。

当前 reference smoke（`artifacts/rsi-memory-v1/diagnostics/reference-sympy-current-001.json`） 未启用 position limit 或 single-real shortcut；整个 SymPy 十题场景通过，耗时 196.3 秒。结合公开探针，参考解确实覆盖了该 Piecewise 例子，因而不能把 shared guard 直接称为错绑。但 sole public example 通过不等于完整需求已满足；候选可能只修复了局部行为，原完整 PR 评测也可能要求题面没有充分说明的行为。本次不读取测试正文，无法在二者之间下结论。

后续分析应保留原 target/regression verdict、耗时与成本；另加契约别名和公开例子观察。issue 数、不同 PR 数、不同评测契约数分开计数。对 `rel-9384` 的 issue 级覆盖争议，应先标为待确认，避免将它的失败直接用于选择 memory 机制；不能通过改 selectors、补 target 答案或删掉不利结果来制造增益。
