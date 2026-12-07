# 可测试编码经验积累的公开 benchmark

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

2026-11-24。基于论文、数据集和官方运行文档，尚未在本地运行这些 benchmark。

优先用 **Continual Learning Bench 的 Codebase Adaptation** 补两个新仓库，测 Codex 从空库开始积累经验。再用 **VibeMemBench** 的公开历史轨迹测写回和检索。两套数据回答不同问题，如果后题没受益，可以分别追查前序经验能否帮上忙，以及当前规则能否把它找出来并送达。

上轮原卡与无卡的 13 对正式对照中，10 对两边的修复后 T 都通过，2 对都失败，1 对只有原卡组通过。已有结果适用于这批题和卡。下一批需要在看新规则结果之前，确认公开历史里有哪些可能复用的行为，并让无卡对照覆盖不同难度。 本地配对报告（`artifacts/memory-rule-search/frozen-online-cards-paired-20261124-001/report/report.zh.md`）

## 六套近期候选

| Benchmark | 任务与公开材料 | 对本项目的用途与边界 |
| --- | --- | --- |
| **Continual Learning Bench · Codebase Adaptation**，2026 年 6 月 | 19 道真实 Python PR 题，`jazzband/tablib` 9 道、`jd/tenacity` 10 道。官方按仓库分段，每题从各自的基准提交和干净镜像开始。公开任务及运行器，可在有明确节点时分别读目标测试与回归测试。 | 最接近现有从空库写卡、后题读卡的流程。官方按预算内解题和步数给分。本项目可单列 T、R 与步数。任务之间有共享文件、测试或项目惯例，具体哪条经验能迁移仍需事先核对。 [论文](https://arxiv.org/html/2606.05661v1#A2) · [官方运行文档](https://github.com/pgasawa/continual-learning-bench/blob/main/src/tasks/codebase_adaptation/README.md) · [数据与镜像说明](https://huggingface.co/datasets/continual-learning-benchmark/continual-learning-bench-data) |
| **VibeMemBench**，2026 年 9 月 | 90 个真实仓库、111 道目标题和 3,634 条历史轨迹，其中 56 道目标题为 Python。公开任务、轨迹、镜像标识和评测代码，提供记忆开关的配对协议。 | 适合冻结同一批历史，检查我们的写回和检索。作者保留了在参考设置中从历史经验受益的目标题，因此结果针对这类精选题。 [论文](https://arxiv.org/html/2609.23570v1) · [公开数据](https://huggingface.co/datasets/Tongyi-ConvAI/VibeMemBench) · [评测代码](https://github.com/AlibabaResearch/DAMO-ConvAI/blob/main/VibeMemBench/README.md) |
| **MemDev-Bench**，2026 年 10 月 | 22 个仓库、555 道目标题、4,869 道可执行前序题，涵盖四种语言。论文区分强相关、弱相关与无关历史，按时间解前题建库，到后题冻结。完整数据和运行器的公开下载尚未核实。 | 最贴近「少量相关卡埋在大量历史里时，能否找对」这个问题。可先用其相关历史、带噪声历史和长仓库历史三种设置设计选卡压力测试。 [论文与任务构造](https://arxiv.org/html/2610.27524v1) |
| **EvoAgentBench**，2026 年 7 月 | 软件工程子集公开了 87 道前序题、56 道测试题和 15 个按可复用工程能力划分的任务组。这一子集源于 SWE-bench Verified，仓库有评测代码与固定划分。 | 适合检查经验能否迁移到不同题型，并用官方映射筛出跨仓库的可比任务。需把九库以前做过的 issue 去重，跨仓库配对数量也需单独核对。 [论文](https://arxiv.org/abs/2607.05202) · [工程运行器](https://github.com/EverMind-AI/EvoAgentBench/blob/main/benchmark/README.md) · [固定划分](https://github.com/EverMind-AI/EvoAgentBench/blob/main/benchmark/data/splits/README.md) |
| **ChainSWE**，2026 年 7 月 | 论文版收录 54 个 Python 仓库的 304 道连续缺陷题。原协议有把模型前次补丁带入后题的条件，也有额外带入历史会话的条件。公开数据可查。 | 适合测试个人 coding agent 连续维护代码时的积累与错误传播。若借题测经验卡，两组需从同一基准版本开始，包含相同的官方前序修复。这个配对属于本项目改造协议。 [论文与实验协议](https://arxiv.org/html/2607.02606v1) · [公开数据](https://huggingface.co/datasets/C-lister/ChainSWE) |
| **SkillEvolBench**，2026 年 5 月 | 180 道设计任务，分 30 个任务族。每族先做 3 道题积累，再冻结经验做 3 道后续题，覆盖环境变化、干扰与组合任务。公开任务与运行器含 Codex CLI 接口。 | 可测规则是否能抽象成可复用技能，适合作为真实仓库之外的补充。任务由作者设计，包含代码和其他工具工作流。 [项目与协议](https://skillevolbench.github.io/) · [公开运行器](https://github.com/AIoT-MLSys-Lab/SkillEvolBench) |

**SWE-Bench Pro V2** 可补充难题来源。11 月论文修订版报告了 642 道题和一个 51 道题的 Hard 切分。用它测试积累学习时，前后题的关系和可见历史需要另行构建。 [论文与数据入口](https://arxiv.org/abs/2610.24206v2)

## 接入顺序与配对口径

1. **先测从空库积累。** 用 `tablib` 和 `tenacity` 按官方顺序跑本项目现有写回。每道后题用同一个模型、同一个基准提交和同一预算配对。两组分别允许和关闭历史卡输入。从空库开始的配对结果纳入没有选出卡的题，保留对实际系统覆盖率的观察。
2. **再测固定历史。** 选 VibeMemBench 的 Python 题，冻结目标开始前已存在的同仓库历史，让当前写回器独立生成卡。通过对照无卡、当前规则选卡与独立确认适用的历史卡，区分经验是否可迁移、写回有没有保留关键规则，以及检索有没有送到。适用性确认只用前序公开材料和后题公开要求。对照前固定范围，排除本项目已做过的 issue 和重复补丁，参考答案及正式测试只交评测端。
3. **用修复后 T 判断增益。** 每道目标题记录前题来源、入库卡、选中的卡以及实现与复核各自收到什么。T 决定是否观察到增益或反转，R 单独记录。未评分保留未知。步数、耗时与公开 benchmark 的官方分数可各自附报。
