# Personal Coding Memory

从 Agent Memory Lab 根目录调用 `python -m tools.personal_memory`。同一个本地数据库可以服务多个仓库。仓库使用调用方明确提供的稳定 ID，最好使用包含组织名的仓库标识。

## 写回

用 `remember --record record.json` 存一条记忆。重试相同记录返回相同 ID。`scope` 决定在哪些任务里可以召回。

| 记忆 kind | scope | 来源 source.kind |
|---|---|---|
| `preference` | `personal` | `user`，用户明确表达过的偏好 |
| `convention` | `repository` | `repository` 文档或 `task` 的已验证经验 |
| `lesson` | `repository` 或 `transferable` | `task`，已通过目标和回归检查的源任务 |

```json
{
  "kind": "lesson",
  "scope": "transferable",
  "rule": "Token recognition and downstream interpretation must agree on case variants.",
  "applies_when": "A parser accepts case variants and a later stage reads the same token.",
  "avoid_when": "The format specifies case-sensitive tokens.",
  "verification": "Test the same token in both supported cases end to end.",
  "concepts": ["parser", "token", "case variants"],
  "source": {
    "kind": "task",
    "reference": "case-variants-regression",
    "evidence": "Mixed-case input passed the recognizer and reached a case-sensitive dispatch.",
    "repository": "example/source-project",
    "revision": "source-revision",
    "task_id": "fix-case-variants",
    "target_passed": true,
    "regression_passed": true
  }
}
```

`user` 来源填写 `kind`、`reference`、`evidence`。`repository` 来源另填 `repository` 和 `revision`。通用写回接口校验调用方提交的来源和结果声明。要接入已有 v2 卡，用 `import-v2 --card card.json --repository owner/repo`，入口校验原始卡片内容摘要，保留源任务、源码版本、触发条件和例外。默认只在来源仓库召回，明确设置 `--scope transferable` 后才纳入跨仓库候选。

## 检索与送达

1. 把当前任务写成 `context.json`，包含 `repository`、`task_id`、`revision`、`objective` 和 `evidence` 数组。每段证据填 `evidence_id`、`kind`、`reference` 和 `text`，类型支持 `code`、`documentation` 和 `tool_output`。题面正文可以用保留 ID `task` 引用。
2. `candidates` 先按范围筛选，再按词项重合排列。把输出交给独立的适用性判断角色。让它结合 `applies_when` 和 `avoid_when`，说清卡片规则能帮助做哪个当前判断。证据不足时用 `uncertain`。
3. 判断角色原样返回 `request_sha256` 和 `decisions` 数组。每条填写 `memory_id`、`verdict`（`applicable`、`not_applicable` 或 `uncertain`）、`reason`、`action` 和 `evidence`。`action` 用一句话写具体检查，或填 `null`。证据项填 `evidence_id` 和可在原文中逐字找到的 `quote`。跨仓库技术经验需要引用当前代码。
4. `retrieve` 校验任务、候选集合和引用，再输出 `selected`。把这个数组交给实现角色。默认最多送一张，缺少通过的判断时输出空数组。判断角色的理由和操作建议记在单独的审计文件里。独立判断角色负责语义判断，工具核对引用是否出现在所提交的上下文里。

```sh
python -m tools.personal_memory --store PATH_TO_MEMORY.sqlite remember --record record.json
python -m tools.personal_memory --store PATH_TO_MEMORY.sqlite candidates --context context.json > judge-input.json
python -m tools.personal_memory --store PATH_TO_MEMORY.sqlite retrieve --context context.json \
  --assessments judgments.json --audit audit.json
```

适用性判断可以接本地模型、独立的 agent 会话或人工审核。控制组复用同一份历史卡和上下文时，调用方只将 `selected` 交给解题角色。目标测试的收益在正式配对中单独测量。

## 用 RSI 校准召回顺序

`recall_rsi` 尝试通用排序因素，包括优先匹配明确提到的前序任务、优先匹配适用条件，以及降低各卡共有词项的权重。每轮只变一个设置，用开发组比较，再把选出的规则交给独立仓库组验证。输出 `report.json` 和可加载的 `policy.json`。

```sh
python -m tools.personal_memory.recall_rsi --sealed-replay --rounds 10 --output recall-calibration
```

也可以用 `--suite suite.json` 提供本地标注数据。最外层包含 `development` 和 `validation` 两个数组，两组仓库不能重叠。每个样本包括 `context`（与 `candidates` 相同）、`records`（卡片原文）、`applicable`（明确适用的卡 ID）和 `inapplicable`（已确认不适用的卡 ID）。未标注的卡保持未知。报告统计首位命中率、候选窗口覆盖率、平均倒数排名和已知不适用卡排首位的次数。

要试用导出的策略，`candidates` 和 `retrieve` 都带同一个 `--recall-policy recall-calibration/policy.json`。策略只影响候选顺序，每张卡仍需通过适用性判断和引用核验。离线校准测的是能否找到已确认适用的卡，修复后的 T 需要实跑。

## 让 RSI 提出送卡数量的改动

RSI 从当前上限出发，自动提出多送一张或少送一张的候选规则。排序、题面、卡库和适用性判断在对照两侧相同。只有对照两侧选出的卡确实不同，报告才会把该题列入可做 T 对照的样本。增加上限时，排在前面的卡保留，新增卡也必须通过适用性判断和引用核验。

为一条已审查的检索生成候选方案时，给 `retrieve` 加 `--delivery-proposals proposals.json`。普通输出仍按当前 `--limit` 送卡，建议写入独立文件。批量 `recall_rsi` 的 `--delivery-limit` 表示当前上限，`report.json` 中的 `delivery_search` 列出候选上限和各题的新旧卡 ID。自定义样本可附 `delivery_assessment`，使用与 `retrieve --assessments` 相同的格式，并与当前任务及候选集合的摘要匹配。没有匹配的判断时，报告会标明还需适用性证据，召回排序的标签不会替代送达判断。

报告只生成待验证的候选规则。是否采纳由真实配对中修复后的目标测试 T 决定，回归测试 R 单独记录。

## 从漏选诊断提出改动

`recall_rsi` 的 `diagnosis.rows` 对每张已标注的相关卡记录候选名次和实际的检索审核状态。候选窗口没召回时，检查召回规则。候选已召回但缺审核或审核有冲突时，要求对当前请求补做判断。只有已通过审核的卡被上限挡住时，才把提高上限列为下一步。已经选出卡时，下一步是核对模型收到的内容，再测 T。

封存回放会核对历史送达。自定义样本可用 `historical_delivery` 提供同一任务已验证送达的卡 ID。若历史漏送过一张明确引用的前题卡，而且现行候选也没有把它排首位，RSI 会在 `diagnosis.reference_replay` 单独回放「优先精确前题引用」。它是对已知漏选的诊断，报告记录新候选请求摘要和实际名次变化。新请求需要自己的适用性审核，回放结果不能代替 T 或自动启用这条候选策略。

## 覆盖写回、召回和适用性的 RSI

`mechanism_rsi` 提供可恢复的本地候选循环。每轮只改变一项规则，先保存理由和预测，再测开发数据。搜索范围包括明确前题引用、适用条件、少见术语权重、严格迁移契约；有明确窗口漏召回或数量拦截证据时，也会提出相应上限改动。新维度需要在 `propose` 和 `MechanismPolicy` 中明确实现。当前内置搜索属于有限规则空间，不会自行改写任意源代码。

写回先由 `lifecycle.diagnose_writeback` 定位到源任务评分、捕获、准入或持久化阶段。前题 T 未过与达到写卡条件后捕获失败分别记录。仅凭卡文件不存在不能判定写卡故障。成功卡仍沿用原来的源任务 T/R 和清理条件；失败假设留在外层研究记录。

严格迁移契约要求每个判断增加 `transfer`。其中 `rule_quote` 必须逐字来自原卡，`scope` 和 `exclusion` 分别说明适用条件与排除条件，`coverage` 区分 `direct`、`supporting`、`adjacent`，`mechanism` 解释原规则支持当前哪个动作。范围或排除条件不明以及仅主题相邻时弃权；直接适用优先于辅助检查。工具验证结构和引文，语义是否成立仍依赖评审质量。传给解题者的只有原卡。

新契约使用不同请求摘要。旧评审不能冒充新契约的判断。批量回放将召回相关性 `verdict` 与送达适用性 `delivery_verdict` 分开，辅助线索和评审分歧可保留未知。缺评审或引文无效不能算作误选减少。

准备只含当前公开题面和原卡的评审输入，然后接入独立评审者。原卡保留来源的通过记录，输入不含后题成绩及校准标签；超过 32 张的卡库会分页输出。

```sh
.venv/bin/python -B -m tools.personal_memory.mechanism_rsi \
  --calibration --prepare-reviews review-input.json

# 独立评审者返回 review-result.json 后启动本地循环。
.venv/bin/python -B -m tools.personal_memory.mechanism_rsi \
  --calibration --reviews review-result.json --rounds 10 --state rsi-state
```

`--suite` 可替代 `--calibration`，接入其他仓库的数据。开发组和校准组的仓库不重叠。`--writeback-audit` 可以携带由生命周期诊断产生的来源审计。每轮记录在 SQLite 账本中，导出 `report.zh.md`、`report.json`、`candidate-policy.json` 与 `production-policy.json`。输入、实现版本和轮数上限被固定；重复相同命令会继续未完成的本地回放，不重复新增旧轮。没有新证据支持的候选时提前停止，因此 10 是上限。

试用某份明确选择的机制策略时，两步都传同一文件。

```sh
.venv/bin/python -B -m tools.personal_memory --store memory.sqlite3 candidates \
  --context context.json --mechanism-policy rsi-state/candidate-policy.json
.venv/bin/python -B -m tools.personal_memory --store memory.sqlite3 retrieve \
  --context context.json --mechanism-policy rsi-state/candidate-policy.json \
  --assessments fresh-judgment.json --audit delivery-audit.json
```

正式配对的边界在 `mechanism_confirmation.make_request/decide`。执行适配器须核验相同任务、代码、模型、预算、来源卡库，以及两角色实际收到的卡包、真实退出和独立清理回执。没有回执核验函数时始终待验证；卡包相同不算记忆对照。配对 T 完整且至少一对增益、零反转才建议采纳；T 未知不升，额度停止即停止判断。R 仅统计，不影响该建议。源卡准入所需的 R 与后题规则采纳指标是两个不同用途。

本地搜索不启动模型、Docker 或旧基准，也不自动替换生产策略。已有案例属于回顾性校准，不能称为新的盲测或正式 T 收益。

## 真实 Codex RSI 后端

`mechanism_native` 将通用规则接入现有真实仓库检出、Codex 实现/复核、独立正式 T/R 评分和逐臂回执核验。新实验使用独占输出目录，先核验前题原卡的真实写回、先后顺序和来源清理，再重新测试后题未修复版的 T。历史后题模型成绩不用于挑题、评分或代替新控制组。

```sh
.venv/bin/python -B -m tools.personal_memory.mechanism_native prepare \
  --output artifacts/memory-rule-search/NEW_CAMPAIGN/prepare-001
.venv/bin/python -B -m tools.personal_memory.mechanism_native run \
  --plan artifacts/memory-rule-search/NEW_CAMPAIGN/prepare-001/plan.json \
  --plan-sha256 ACTUAL_PLAN_SHA256 \
  --output artifacts/memory-rule-search/NEW_CAMPAIGN/execution-001
```

新实验目录先放置对应用户实际授权的 `authorization.json`。默认最多 10 个候选提案，逐提案记录是否真正启动编码；没有可执行新候选时提前停止。启动会占用共享 Codex 执行锁；任何已确认额度停止产生粘性记录并终止后续调用。中断或基础设施异常保持现场，不恢复旧执行目录或重新运行已登记的模型单元。

每轮先完成并封存全部选卡，再执行三个逻辑组：NONE、现行规则、候选规则。同轮完全相同的原卡包只执行一次，共享真实运行身份；各轮重新运行模型。候选与 NONE 测记忆卡效果；候选与现行规则的实际不同卡包才用于决定是否采纳规则。卡包相同时不宣称规则改进。每个不同输入都从同一公开起点重新检出，两个模型角色共享 900 秒，正式评分留在本机。评审者只判断适用性，交给解题者的内容只有原卡。

默认四题来自 Xarray、Sphinx、Pylint、Astropy 的公开前后题联系，各自保留完整的更早同仓库卡库。它们曾被研究侧检查，且可在多轮中重复使用，因此结果仅描述本次任务组，不构成盲测泛化证明。旧检出/评分链在本机验证隐藏资产，求解输入不含其正文。独立回执核对卡包和完整 stdin 摘要、真实角色完成、候选代码、正式 T/R 及精确已登记容器清理；不将送达等同于模型语义使用。父控制器真实 OS wait 和精确资源复核由外层观察者最后完成。

每轮的 `proposal.json`、`plan.json`、选卡审计、实际执行目录和 `closed.json` 保留规则、预测、原卡身份及 T/R。`progress.json` 仅用于固定字段监测。未完成或额度停止不写成 T 失败；R 从不参与规则采纳。循环中的 incumbent 是研究用候选，正式采用仍要等外层退出与闭合核验。
