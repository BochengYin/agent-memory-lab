# Pandas 断网首轮：source 校准与停止原因

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

日期：2026-09-19。已经实际运行，当前未进入四组记忆效果比较。

## 实际结果

首个任务为 FeatureBench `featurebench-pandas-large-3 / large-test-all-methods`。固定上限为两次候选，每次求解 600 秒、正式评测 180 秒。实际模型为固定 runtime 的 `gpt-5.6-sol`，每次请求均观测到 `reasoning_effort=low`，对应用户要求的最低档。

| 提交 | 求解耗时 | 正式评测 | 目标 | 既定回归分区 |
|---|---:|---:|---|---|
| attempt 1 | 373.3 秒 | 21.1 秒 | 未通过 | 未通过 |
| attempt 2 | 367.4 秒 | 19.5 秒 | 未通过 | 未通过 |

两次提交属于**同一 source 任务、同一 source session**；第二次的候选 hash 与第一次完全一致，因此只有 **1 个不同的 patch**，不是两个独立样本。源代码修改集中在 `pandas/core/groupby/groupby.py` 和 `generic.py`，快照还含测试缓存等生成文件。第二次约 6 分钟求解没有产生新的最终代码变更；没有保存完整内部轨迹，不能推断其每一步试错或停滞原因。

source 执行合计 **790.2 秒（13 分 10 秒）**，包含求解、正式评测和清理，不包含之前的环境构建、预检和之后的诊断。两个候选都正常生成，并非超时；评测无基础设施错误；最终清理证明完整。

网关观测合计 56 次模型请求、3,253,493 input tokens、13,803 output tokens。输入数包含各轮重复上下文，现有证据没有提供足以换算实际账单的 cache/billing 明细，不能把它等同于未缓存收费 token。

## 回归指标发现的问题

对未修改的 task-entry 另做一次正式评测，使用同一镜像、同一 guards、同一六项 evaluation semantic commitment：**初始目标失败、初始回归分区也失败**。耗时 19.0 秒、无基础设施错误；初始副本与原 task-entry hash 均未改变，两个 evaluator 容器正常移除。

因此，上表的 `regression=false` **不能直接计为 agent 新增代码回归**。也不能由 `false → false` 得出新增回归为零：分区级布尔值没有区分原本通过的单项测试。

追加的逐 selector 诊断已完成，10 次独立离线 invocation 耗时 54.4 秒。这里的 selector 是 **5 个文件级测试组**，不是 5 条独立 pytest case：初始代码有 4 组通过、1 组失败；唯一候选的结果完全相同。两个候选快照 hash 一致，因此只评测一次不同的 patch。

在原本通过的 4 个文件组上，新增失败为 **0 个**。原本失败的第 5 组内部仍可能有单项通过/失败变化，当前文件级布尔证据不能排除；不能将结论写为“完整代码回归率为 0”。所有 invocation 无基础设施故障、使用 `network=none` 且容器正常清理。原正式聚合判定保持不变，隐藏失败详情没有进入 source/writer/probe。

## 断网与最低 effort

- solver 处于 Docker internal network；正式 evaluator 使用 `network=none`。只保留指定模型与 OAuth 网关。
- 预检实际阻断公网 DNS、直接 IP/HTTPS、`host.docker.internal:443` 的预检路径、通用 HTTP proxy 与任意 CONNECT。宿主机项证明该主机名访问失败，不宣称扫描过全部宿主机 IP/端口。
- 模型网关还拒绝 provider-hosted 搜索、远程 MCP 和远程 URL 输入，防止通过模型服务绕过容器断网。实际 source 的 56 次请求均经过该检查，没有联网工具请求被放行。
- Pandas 镜像基于干净 solver，仅引入冻结 native modules 和第三方依赖；没有完整 Pandas Python 实现。可见 `test_pipe` 6/6 通过。任务中缺失的方法仍缺失。
- 候选 Git 仅含重建 baseline 的单根提交，不含 upstream commit、其他 refs、dangling objects 或 alternates；私有原始 bundle 父目录不挂入 solver。
- Claude 的预检验证了 CLI `low`、联网工具禁用及实际请求的 1024 thinking budget。**本轮没有调用 Claude provider**，不把预检当作 Claude 求解成绩。

Pi 的 hook 能拦截工具，但本轮没有更换为 Pi harness；网络边界由现有隔离容器与受限网关执行。

## 哪些阶段没有运行

没有通过“目标与既定回归同时通过”的 source，因此没有提炼 seed、没有入库经验，也没有启动 C0 / describe update / C1。实际 replay 入口已运行并记录 `stopped_no_safe_seed_source`，在任何 writer/reader 模型调用前停止。

`none / fixed / append / maintained` 的状态转移、R0 读取、独立提炼与 curator、不可变快照以及新 session 接线已实现；这只表示接线完成，**不表示四种方法已完成效果评测**。也未进行读取时机消融、自主在线积累或长期风险测试。

公开任务审计还确认：info 已包含 all-methods 的全部 29 个公开要求函数；describe 与 source 又存在部分共同缺失实现。因此后续有限安排只能标为“有重叠风险的相关任务复用诊断”，不能自动称为纯迁移或长期积累。见[公开配对审计](2026-09-19-pandas-public-task-pair-audit.zh.md)。

## 工程验证与历史保留

本轮相关单元测试 **246 项通过**，包括来源与版本绑定、仅成功来源写入、路径/符号真实性、固定读取预算、正常失败与基础设施失败区分、probe 禁写以及清理失败时停止后续 curator。

前两次启动在模型调用前因新 profile hash 未同步绑定 runtime declaration 而失败；已修复并保留原记录，没有把它们计为求解失败，也没有改写其缺失的 live cleanup proof。有效 source 为 `stage1-source-calibration-03`。

## 证据

- source cells（`artifacts/pandas-memory-v1/codex/cells.json`）
- 有效 source telemetry（`artifacts/pandas-memory-v1/codex/stage1-source-calibration-03/work/source-large-test-all-methods/telemetry.json`）
- 未修改 baseline 正式评测（`artifacts/pandas-memory-v1/preflight/baseline-evaluation-all-methods-001/result.json`）
- 逐文件组回归诊断（`artifacts/pandas-memory-v1/preflight/regression-selector-diagnostic-all-methods-001/result.json`）
- replay 停止记录（`artifacts/pandas-memory-v1/codex/replays/pilot001/result.json`）
- 网络预检（`artifacts/pandas-memory-v1/preflight/network-proof-003.json`）
- 镜像验证（`artifacts/memory-probe-pandas-v1/environment/verification-003/verification.json`）
- Git 历史隔离审计（`artifacts/pandas-memory-v1/preflight/git-isolation-audit.json`）
- 模型调用前的启动故障审计（`artifacts/pandas-memory-v1/codex/setup-failure-audit.json`）

下一步应先让回归集真正建立在初始通过的检查上，并校准能够产生可验证学习的 source/反馈粒度。当前结果不足以判断任何 memory 方法有效或无效；没有依据提高 effort 或启动全空 bank 的长序列。
