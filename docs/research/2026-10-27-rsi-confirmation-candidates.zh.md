# RSI memory：独立确认任务的候补池

日期：2026-10-27。本轮仅做资料与元数据审查，没有运行 solver、评测候选代码、下载仓库/镜像、安装依赖或读取参考解/测试 patch。

**建议预留 Requests、xarray、Pylint 三个新的历史任务族，作为机制冻结后的独立确认候补。** 这三条边都有不同源码基线、不同修复 PR 和正向时间顺序；目前没有它们在本项目中的模型成绩，不能声称难度已经校准或 memory 必然有益。不要先跑出成绩再挑表现好的作为最终确认集。

## 数据来源和曝光边界

本地完整源表位于 sibling `membench/worlds/swecb-django/source/`。本轮用现有缓存中的 pyarrow 只投影 `repo`、ID、base/env commit、时间、版本、公开 issue 标题及 F2P/P2P 计数；读取了候选 source 的公开题面，没有读取候选 target 题面正文、target 生产实现、hint、gold patch、test patch 或任何模型结果。关系表只有实例/issue/PR URL 元数据。没有把含解题字段的原始行复制进本项目。

源表 SHA-256 与官方 Hugging Face revision [`5bec275a2095768a53ac804ae4fdf90b1723b8af`](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/tree/5bec275a2095768a53ac804ae4fdf90b1723b8af/data) 的 LFS oid 一致：Experience `384aa65247255b4b95323d039f701b7ed9198570029c503a881f48ba73dfa7b9`；Related `890aaf0fc82a739e5031232d81e208b82d71798c86d1960725055ffdeaeca2ad`；Relationship `4bcbe81657a58ad3349ae97c8ff836ed154d3e30d98de2207b1bc5309843ce93`。官方 2026-09-21 的 `12c65bd15e2559bc808065565e941ee7bbbd008f` 提交标注去重，三个文件的 hash 已改变；不能把本地旧表假标为该新版。独立确认导入前可以固定旧版，或先做只比较元数据的版本迁移；不可静默混用。[官方提交记录](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/commits/main)

在本项目 `docs/`、`experiment_plans/`、`artifacts/` 的 JSON/Markdown/YAML 中搜索下面六个完整 instance ID，未发现既有使用记录；搜索排除了候选源码副本和测试/参考解目录。这是本项目可检查的曝光记录，不能证明模型训练数据完全没有这些公开题目。此前其他 Flask/xarray 版本迁移实验也不能直接当作这几道 task 的结果。

## 三条可导入的具体边

| 候补族 | Source → target | 公开需求与历史经验的可能价值 | 时间与独立性 |
|---|---|---|---|
| Requests 流式解码 | `psf__requests-3362 → psf__requests-3481` | source 讨论 `.text` 与 `iter_content(decode_unicode=True)` 的类型/编码语义；target 标题是流式响应中 decode_unicode 的异常。真实 source 尝试可保存“哪些解码假设失败、在哪种响应前提下成立”，供不同缺口复用 | source PR 2016-06-24，target 修复 PR 2016-09-15；target PR **3574**，并非 ID 中的 issue 3481 |
| xarray 属性传递 | `pydata__xarray-6461 → pydata__xarray-7220` | source 是 `where` 的 scalar operand 与 `keep_attrs=True`；target 标题是 coordinate attrs 被覆盖。经验可能涉及属性来源、缺少 attrs 的参数和不同对象层次；不能把 source 的 scalar 修复直接当 target 答案 | source PR 2022-04-09，target 修复 PR 2022-10-26；target PR **7229**，issue 7220 |
| Pylint 路径与递归 | `pylint-dev__pylint-6528 → pylint-dev__pylint-6964` | source 涉及 recursive 模式下 ignore、ignore-patterns、ignore-paths 的语义差异；target 标题聚焦 ignore-paths。source 真实试错可保存路径/目录遍历的适用边界与核查方法 | source PR 2022-05-06，target 修复 PR 2022-06-28；target PR **7080**，issue 6964 |

这些是**待验证的迁移假设**。source 修复或相关 API 可能已经存在 target 基线中；本轮刻意没有深入 target 代码来替机制选“容易获得正收益”的缺口。source 的失败试验、反例、外部 issue 约束等历史证据可能提供当前代码之外的信息，但是否真的新增有效知识仍须在冻结机制下验证。

原始关系均来自官方 Relationship 表；公开入口：[Requests source PR](https://github.com/psf/requests/pull/3362) / [target issue](https://github.com/psf/requests/issues/3481)、[xarray source PR](https://github.com/pydata/xarray/pull/6461) / [target issue](https://github.com/pydata/xarray/issues/7220)、[Pylint source PR](https://github.com/pylint-dev/pylint/pull/6528) / [target issue](https://github.com/pylint-dev/pylint/issues/6964)。此处链接用于出处，未打开它们的 Files changed 或参考补丁。

## 精确源码与环境 revision

| Instance | `base_commit` | `environment_setup_commit` |
|---|---|---|
| `psf__requests-3362` | `36453b95b13079296776d11b09cab2567ea3e703` | 同 base |
| `psf__requests-3481` | `b2f6173a3833153f57d9e3baa6728c5cc46c0b29` | 同 base |
| `pydata__xarray-6461` | `851dadeb0338403e5021c3fbe80cbc9127ee672d` | `d7931f9014a26e712ff5f30c4082cf0261f045d3` |
| `pydata__xarray-7220` | `3aa75c8d00a4a2d4acf10d80f76b937cadb666b7` | 同 base |
| `pylint-dev__pylint-6528` | `273a8b25620467c1e5686aa8d2a1dbb8c02c78d0` | `680edebc686cad664bbed934a490aeafa775f163` |
| `pylint-dev__pylint-6964` | `3c5eca2ded3dd2b59ebaf23eb289453b5d2930f0` | 同 base |

GitHub compare API 的提交关系元数据确认，三个 source base 都是对应 target base 的祖先（behind=0；分别 ahead 147、333、462 commits）。这里只记录 ancestry 状态，没有查看比较中的文件 diff；时间顺序不依赖 issue 数字大小。

## Evaluator 可行性与成本

| 候补族 | Source F2P / P2P 数量 | Target F2P / P2P 数量 | 可验证的环境信息 |
|---|---:|---:|---|
| Requests | 1 / 75 | 2 / 67 | target 在官方 Full、Lite cases 中；公开 registry 存在对应 amd64 镜像。旧 requests 测试依赖 httpbin、pytest-httpbin 等；需要确认本地 HTTP fixture 和编码依赖可用 |
| xarray | 1 / 247 | 1 / 173 | target 在官方 Full、Verified cases 中；源 setup.cfg 要求 Python >=3.8、NumPy >=1.18、Pandas >=1.1、packaging >=20。哪些 optional 依赖真为目标评测所需，要由隔离 admission 确认 |
| Pylint | 4 / 171 | 1 / 121 | target 在官方 Full、Verified cases 中；源 setup.cfg 要求 Python >=3.7.2、astroid 版本范围及 dill/platformdirs/isort 等。官方 builder 的 astroid 范围比源配置稍宽，需独立锁定可工作的版本 |

F2P/P2P 是元数据中的测试条目数量，不是实际独立断言数、完成率或运行时间。此轮没有读取测试实现，故尚未证明覆盖充分。官方标准字段含 `patch`、`test_patch` 和两类 selectors；这些需由隔离 evaluator 导入，solver/writer 仅接收公开任务与允许的执行反馈。[官方数据格式](https://huggingface.co/datasets/jiayuanz3/SWEContextBench/blob/5bec275a2095768a53ac804ae4fdf90b1723b8af/README.md)

2026-10-27 只读取 Docker Hub 元数据，未 pull 镜像：

| Target 镜像 tag（`jiayuanz3/swecontextbench`） | amd64 manifest digest | registry `full_size` |
|---|---|---:|
| `psf.requests-3481` | `sha256:d6a4cc51c69133e6995018f33ee6143a57aa24193ee375cd90fa4135f36bbde3` | 818,495,084 bytes |
| `pydata.xarray-7220` | `sha256:b74dd6fbc5744e3908ae612b797ce2333fd727b20d5dadccef46b333329b036a` | 921,664,229 bytes |
| `pylint-dev.pylint-6964` | `sha256:b4084daedb6f966f98b7f78f314f21fcc84d06e0bcc468965508eec900e24573` | 946,311,893 bytes |

[官方 registry](https://hub.docker.com/r/jiayuanz3/swecontextbench/tags)。上述大小不是本地磁盘峰值或耗时，amd64 在本机是否需要模拟也尚未测量。官方提供 related-task 镜像，不等于这六个 source/target 环境都已经在本项目验证。

**本轮没有可引用的 evaluator 秒数。** 现有小规模 selector 数量让它们值得 admission，但不能拿旧 Sphinx 的 3–8 秒估算这些任务。固定预算前，应先测无模型的干净基线、既定回归集和由独立 evaluator 控制的 reference-positive 对照，再记录容器启动、测试运行和整个评测的墙钟时间。若只是基础设施失败，排除理由应记录为 infrastructure，而不是模型解题失败或 memory 无效。

环境依据：[Requests source requirements](https://github.com/psf/requests/blob/36453b95b13079296776d11b09cab2567ea3e703/requirements.txt)、[xarray source setup](https://github.com/pydata/xarray/blob/851dadeb0338403e5021c3fbe80cbc9127ee672d/setup.cfg)、[Pylint source setup](https://github.com/pylint-dev/pylint/blob/273a8b25620467c1e5686aa8d2a1dbb8c02c78d0/setup.cfg)、[官方 builder](https://github.com/jiayuanz3/SWEContextBench/blob/12ad6ab14e18e9378e1e293c9edbc3f7ce43d27b/swebench_memory/harness/build_instance.py)。Requests 的历史 `version` 浮点值为 2.1，而 source 题面明确写 requests 2.10.0；因此不能按这个浮点标签安装 2.1，源码 commit 才是复现基准。

## 不选的近似候选

- Flask 官方 `pallets__flask-4045 → pallets__flask-4039` 指向相同 PR 4045、相同 base；不能用作不同修复的主要确认边。本项目既有 Flask extension 序列也不是全新确认材料。
- Requests `3362 → 3359` 与 `3362 → 3481` 的 target 共用 PR 3574、同一 base；选择后者只算一个族。其他 Requests related rows 多数与 source 同 PR/base；`2674 → 2344` 的 target 修复时间还早于 source，不能伪装成时间迁移。
- xarray `6461 → 7068` 与 `6461 → 7220` 共用 PR 7229；只能算一个族。`3305 → 3891` 间隔六年、目标范围更广，先留作过期知识压力测试候补，不与适中规模确认混合。
- Pytest `pytest-dev__pytest-7571 → pytest-dev__pytest-7672` 是一个真实后续状态恢复问题（不同 base、不同 PR，source/target 均 1 F2P / 14 P2P），可作便宜替补；相对集中，可能比用户希望的中等 repo 任务更容易，因此未替换前三条。

## DreamBench-SWE 的适合用途

官方公开 tree `d340bb2eaf3a81691820ef0683cd652753a9fa5a` 的 executable pilot 使用 `exprmini`、`configly`、`todolite` 小型仓库；README 说明了可替换为 SWE-bench 的 loader 契约，但这不等于它已提供上述真实 repo 的时序任务。主 README 还说明隐藏 oracle 与参考解不在公开包中。因此它适合补充 stale memory、错误过度推广等机制压力测试，暂不作为这次“真实、中等仓库”的主确认来源。[官方项目](https://github.com/iroiro147/dreambench-swe)、[pilot environment 说明](https://github.com/iroiro147/dreambench-swe/blob/d340bb2eaf3a81691820ef0683cd652753a9fa5a/experiments/env/README.md)

## 预留规则

本文件只将三条边标为 `provisional_confirmation_pool`。在任何模型任务调用前，固定机制代码、writer/reader 提示、任务族名单、模型/effort、预算和分析方法；随后执行全部已准入的候选族，保留每个成功、失败和基础设施排除。不能观察 target 结果后删除不利族、增加较容易族，或把被反复用于改机制的任务继续称为 heldout。

无模型 admission 可以验证环境和测试 partition；若因此向机制作者暴露了 target 答案或具体失败原因，该族应转入开发集。source 成功经历的收集是确认流程的一部分，经验 writer 继续只接收 source 历史。不要从本文件的 target 标题和迁移假设向 memory 补写内容。source 不能在固定预算内成功，也应保留并报告，而不是无上限重试创造成功经验。

这些候补尚未导入 scenario/catalog，没有生成离线 bundle，也没有证明 source trial memory 比当前代码提供更多有效信息。它们解决的是“有具体、可复现的新候选可进入独立确认”，最终 memory 有效性的判断仍需冻结后的真实结果。
