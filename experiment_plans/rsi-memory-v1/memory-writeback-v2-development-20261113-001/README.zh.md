# 记忆 v2 开发实验准备

这些配置尚未调用模型或 Docker。使用新增的 `codex-sol61-medium-memory-v2` / `codex01591-memory-v2`，保持旧 NONE 客户端和历史产物不变。solver 是 `gpt-6.1-sol` / medium，每个诊断 attempt 900 秒、最多 100 请求、并发上限 4。source 在成功后另用 LOW 四参数 / 90 秒只读写回，费用和时间单独记；本轮 source 只允许 1 个 attempt。target 每格只有 1 个 attempt 和 1 次正式评测。

`sympy-10` 已披露隐藏测试，v2 的第三步应用协议受此影响。因此 sympy 的任何结果都只算开发信号。`django-16` 的 private、候选和评测细节没有被打开，本客户端也未准入该场景。冻结门槛满足后仍需按用户约定先停下确认，再进行 held-out。

## 固定来源

新 descriptor 是 `artifacts/rsi-memory-v1/discovery/memory-writeback-v2-development-source-pool-20261113-001.json`。它只读取 sympy / public synthetic 的 scenario 元数据、公开题面和 source revision 的一个既有生产文件 SHA。没有读取隐藏测试、参考解或 Django 内容。`exp-18199 → rel-18212` 明确标为已有重复题控制；不能作为独立泛化收益。

v1 对照保持原 pilot 卡片的原始字节和内容摘要 `93a1db36…`，用独立 legacy proof 验证，不伪造新的 RSI source。其来源的 CLI / source 时间与本轮 v2 source 不同，所以 v1 对 v2 是整组记忆条件比较，不能归因成单一写回文案的效果。

## 顺序

1. 完成源码审查、离线套件和 Docker 隔离资格检查。
2. 执行 `v2-qualification-numeric-source.json`，核验实际 source 目标与回归通过、只读 capture、不变快照、MED4 / LOW4 和 owned cleanup。
3. 运行下方生成器的 `qualification` 模式。它只在真实 source 成功并通过严格准入后生成 target 配置：related 的 none / v2，以及能从原公开题面保证零概念命中的一个控制。若 related 没有任何命中则拒绝生成正例；没有零命中题时明确记录 unavailable，不改题面或造卡片。生成器不执行 actor。
4. 资格通过后，分别执行三个 `v2-development-source-exp-*.json`。先 `exp-19487`，再其余两题；每题全新会话、独立工作区，不传入 target 信息。
5. `target` 模式为 rel-19484 生成 9 格配置，顺序是 none / v1 原卡 / v2 lesson，重复 3 次。所有实际卡路径、内容 SHA、source proof 在生成时才读取、验证和冻结，不使用占位 pin。
6. 三个 source 都成功后，`retention` 模式为另外 6 个 sympy rel 题生成 3 份 12 格配置。每题 none / v2 累积卡 bank 成对，各 3 次。bank 顺序预先固定为官方 source position：18199、19487、21055；这不表示 source 解题会话延续或复用。
7. 保留所有失败、无评测和未启动状态，不用成功替换失败；判断开发门槛时分别报告目标、回归、负迁移、真实曝光与零命中，以及 source 成本。

```bash
env PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 .venv/bin/python experiment_plans/rsi-memory-v1/memory-writeback-v2-development-20261113-001/construct_target_configs.py qualification
env PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 .venv/bin/python experiment_plans/rsi-memory-v1/memory-writeback-v2-development-20261113-001/construct_target_configs.py target
env PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 .venv/bin/python experiment_plans/rsi-memory-v1/memory-writeback-v2-development-20261113-001/construct_target_configs.py retention
```

只有冻结机制与 none 配对运行的 held-out 结果才支持机制有效性；单个开发目标通过不能替代它。
