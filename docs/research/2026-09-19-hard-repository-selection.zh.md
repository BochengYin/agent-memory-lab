# 下一轮复杂任务候选与最低 effort 约束

日期：2026-09-19。用户要求先找出 benchmark 中更难的 repo，并回查已有记录。本轮进行了历史结果和公开 benchmark 研究，没有启动新实验。

**首选已经接入的 FeatureBench / Pandas。** 最近合成题全通过，不能推断真实仓库任务普遍太容易。我们已有三道较大的 Pandas 功能实现任务；旧记录中它们尚未被完成。SymPy 与 Sphinx 也有具体难题可作补充，不必再以小型合成任务作为主要能力证据。

## 已有证据与用途

| 候选 | 本地历史证据 | 下一轮用途 |
| --- | --- | --- |
| FeatureBench / Pandas | Claude 在三种方法下各完整执行 3 题：0/9 个位置 solved，27 次尝试；Codex 仅有 2 个完成位置，均未解出，其余中断另列 | 优先校准复杂功能实现、跨模块理解与成功经验生成 |
| SWE-ContextBench / SymPy | Claude 一条完整 10 题链只解出 2 题；`nthroot_mod` 的三个具体任务在五个有完成结果的条件中均未解出 | 算法与边界条件类经验；先排除重复题和初始代码已含修复的情况 |
| SWE-ContextBench / Sphinx | Codex 两条完整链分别解出 9/16、8/16；7 道题在两条件均未解出 | 中等规模的 autodoc、事件与构建环境任务 |
| SWE-ContextBench / Django | 存在未解出的题，但占旧 cycle 已完成位置评测时间的 96.4% | 慢测试确认；不因评测慢而优先判为复杂 |

分母是观察到的 task-positions，不是独立问题数；不同方法与未完成链不能混成 repo 难度排名。旧 diagnostic 声明 medium，模型是 gpt-5.6-sol 与 Sonnet 4.5，因此上述结果也不是用户新指定最低 effort 的校准成绩。[逐任务、逐运行的本地证据](2026-09-19-hard-repository-local-history.zh.md)

官方 FeatureBench 论文给出 Pandas 任务平均 1522.9 行、19.2 个文件、39.2 个函数；其历史 Codex GPT-5.1 medium / Claude Code Opus 4.5 完成率为 10% / 5%。这是该 benchmark 中 Pandas 任务的统计，不能套作本地三题规模或当前模型预测。[论文 Tables 12、15、16](https://arxiv.org/html/2602.10975v1)

## 最值得先看的具体复杂任务

`large-test-all-methods` 要实现 GroupBy 统计、聚合、累计、shift、fill 与变换，涉及缺失值、dtype、索引对齐及 Series/DataFrame 一致性。其公开正式接口段列出 29 个方法签名、2 个文件路径；这个范围较集中，适合作为第一道复杂任务的校准候选。

`large-test-info` 涉及分组、分割和共享基础设施，公开接口段列出 42 个签名、22 个文件路径；`large-test-describe` 列出 25 个签名、11 个文件路径。计数只来自公开题面，不是实际 patch 规模。它们的共享概念可帮助选择后续任务，但当前 `pair_map={}`，还不能直接当作已验证的 source→target 链。

因此，先确认一个复杂 source 能在最低 effort、有限试错预算下形成可靠成功，再用不同任务检查迁移。若始终全失败，需要调整任务范围、工具反馈或时间预算；不能直接进入大矩阵，也不能将拆分任务的通过冒充原题通过。安全完成、代码回归和记忆干扰继续分别报告；可另外记录目标行为的部分进展，以免只剩全零结果。部分进展不替代正式完成，也不向 solver 泄漏隐藏断言。

FeatureBench V1.1 已修订部分公开题面；新增 fast split 无需 GPU。接下来核对本地三个实例与新版公开描述、fast 成员资格，保留旧输入，新数据另起版本。是否需要新增 MLflow / xarray 可在现有 Pandas 校准后决定。[官方仓库](https://github.com/LiberCoders/FeatureBench)、[一手来源与扩展候选](2026-09-19-hard-repository-benchmark-sources.zh.md)

## 从本轮开始的 effort 约束

- source、writer、reader 全部使用最低档；不再自动增加 medium 确认组。旧封存计划和历史结果不改写。
- Codex 用户界面称呼按用户的 light 理解；当前 probe 与请求支持的字面值为 `low`。五阶段 runner 原有 source medium 默认已改为 low，writer / reader 默认本来就是 low。
- Claude Code 使用 `--effort low`，但旧固定 Sonnet 4.5 profile 的 low / medium 都产生 `thinking_budget_tokens=31999`，因此不能宣称已实现最低推理预算。预算上限也不代表实际全部消耗。
- 下一个 Claude 批次先建立并验证新的 probe profile，确保实际请求符合最低档。官方文档区分 effort 与固定 thinking budget；不能只改 CLI 标签。`MAX_THINKING_TOKENS=0` 是关闭思考，不能静默把它等同于支持 effort 的模型之 low；此处不切换模型、不修改全局 Claude 配置。[Claude Code 配置说明](https://code.claude.com/docs/en/model-config#extended-thinking)

本轮只修改上述 runner 默认值并记录未来偏好；相关现有单元测试 41 passed。没有新增模型调用。
