# Codex 在 rel-19484 上 0 通过的根因（2026-11-12）

状态：根因已确认（离线复现，未调用任何模型）。证据目录：
`artifacts/rsi-memory-v1/diagnosis-codex-rel19484-20261112/`

2026-11-13 更新：这里确认的是当时已保存候选的语义失败方式，不是“任何 effort 或流程都无法解决”的证明。之后 v2 写回、paths、parameter 三轮真实开发实验仍各为目标 0/3，卡片及协议已经正确交付。target 中 `rewrite(Abs)` 本来就存在，候选也已使用相关恒等式，因此不能把“缺 API”或“writer 没写出可迁移内容”当成唯一已确认原因。后续记忆实验结果见 `2026-11-13-memory-writeback-v2-design.zh.md`；这些结果均属已披露目标的开发证据。

## 结论

不是 harness、Python 环境、CLI、effort 或评测链路问题。Codex 的补丁**语义上不满足隐藏测试**：

- 隐藏 fail_to_pass `test_issue_19484` 有 4 条断言。第 1 条是题面原例
  `simplify(sign(x)*Abs(x)) == x`；另外 3 条是 sign(a) 与 Abs(a) 分处于**未展开乘积的不同因子**里，例如
  `simplify(Abs(x + x**3)*(x + sign(x + x**3))) == x**3 + x*Abs(x**3 + x) + x`。
  测试里的 `x` 是 `sympy.abc.x`（复数符号，不是 real）。题面只给了第 1 种情况。
- Codex 89 个候选里有 86 个改 `simplify/simplify.py`，3 个改 `radsimp.py`，都是在 `simplify()` 里对字面上的 `Abs(a)*sign(a)`
  做 subs/replace。这种改法通过题面原例（88/89），但另外 3 条断言全部失败（0/89）。
- Claude 39 个候选里有 36 个改 `core/mul.py`，即在 `Mul` 自动求值层把 `sign(a)*Abs(a)` 合并为 `a`。
  `simplify()` 展开乘积后，这条规则在任何位置都会触发，所以 4 条全过（37/39）。
- Codex 自写的公开检查（例如 `.aml-public-contract-checker.py`）只用了 real 符号和直接乘积，结构上测不到这种差别，
  所以出现了“自检全绿、正式测试失败”。

## 独立复现

`hidden-assertion-probe.py` 按隐藏测试的 4 条断言逐一求值，对仓库中全部 128 个已保存候选在 Python 3.10 下运行
（官方评测器是 3.9.21）：

| agent | 候选数 | 4 条全过 | 仅题面原例通过 |
|---|---:|---:|---:|
| Codex（全部模型/effort/流程） | 89 | 0 | 88 |
| Claude Sonnet 5 | 39 | 37 | 38 |

逐条结果与已封存的正式评测结论一致，包括 Claude low 原流程确认第 3 次那 1 次失败。
因此正式评测链路是对的，此前怀疑的 Python 3.9/3.11 差异不是原因。

## 参考解

`private/reference_solutions/rel-19484` 在 `simplify()` 的 Piecewise 处理之前加入 `expr.rewrite(Abs)`，
同时修改 `piecewise.py`，允许 2 个分支的 Piecewise 在 Eq 条件下合并。
只加 rewrite 会得到 Piecewise，3 条断言仍然失败（本次已离线验证）。
隐藏测试实际上固定了一个特定的输出形式，题面对此描述不足。

## 对研究的含义

1. 当时已测的 effort、模型和通用自检流程没有改变这个失败模式；这不足以排除未来流程或实现获得改善。
2. 这道题天然适合作为记忆迁移的 target：位置 2 的 `exp-19487`（sign 改写为 Abs）是相关经历。
3. 任何为让 Codex 通过而设计的流程，都是在知道隐藏测试后设计的，必须在其他任务上验证，不能只用这道题证明收益。
4. `hidden-assertion-probe.py` 不需要 Docker 也能在约 10 秒内判定一个候选，可以作为开发期的廉价信号。
   正式结论仍以正式评测为准。
