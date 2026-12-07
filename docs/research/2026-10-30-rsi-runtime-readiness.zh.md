# 新任务运行环境：xarray 已完成离线依赖预检

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

xarray `6461→7220` 的两个精确公开基线已经能在隔离环境中导入并运行小型公开自测。新镜像通过现有 `admit_probe_solver_image`，得到 `TrustedContainerImageAdmission`。主协调者随后完成四项原生资格检查：两个 baseline 均为 `FAIL/PASS`，两个 opaque reference 均为 `PASS/PASS`，清理和只读快照检查通过。当前可以进入有预算的 source 能力校准，尚无模型成绩。机器记录（`artifacts/rsi-memory-v1/diagnostics/runtime-readiness-20261030.json`）、原生资格 manifest（`artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/qualification-002/environment-manifest.json`）

本次检查了四组任务的官方元数据及已有运行资源：

| 任务族 | 已验证资源 | 当前边界 |
| --- | --- | --- |
| pytest `7571→7672` | 本地 pytest7 镜像实际为 Python3.10，带 py、attrs、pluggy 等依赖 | 优先级调整后没有物化两个历史6.0基线。后续仍可通过源码覆盖验证兼容性，镜像标签差异本身不能判定失败 |
| Requests `3362→3481` | 官方精确 base/env commits 和测试条目数量已固定 | 未找到专用本地镜像；HTTP fixture、编码依赖和完整原生评测尚未验证 |
| xarray `6461→7220` | 两个精确 base 的 workspace 导入、公开自测通过；新镜像准入和四项原生资格通过 | 可以进入 bounded source 校准；模型能力和记忆增益仍未知 |
| Pylint `6528→6964` | 官方精确 base/env commits 和测试条目数量已固定 | 未找到专用本地镜像；已检查镜像缺少 astroid，尚未验证历史版本的依赖兼容性 |

以上四组在阅读公开 target 后均属于 development。Requests source 的 `version=2.1` 是原表浮点元数据，不能据此安装 Requests 2.1。所有源码身份都应使用完整 commit。元数据、来源文件哈希与条目数量（`artifacts/rsi-memory-v1/diagnostics/runtime-readiness-20261030.json`）

xarray 的公共 bare mirror 位于 `artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/xarray.git`，只有两个 depth1 公开 base：

- **source-base：** `851dadeb0338403e5021c3fbe80cbc9127ee672d`。
- **target-base：** `3aa75c8d00a4a2d4acf10d80f76b937cadb666b7`。

镜像复用缓存的 Python3.10.20、NumPy1.26.4、Pandas1.4.4 等依赖。两个快照都从 `/workspace/xarray/__init__.py` 导入；普通加法、`where` 和独立的公开 pytest 自测均通过。只读挂载前后的树哈希相同，容器清理有证据。删除安装元数据后，源码的版本标签回退为 `999`；此标签不承担版本证明，身份由 commit、归档和树哈希确定。两个精确 base 的最终检查（`artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/build-003/public-base-verification.json`）

现有 pandas solver 不能直接满足 xarray。其实测默认 Python3.11 有 NumPy，但没有完整 pandas 或 scipy；备用 Python3.9 连 NumPy 也没有。它的 pandas native overlay 需要配合 pandas 候选源码，不能当作 xarray 的完整第三方依赖。实际导入记录（`artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/dependency-probes-001.json`）

因此新增了独立派生镜像，保留原 agent runtime 和 CLI，单独复制经过清理的 Python3.10 依赖前缀。候选目录存在 xarray 时，默认 `python` 和 `pytest` 选择这个前缀；原绝对路径 `/usr/bin/python3` 仍为3.11.2。镜像不含 xarray 包、安装注册、仓库或参考解，构建输入只有环境脚本。原 parent 和既有镜像都没有被覆盖。源码排除检查（`artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/build-003/source-exclusion.json`）、[新构建器](../../tools/rsi_memory_study/xarray_environment.py)

前两次构建的拒绝记录保留：第一次发现新 Python 需要 GLIBC2.38，随后改用隔离 loader 和共享库目录；第二次是严格文件名检查命中了自身的 runtime `.pth` 文件。最终 `build-003` 通过环境检查，未覆盖前两份记录。完整审计（`artifacts/rsi-memory-v1/diagnostics/runtime-readiness-20261030.json`）

可供下一步精确绑定的产物：

- **镜像：** `agent-memory-lab-memory-probe-solver@sha256:8f91d66b8ed3e8aca0ffd3a17dc5ecf6339f7859e6874b111a12f6038c41e4bb`。
- **solver lock：** build-003/solver-image.lock.json（`artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/build-003/solver-image.lock.json`），SHA `56dca77eda96fa3b47996e5f7c286676a78b518981885e2d3ec4c996314b86ad`。
- **接口：** `Study(..., solver_lock=...)` 以及 backend 已有的 `scenario_loader/catalog_builder` 注入；固定评测继续使用独立容器和现有 `SWEBenchEvaluator`。

独立只读审查还确认了 source 与 target 的 manifest 子集校验会返回相同的完整 proof，仍覆盖两道任务的四项资格。动态路由沿 `Study→backend→create_learning→phase evaluator` 使用同一固定镜像，旧默认和历史 helper seal 分支保留。manual source 选择会重新验证原始 source admission 与 evidence；empty control 拒绝历史输入。相关159项测试和新增 task-environment 的27项测试通过。审查记录（`artifacts/rsi-memory-v1/diagnostics/runtime-readiness-20261030.json`）

本次没有调用 provider，也没有读取这四组任务的隐藏测试或参考实现正文。一次初始的 sibling 搜索误返回了无关旧 Jinja oracle 文本，已排除于所有产物、任务输入和机制。所有 Docker 检查及构建均禁用网络；唯一远程操作是公开 GitHub 的两个精确 base 获取。新增构建器的7项测试通过。上述资格证明固定原生评测在该环境中可运行；模型能否在预算内成功、合法 source 经验能否帮助 target，仍需要真实实验。
