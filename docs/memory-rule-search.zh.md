# v2 选卡规则的 RSI

工具在 SQLite 中保存当前规则、每轮候选、改动假设、评测结果和晋升理由。初始规则沿用 v2。每轮改一个参数，即概念命中下限、选卡上限或同分顺序。下一轮围绕当前规则生成候选。同一评测集用完当前规则的相邻候选后结束本批搜索，后续批次可以继续使用同一个账本。

## 启动

在仓库根目录准备一个评测集 JSON。每个 `case_id` 指一个需要双臂完成的任务实例，包含其重复编号（如有）。`setup` 由评测器解释，用来标识两臂共用的模型、预算、卡库快照、任务版本和评估配置。

```json
{
  "schema": "memory-rule-search.suite/v1",
  "case_ids": ["task-01/repeat-01"],
  "setup": {
    "model": "your-resolved-model",
    "budget": "your-fixed-budget",
    "bank_snapshot": "your-readonly-bank-revision",
    "evaluator": "your-test-suite-revision"
  }
}
```

```bash
PYTHONPATH=src:. .venv/bin/python -m tools.memory_rule_search --state /tmp/memory-rsi.sqlite3 \
  run --suite suite.json --rounds 3 --evaluator .venv/bin/python your_evaluator.py
```

工具在每轮把 JSON 请求从标准输入交给已配置的评测程序。评测程序在同一配置下执行两臂，用 `tools.memory_rule_search.selector.select_context(cards, task_text, policy, encode)` 应用对应规则。两臂使用同一份按时间排序的已准入卡库和同一个 token 计数器。此函数返回选中的卡和送达文本，可接入你现有的 agent runner。评测程序负责执行任务、供给实际 T/R 和可得的资源计量。

输出必须是一个 JSON 对象。以下是**格式示例**，其中占位值由实际请求和运行记录填写。每个 case 要返回两个不同运行的结果。

```json
{
  "schema": "memory-rule-search.results/v1",
  "request_sha256": "<请求信封里的 request_sha256>",
  "rows": [
    {
      "case_id": "task-01/repeat-01",
      "incumbent": {
        "policy_sha256": "<request.incumbent.sha256>",
        "run_id": "<当前规则本次运行身份>",
        "target": true,
        "regression": true,
        "tokens": 1200,
        "elapsed_seconds": 32.5
      },
      "candidate": {
        "policy_sha256": "<request.candidate.sha256>",
        "run_id": "<候选规则本次运行身份>",
        "target": true,
        "regression": true,
        "tokens": 1110,
        "elapsed_seconds": 30.1
      }
    }
  ]
}
```

T 和 R 是独立的布尔值。未观测写 `null`，token 和耗时缺失也写 `null`。token 应用相同口径计量，并计入选卡或筛选所用的模型调用。耗时独立报告。运行身份在账本内唯一，关联到评测端保留的实际证据。工具核对请求、规则和任务集合。环境与测试的真实性由接入的评测程序负责。

## 选择规则

只有完整 T/R 且当前规则已经通过的回归项全部保留时，候选才有资格晋升。按以下顺序判断。

1. T 的新增通过数超过反转数。
2. 逐题 T 相同，且 R 新增通过。
3. 逐题 T 和 R 相同，且两臂 token 都完整、候选的合计 token 更低。

缺少 T/R 留为未定。T/R 相同且 token 缺测时保留当前规则，本批搜索可以继续。评测退出、超时或返回无效结果后，自动循环保留这一轮的记录并停下。已经发出的待评测请求也会保留，重新启动不会替它再启动一次评测。异步接入可以用 `propose` 导出请求，`record` 导入实际结果，或者用 `fail --request-sha256 … --reason …` 结束一次失败的评测。`status` 输出当前规则和历轮指标。

晋升是在当前评测集上供搜索接续使用的决定。上线规则前可以用独立新题验证收益。九库封存的 T/R 是原规则的历史观测，新候选使用新的实测结果。
