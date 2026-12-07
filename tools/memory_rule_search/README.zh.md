# 记忆规则外层优化器

`policy.py` 定义可组合的规则。它读取调用方已经核验且按时间排序的同来源卡库，执行召回、重排、弃选和按角色送达。写回提示复用已有捕获策略，已验证卡片的写回仍要求目标与回归均通过，以及清理证明。卡片留存和去重只改变可读卡库，源证据保留在调用方。

`proposer.py` 按当前失败计数和历史效果排序，自动提出单项变化及双项组合。`outer.py` 在同一开发窗口为现行规则和每个候选配对，核验完整结果，保存每轮提案、诊断、评分、实际晋升和拒绝原因。状态保存在 SQLite。候选已经登记但执行未闭合时，账本保留待核验记录，防止重复发起同一比较。

## 运行与恢复

在项目根目录用已固定的 campaign JSON 运行。下面的 `--rounds` 是累计总轮数。同一账本已闭合十轮时，把总轮数增加到二十可以继续至第二十轮，前十轮无需重跑。如果候选空间耗尽、评测中断或证据缺失，命令会给出可检查的状态。

```sh
PYTHONPATH=src:. .venv/bin/python -B -m tools.memory_rule_search.outer_cli \
  --state PATH_TO_LEDGER run --campaign PATH_TO_CAMPAIGN --rounds 10
PYTHONPATH=src:. .venv/bin/python -B -m tools.memory_rule_search.outer_cli \
  --state PATH_TO_LEDGER status
```

campaign 固定初始规则、开发套件、可信评测命令、每轮候选预算和输入摘要。配置带有 `confirmation` 列表时，每个验证窗口包含独立的套件、命令和超时。确认窗口和开发窗口使用不同任务 ID。候选可在开发评分后自动参加当轮确认，真实 T/R 验证成功后才能更新运行规则。

每次执行前和入账时重新核对固定输入。已有终态评测证据时，可通过 `reconcile --results` 导入原请求的结果而不再执行。已有明确终止结果但无法评分时，可通过 `abandon --request-sha256 --reason` 记录裁决并继续探索其他候选。放弃的轮次保留证据，计数时排除在已评完轮数之外。

```sh
PYTHONPATH=src:. .venv/bin/python -B -m tools.memory_rule_search.outer_cli \
  --state PATH_TO_CONFIRMED_LEDGER policy
```

没有配置确认窗口的账本用于开发选择。也可以把其中冻结的最终胜出规则对照起始规则做一次独立真实代码评测。调用方准备固定初始代码、历史卡库和可执行检查器，`native_eval` 运行实现、独立复核和 T/R 检查，并保存受控工作区、角色输入及实际结果的证据引用。

```sh
PYTHONPATH=src:. .venv/bin/python -B -m tools.memory_rule_search.confirm \
  --development-state PATH_TO_DEVELOPMENT_LEDGER \
  --config PATH_TO_FRESH_NATIVE_SUITE --output NEW_OUTPUT_DIRECTORY
```

## 判断口径

- 开发回放统计适用卡命中、无关卡、正确留空和角色记忆段 token，适合筛选。
- 正式采纳按逐任务 T/R 配对。任何 R 损失挡住晋升。没有 R 损失时，可依据 T 净增晋升。确证判定相同后才比较相应的 R 或全量 token。
- 评估器或执行异常产生 UNKNOWN。证据不完整时保留当前规则。
- 固定历史卡库评测能够检验已有记忆的管理、检索和送达。捕获提示的端到端效果需要让两臂独立获取并验证新卡，再对照未来任务。
