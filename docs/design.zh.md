# Agent Memory Lab 设计方案 v4

v2 的重点不是增加更多架构术语，而是让名称直接说明用途。本文统一替换了
`world / domain / port / adapter / arm / trial / gold` 等不容易直觉理解的名称，
并在目录下面写清楚每个 module 的上游、职责、下游和存在理由。

v3 冻结 MemoryMechanism 的 setup-only 模型：每个 CodingTask 开始时，机制生成一份该 CodingTask
专属且不可变的 `MemorySetupPlan`，随后把它 materialize 到当前 workspace；这个 CodingTask
的所有 Attempts 共用已准备好的 setup，不重新调用机制，也不动态询问机制应当注入
什么。实际行为由事先安装的 instructions、workspace assets、skills、tools、hooks 或
其他 contributions 驱动。ExperimentPlan 的所有 runs 封存后，再由离线
`MemoryAudit` 检查越界与泄漏。

v4 把实验平台和被它运行的 benchmark 分开命名：`Agent Memory Lab` 是组装机制、运行
受控实验、隔离执行、评估和记录证据的平台；`Coding Agent Memory Continuity Benchmark`
是平台可以运行的一套标准化 benchmark。Benchmark 内部再分为版本化的
`BenchmarkSuite`、完整的 `RepositoryScenario` 和有序的 `CodingTask`。

Agent 生命周期以 CodingTask 为单位：一个 CodingTask 创建一个 `CodingTaskSession`，该 CodingTask 的所有
Attempts 都在同一个 session 中继续；CodingTask 结束后销毁 session，下一个 CodingTask 使用全新
session。这样 session history 只帮助当前 CodingTask；跨 CodingTask 只允许 RepositoryScenario 明确声明的
candidate-code policy 与 MemoryState，主 memory 实验应优先 reset candidate code。

## 目标

Agent Memory Lab 用来设计并运行可复现的实验，测量外部记忆机制对 coding agent
跨任务表现的影响。它可以制作和运行 benchmarks，但平台本身不是 benchmark。

- 被测对象：MemoryMechanism（none、seeded-readonly、AI Wiki，以及后续经验证的
  Chat2Skill adapter 等）。
- 做题者：CodingAgent（Claude Code、Codex）。
- 标准 benchmark：Coding Agent Memory Continuity Benchmark。
- 测试场景：RepositoryScenario（一个 repo、有序 CodingTasks、隐藏测试和参考答案）。
- 执行方式：ExecutionEnvironment（本地开发模式或 Docker 正式模式）。

## 命名原则

名称应让第一次看到代码的人不阅读架构教材也能猜到用途。架构概念可以写在
文档里，但不强迫目录名使用 `domain`、`port`、`adapter` 等术语。

| 旧名称 | 新名称 | 原因 |
|---|---|---|
| `membench2` | `Agent Memory Lab` | 平台负责完整实验生命周期，不是一套 benchmark |
| `GoldAgent` | `ReferenceSolutionAgent` | 明确表示它应用已知正确答案，只用于诊断 benchmark |
| `World` / `BenchmarkCase` | `RepositoryScenario` | 它是一个 repo 随有序 CodingTasks 演进的完整场景 |
| `Task` | `CodingTask` | 明确表示这是 scenario 中的一道 coding problem，不是通用工作项 |
| `TaskAgentSession` | `CodingTaskSession` | 明确 session 的生命周期属于一道 CodingTask |
| `domain/` | `models/` | 这里放 typed data models，不是常量，也不是业务实现 |
| `ports/` | `interfaces/` | 直接说明这里定义调用契约，不放具体实现 |
| `adapters/` | `implementations/` | 直接说明这里放 Claude、Codex、Docker 等具体实现 |
| `RuntimeBackend` | `ExecutionEnvironment` | 明确表示“命令在哪里、以什么隔离等级执行” |
| `ArtifactStore` | `RunRecorder` / `run_records/` | 明确表示保存每次运行的证据，而不是泛指构建产物 |
| `Arm` | `Variant` | 表示一个实验配置变体，例如 none 与 seeded-readonly |
| `Trial` | `BenchmarkRun` | 表示某个 Variant 的一次完全独立运行 |
| `runner/` | `experiment_orchestrator/` | 明确表示它协调 Experiment 与 BenchmarkRun 生命周期 |
| `world_builders/` / `case_builders/` | `scenario_builders/` | 表示它们负责制作 RepositoryScenario |
| `spikes/` | `feasibility_checks/` | 表示这些代码只验证技术可行性，不进入正式运行 |

各 surface 使用固定形式，不自行缩写：

| Surface | Canonical name |
|---|---|
| 产品展示名 | `Agent Memory Lab` |
| repo / distribution | `agent-memory-lab` |
| Python import package | `agent_memory_lab` |
| CLI command | `memorylab` |
| benchmark 展示名 | `Coding Agent Memory Continuity Benchmark` |
| benchmark id / directory | `coding_agent_memory_continuity` |
| 第一套 suite id | `core-v1` |

## 核心术语

### Benchmark、BenchmarkSuite、RepositoryScenario、CodingTask

命名层级固定为：

```text
Agent Memory Lab
└── Coding Agent Memory Continuity Benchmark
    └── BenchmarkSuite: core-v1
        └── RepositoryScenario: flask-extension-sequence
            ├── CodingTask: add-cache
            ├── CodingTask: add-invalidation
            └── CodingTask: fix-concurrency
```

- `Coding Agent Memory Continuity Benchmark`：对外命名的评估协议，测试 memory 是否能在
  连续 coding work 中被保留、检索、更新并正确使用。
- `BenchmarkSuite`：不可变、版本化的 RepositoryScenario id/content-hash references，
  加上一份 scoring 和 protocol manifest；例如 `core-v1`。
- `RepositoryScenario`：一个 repo 随一系列有序 CodingTasks 演进的完整测试情境。
- `CodingTask`：RepositoryScenario 中的一道具体代码修改要求。

RepositoryScenario 至少包含：

一个完整考场，不只是被测 repo。它至少包含：

```text
repository source/base commit
+ ordered CodingTasks
+ private evaluators/hidden tests
+ facts and relationships
+ reference solutions
+ code reset/carry policy
= RepositoryScenario
```

### ExperimentPlan、Variant、BenchmarkRun

例如在 `core-v1` 的 Flask scenario 上比较 `none` 和 `seeded-readonly`，各运行三次：

```text
ExperimentPlan
└── BenchmarkSuite: core-v1
    └── RepositoryScenario: flask-extension-sequence
        ├── Variant: none
        │   ├── BenchmarkRun: none-run-001
        │   ├── BenchmarkRun: none-run-002
        │   └── BenchmarkRun: none-run-003
        └── Variant: seeded-readonly
            ├── BenchmarkRun: seeded-run-001
            ├── BenchmarkRun: seeded-run-002
            └── BenchmarkRun: seeded-run-003
```

- `ExperimentPlan`：必须 pin 一个 BenchmarkSuite；可以选择该 suite 的明确 scenario subset，
  并声明准备比较什么、每个配置运行几次。
- `Variant`：一组固定配置，通常只改变 memory mechanism。
- `BenchmarkRun`：一个 Variant × 一个 RepositoryScenario × 一次 repetition 的独立执行；
  拥有自己的 workspace 和 memory。
- `CodingTaskSession`：CodingAgent 为一道 CodingTask 建立的连续会话；只在该 CodingTask 内存活。
- `Attempt`：一道 CodingTask 的一次完整“Agent 工作 → 私有评估 → 可选公开反馈”循环；其中只有
  Agent 工作阶段通过该 CodingTask 的 CodingTaskSession 执行。

Attempt 是评估、预算和证据记录的边界，不是新的 Agent session、进程或 container 的边界。

Variant 只是配置，不能拥有可变状态。BenchmarkSuite 只负责展开与聚合，不拥有运行状态；
不同 BenchmarkRun 之间绝不共享 workspace、memory、feedback 或 credential state，
MemoryState 也不跨 RepositoryScenario。

## 可替换 interfaces 与 implementations

`interface` 的意思是“调用者和实现之间的承诺”。它只说明输入、输出、错误和
不变量，不包含 `claude` 命令、Docker 参数或 pytest 实现。

例如：

```python
# interfaces/coding_agent.py：只定义承诺
class CodingAgent(ABC):
    def start_coding_task_session(self, request: StartCodingTaskSessionRequest) -> CodingTaskSession: ...

class CodingTaskSession(ABC):
    def run_agent_phase(
        self,
        request: AgentPhaseRequest,
        transport: AgentProcessTransport,
    ) -> AgentPhaseResult: ...

    def finalize(
        self,
        request: FinalizeCodingTaskSessionRequest,
        transport: AgentProcessTransport,
    ) -> CodingTaskSessionSummary: ...

# implementations/agents/claude_code.py：履行承诺
class ClaudeCodeAgent(CodingAgent):
    def start_coding_task_session(self, request) -> CodingTaskSession:
        # 返回新的逻辑 session；首次 agent phase 创建 provider session，后续 phase 只恢复它
        ...
```

每个 Attempt 只调用一次 `run_agent_phase()`：第一次接收 initial CodingTask input；失败后的
下一次调用接收通过 FeedbackLeakGuard 的 PublicFeedback 和新的 Attempt budget。它只负责
Agent 工作阶段，不运行 evaluator，也不生成 PublicFeedback。Claude/Codex implementation
可以使用长驻进程，也可以在同一 CodingTask container 内用稳定 session id 恢复 CLI；这是
implementation detail，但 contract 必须证明上下文确实连续。下一 CodingTask 调用
`start_coding_task_session()` 时必须返回全新的逻辑 session；它的第一次 Agent phase 必须创建新的
provider session，绝不能恢复上一 CodingTask。

`finalize()` 不是新的 Attempt，也不能再让 Agent 修改 candidate code。orchestrator 在 CodingTask
终止路径调用它一次，用于关闭逻辑 session、触发允许的本地收尾行为并返回最终 session
summary。第一版 finalize 严格禁止模型调用与外部网络，只能终止 provider process、解析剩余
events，并 flush 已声明的本地 memory state；未来若需要 model-assisted finalization，必须
新增独立限额、单独计费的 typed grant，不能复用 AttemptGrant。

调用者只依赖 `CodingAgent`，因此切换 Claude Code、Codex 或诊断用的
ReferenceSolutionAgent 时，不需要修改 execute_run。

| Interface | 具体 implementations |
|---|---|
| CodingAgent | claude_code / codex / reference_solution（diagnostic only） |
| MemoryMechanism | none / seeded_readonly；后续 AI Wiki / 经验证的 Chat2Skill adapter |
| ExecutionEnvironment | local / docker |
| Evaluator | pytest / swebench |
| FeedbackProjector | sanitized_failure_feedback；后续可增加其他公开策略 |

## 目录

```text
agent-memory-lab/
├── src/agent_memory_lab/
│   ├── models/                       # typed data structures；零 I/O
│   ├── interfaces/                   # 调用契约；不放具体实现
│   │   ├── coding_agent.py
│   │   ├── memory_mechanism.py
│   │   ├── execution_environment.py
│   │   ├── evaluator.py
│   │   └── feedback_projector.py
│   ├── experiment_orchestrator/
│   │   ├── execute_experiment.py     # 展开 suites/scenarios/variants/repetitions
│   │   └── execute_run.py            # 一次 BenchmarkRun 的生命周期控制器
│   ├── benchmark_suite/              # suite manifest loader + validator
│   ├── repository_scenario/          # scenario loader + validator
│   ├── memory/
│   │   ├── registry.py               # mechanism id -> factory；只负责选择
│   │   ├── setup_manager.py          # 每个 CodingTask build + materialize 一次
│   │   ├── setup_plan.py             # per-CodingTask 不可变 MemorySetupPlan
│   │   ├── integration_points.py     # 可扩展的机制嵌入面
│   │   ├── contributions.py          # provider-neutral setup contributions
│   │   ├── contribution_appliers.py  # 每类 contribution 的安装策略
│   │   ├── state_observer.py         # snapshot/diff/read/write attribution
│   │   └── audit.py                  # ExperimentPlan 全部 runs 后的 memory/leak audit
│   ├── implementations/
│   │   ├── agents/
│   │   │   ├── claude_code/          # coding-task session/resume/parser/instruction+hook renderers
│   │   │   ├── codex/                # coding-task session/resume/parser/instruction+hook renderers
│   │   │   └── reference_solution.py
│   │   ├── memory_mechanisms/
│   │   │   ├── none.py
│   │   │   ├── seeded_readonly.py
│   │   │   └── ai_wiki.py
│   │   ├── execution/                # local / docker
│   │   └── evaluators/               # pytest / swebench
│   ├── workspace/                    # 候选代码状态、reset、patch、checkpoint
│   ├── feedback/                     # private evaluation -> public feedback
│   ├── authentication/               # per-CodingTask 最小认证 + Attempt grants
│   ├── model_gateway/                # Docker agent 唯一允许的模型网络出口
│   ├── run_records/                  # transcripts、patches、results、manifest
│   ├── metrics/                      # 从 run records 计算指标
│   ├── reports/                      # 把指标渲染成 Markdown/JSON/HTML
│   └── cli/
│       ├── main.py                   # 解析命令行
│       └── build_application.py      # 选择并组装具体 implementations
├── benchmarks/
│   └── coding_agent_memory_continuity/
│       ├── repository_scenarios/     # benchmark-level immutable scenario store
│       └── suites/
│           └── core-v1/
│               └── suite.yaml        # versioned ids + content hashes + scoring protocol
├── experiment_plans/                 # 要比较的 variants 与重复次数
├── tools/
│   ├── scenario_builders/             # 离线制作 RepositoryScenario
│   └── feasibility_checks/           # OAuth、gateway、hook、session extraction 等验证
└── tests/                             # unit / interface contract / integration / smoke
```

## 目录逐项说明

### `src/agent_memory_lab/models/`

- **上游**：interfaces、experiment_orchestrator 和所有 implementations 都会引用。
- **负责**：保存不可变 typed data structures，例如 `ExperimentPlan`、`Variant`、
  `BenchmarkRunId`、`AttemptResult`、events 和 typed errors。
- **下游**：无；不读文件、不运行 Docker、不调用网络。
- **为什么需要**：让所有 module 对字段含义达成一致，避免跨层传裸 `dict`。

这里不是 constants。真正的固定字面值若存在，应放进明确命名的 enum 或
`constants.py`；`models/` 保存的是有结构、有语义的数据。

### `src/agent_memory_lab/interfaces/`

- **上游**：experiment_orchestrator 调用这些 interfaces；implementations 实现它们。
- **负责**：定义输入、输出、错误类型、调用顺序和安全不变量。
- **下游**：只依赖 models。
- **为什么需要**：让高层流程不依赖 Claude、Codex、Docker 或 pytest 的细节。

这里不允许出现 `subprocess.run(["claude", ...])`、`docker run` 或 pytest 命令；
这些属于 implementations。

### `src/agent_memory_lab/experiment_orchestrator/`

- **上游**：cli 或 integration tests。
- **负责**：决定实验和单次运行的执行顺序。
- **下游**：interfaces、benchmark_suite、repository_scenario、memory、workspace、feedback
  和 run_records。
- **为什么需要**：生命周期顺序本身是 benchmark protocol，不能散落在各实现中。

`execute_experiment.py`：

```text
读取 ExperimentPlan
→ resolve 并验证指定的 BenchmarkSuite version
→ 选择 suite 内的 RepositoryScenarios（完整 suite 或明确标记的 subset）
→ 展开 RepositoryScenarios × Variants × repetitions
→ 为每个组合创建独立 BenchmarkRun
→ 可选地随机化执行顺序
→ 调用 execute_run
→ 等所有 runs 封存后运行 MemoryAudit
→ 汇总 run IDs 与 audit verdicts
```

`execute_run.py`：

加载一个 RepositoryScenario，并严格执行下文“一次 BenchmarkRun 的生命周期”这一份
canonical state machine。这里不维护第二份步骤清单，避免安全顺序、finalization 或
evidence 规则发生漂移。

`execute_run` 只在每个 CodingTask setup 阶段调用 `MemorySetupManager`。Attempt 期间可能触发
Claude/Codex 原生 hooks，但那是 CodingTask 开始前已经安装好的 runtime behavior，不是
orchestrator 再次调用 MemoryMechanism。

同一 CodingTask 的 Agent session history 是允许的短期状态；它必须在下一 CodingTask 前销毁，不能
成为未经声明的跨 CodingTask memory carrier。candidate code 是否跨 CodingTask 则完全由
RepositoryScenario policy 决定，并记录在 manifest。

一个 BenchmarkRun 只属于一个 RepositoryScenario；完成后销毁其 workspace、MemoryState
和 credentials。BenchmarkSuite 只展开 runs 与聚合分数，不允许成为跨 scenario 的隐式
memory carrier。运行 scenario subset 时，报告必须标记为 subset，不能冒充完整 suite score。

### `src/agent_memory_lab/memory/`

- **上游**：execute_run 在每个 CodingTask 开始时调用；execute_experiment 在所有 runs 封存后
  调用 audit。
- **负责**：让一个 MemoryMechanism 为当前 CodingTask 生成不可变 `MemorySetupPlan`，在该 CodingTask 的
  workspace 中安装 provider-neutral contributions，观察声明过的 memory state，并在
  ExperimentPlan 的所有 runs 封存后审计泄漏和越界。
- **下游**：MemoryMechanism interface、WorkspaceManager、agent renderers、
  ExecutionEnvironment 和 RunRecorder。
- **为什么需要**：让生命周期不需要理解 AI Wiki、skills 或具体 hook 文件，同时确保
  所有机制使用同一条 setup、记录和审计路径。

这个 module 不拥有具体 memory 策略。capture、store、retrieve、writeback 和 maintenance
仍然由具体 MemoryMechanism 定义；它只负责安装和记录机制已经声明的方案。
`registry.py` 只把 mechanism id 解析成 factory；它不 materialize files，也不管理
BenchmarkRun state。选择和安装保持两个职责。
`MemorySetupManager` 只协调并选择 contribution applier；真正改写 canonical workspace 的
唯一所有者仍是 WorkspaceManager，agent-specific rendering 仍由对应 CodingAgent 实现。

### `src/agent_memory_lab/implementations/`

- **上游**：只有 `cli/build_application.py` 和 implementation contract tests 直接选择它们。
- **负责**：提供 interfaces 的具体可运行代码。
- **下游**：CLI tools、Docker Engine、filesystem、provider-specific JSON parsers。
- **为什么需要**：把经常变化的外部工具细节留在局部，不污染 experiment_orchestrator。

子目录：

- `agents/`：Claude Code、Codex 和 ReferenceSolutionAgent。
- `memory_mechanisms/`：none、seeded-readonly、AI Wiki 等完整机制定义；每个实现只负责
  生成 `MemorySetupPlan`，不直接掌握 BenchmarkRun 的执行顺序。
- `execution/`：LocalExecutionEnvironment 与 DockerExecutionEnvironment。
- `evaluators/`：PytestEvaluator 与 SWEBenchEvaluator。

### `src/agent_memory_lab/benchmark_suite/`

- **上游**：execute_experiment、`validate-suite` CLI 和 suite contract tests。
- **负责**：加载并验证不可变的 BenchmarkSuite manifest、scenario membership、版本和
  scoring/protocol metadata。
- **下游**：repository_scenario loader 和 models。
- **为什么需要**：让公开 benchmark 的成员与评分协议可以被 hash、版本化和复现，避免
  experiment plan 临时拼目录后仍声称得到官方 suite score。

它不执行 CodingTask，也不拥有运行状态；只把一个 suite 展开为明确的
RepositoryScenario references。

### `src/agent_memory_lab/repository_scenario/`

- **上游**：benchmark_suite、execute_run、`validate-scenario` CLI 和 scenario builder tests。
- **负责**：根据 suite manifest 中的 id/hash，从 benchmark-level
  `repository_scenarios/<id>/` 加载并预先校验 RepositoryScenario。
- **下游**：filesystem 和 models。
- **为什么需要**：确保 repo source、CodingTask specs、hidden evaluators、reference solutions、
  reset policy 在花钱运行 agent 之前已经完整且一致。

它不保存可写代码；可写副本属于 workspace。

### `src/agent_memory_lab/workspace/`

- **上游**：execute_run。
- **负责**：管理一个 BenchmarkRun 的 canonical candidate code state。
- **下游**：RepositoryScenario、git 和 ExecutionEnvironment。
- **为什么需要**：把“代码现在应该是什么状态”与“代码在哪里执行”分开。

职责包括 materialize、CodingTask reset/continue、安装 per-CodingTask memory overlay、冻结
evaluator submission、计算 patch、protected-file guard 和 checkpoint。Evaluator 使用
私有副本，不能把 hidden tests 注入 canonical workspace。

### `src/agent_memory_lab/feedback/`

- **上游**：Evaluator 产出的 `PrivateEvaluationResult`。
- **负责**：projection、sanitization 和实时 `FeedbackLeakGuard`。
- **下游**：输出 `PublicFeedback` 给下一次 Attempt。
- **为什么需要**：这是 private hidden-test information 唯一允许变成 agent-visible
  information 的位置。

```text
PrivateEvaluationResult
→ FeedbackProjector
→ sanitize + FeedbackLeakGuard
→ PublicFeedback
```

`FeedbackLeakGuard` 必须在 PublicFeedback 交给下一 Attempt 前通过；它保护 private-to-public
seam。它不同于所有 runs 结束后才执行的 MemoryAudit，也不属于 contribution-phase 检查。

### `src/agent_memory_lab/authentication/`

- **上游**：DockerExecutionEnvironment 在创建 CodingTaskEnvironment 前调用。
- **负责**：为一个 CodingTaskSession 生成最小、独立、可销毁的 credential material。
- **下游**：CodingTask container 的 tmpfs credential directory；gateway 另外按 Attempt 划分
  budget、usage 和 rate-limit records。
- **为什么需要**：防止 agent implementations 各自复制整个 `~/.claude` 或 `~/.codex`。

禁止把真实 credential 放进 image、workspace、run records 或长期 volume；是否需要
公开的 Authentication interface，在 container authentication feasibility checks 后决定；
在证据出现前不预先把它放进 `interfaces/`。per-CodingTask
credential 在 CodingTask 结束时与 CodingTaskSession 一起销毁，绝不带到下一 CodingTask。

### `src/agent_memory_lab/model_gateway/`

- **上游**：Docker agent container。
- **负责**：作为 agent 唯一允许访问的模型网络出口，限制目标、预算和速率，并记录
  429/latency 等运行 metadata。
- **下游**：Anthropic/OpenAI endpoint。
- **为什么需要**：agent CLI 和它启动的 shell 共享网络；没有 gateway 就无法同时允许
  模型调用并阻止 curl、pip、npm 访问一般 Internet。

OAuth forwarding gateway 是当前待验证方案，不视为不可逆的最终结论。

### `src/agent_memory_lab/run_records/`

- **上游**：execute_run、ExecutionEnvironment、Evaluator、WorkspaceManager、
  MemoryStateObserver 和 UsageLedger。
- **负责**：原子记录 transcripts、normalized events、workspace patches、private results、
  public feedback、memory diffs、usage 和 manifest。
- **下游**：filesystem；metrics 只读这些 records。
- **为什么需要**：让指标可以离线重算，不必重新花钱运行 agent。

RunRecorder 由 harness 拥有，绝不挂载到 agent container。Agent 只产生 stdout/stderr
和 candidate code；harness 捕获后写入 records。

每个 CodingTask 记录一个稳定 `agent_session_id`，同时按 Attempt 切分 raw provider stream、
normalized events、usage 和 feedback。这样既能证明后续 Attempt 继续了同一 session，
又能分别计算每次 Attempt 的成本与结果。

MemoryAudit 也只读封存后的 records 和 snapshots；它不会在 Agent 执行途中改变机制行为。

### `src/agent_memory_lab/metrics/`

- **上游**：CLI 的 score/report 命令。
- **负责**：从 run records 计算 first-attempt pass、attempts-to-green、
  captured/retrieved/applied、coding-task/mechanism cost 和 invalid-run counts，并按
  RepositoryScenario 与 BenchmarkSuite 聚合。
- **下游**：run_records；输出 typed metric results 给 reports。
- **为什么需要**：评分规则变化时可以重算已有 runs，不必重跑模型。

metrics 必须先读取 MemoryAudit verdict；`invalid` runs 只能计入 invalid-run counts，不能
进入机制效果比较。

### `src/agent_memory_lab/reports/`

- **上游**：metrics results。
- **负责**：生成 Markdown、JSON 或 HTML 报告。
- **下游**：output files。
- **为什么需要**：把“数字怎么算”和“数字怎么展示”分开。

### `src/agent_memory_lab/cli/`

- **上游**：用户执行 `memorylab run/validate-suite/validate-scenario/score/report`。
- **负责**：解析参数、加载 ExperimentPlan、选择具体 implementations。
- **下游**：experiment_orchestrator 和 implementations。
- **为什么需要**：它是唯一同时知道 interface 和具体 implementation 的组装位置。

`main.py` 只解析命令；`build_application.py` 创建 Claude/Codex、none/seeded、
local/docker、pytest/swebench 等对象并注入 execute_experiment/execute_run。

### `benchmarks/coding_agent_memory_continuity/`

- **上游**：benchmark_suite、repository_scenario loader 和 scenario builders。
- **负责**：保存 Coding Agent Memory Continuity Benchmark 的版本化 suites，以及每个
  suite 固定引用的 RepositoryScenarios。
- **下游**：无运行逻辑；只作为输入数据。
- **为什么需要**：把公开 benchmark 资产与 Agent Memory Lab 的通用实验代码分开，并让
  suite membership、scenario content 和 scoring protocol 可以一起 hash 与发布。

推荐结构：

```text
benchmarks/coding_agent_memory_continuity/suites/core-v1/
└── suite.yaml                       # references scenario id + immutable content hash

benchmarks/coding_agent_memory_continuity/repository_scenarios/
└── flask-extension-sequence/
    ├── scenario.yaml
    ├── public/                      # 可 materialize 给 agent
    │   ├── repository/
    │   └── coding_tasks/
    └── private/                     # 只允许 evaluator/harness 读取
        ├── hidden_tests/
        ├── reference_solutions/
        └── facts/
```

### `experiment_plans/`

- **上游**：用户编辑，cli 读取。
- **负责**：pin 一个 BenchmarkSuite，可选该 suite 内的 scenario subset，并声明 Variants、
  每个运行多少次及预算。
- **下游**：execute_experiment。
- **为什么需要**：让“实验计划”可版本控制并与运行代码分离。

### `tools/scenario_builders/`

- **上游**：RepositoryScenario 作者手动运行。
- **负责**：导入 repo/dataset、生成 CodingTasks、private evaluators、facts 和 reference solutions。
- **下游**：写入 benchmark-level `repository_scenarios/`；suite manifest 只按 id/hash 引用，
  仍需独立 authoring 与验证。
- **为什么需要**：制作考场是离线 authoring workflow，不应混入正式 benchmark run。

### `tools/feasibility_checks/`

- **上游**：架构冻结前由开发者手动运行。
- **负责**：单独验证 OAuth-in-container、gateway enforcement、Stop hook 等未知问题。
- **下游**：只输出结论文档；正式代码不能依赖这些 scripts。
- **为什么需要**：先用可丢弃小实验回答高风险问题，避免凭猜测冻结 interface。

### `tests/`

- **上游**：开发者和 CI。
- **负责**：验证 harness 自身，不是保存 RepositoryScenario 的 hidden tests。
- **下游**：所有 source modules 和 test doubles。
- **为什么需要**：确保重构 harness 时不改变 benchmark protocol。

建议分为：

- `unit/`：纯 models、projection、metrics。
- `interface_contract/`：所有 CodingAgent/CodingTaskSession、MemoryMechanism、
  MemoryContributionApplier、ExecutionEnvironment、Evaluator implementations 必须遵守的共同契约。
- `integration/`：Docker、git、filesystem、gateway。
- `smoke/`：mini RepositoryScenario 的端到端运行。

## ReferenceSolutionAgent

ReferenceSolutionAgent 是 diagnostic implementation，不是正式被测 agent，也不进入
Claude vs Codex 的实验结论。它读取 RepositoryScenario 的 private reference solution，
应用到独立诊断 run，然后走完整 evaluator/feedback/recording 流程。

它仍实现同一个 CodingTaskSession contract；正常情况下第一 Attempt 应直接通过，因此不会
进入 continuation，但 harness 不为它建立第二套特殊生命周期。

它回答：

> 已知正确答案通过同一套 pipeline 时，RepositoryScenario 和 harness 能否正确判定为通过？

- ReferenceSolutionAgent 失败：优先怀疑 scenario、reference solution、依赖或 evaluator。
- ReferenceSolutionAgent 通过但真实 agent 失败：harness 基本正常，失败才可能归因于 agent。

它不能验证 memory 效果；ReferenceSolutionAgent 运行不进入正式 mechanism metrics。

## MemoryMechanism setup interface

当前正式机制都是 setup-only：在 Agent 开始做题前把所需的文件、instructions、skills、
tools、hooks 和 state mounts 准备好；Agent 开始运行后，harness 不再询问机制“现在要
setup 什么”。因此 interface 不提供通用 `handle(event)` 或 `after_attempt()` callback。

```python
class MemoryMechanism(ABC):
    def build_coding_task_setup(
        self,
        context: MemorySetupContext,
    ) -> MemorySetupPlan: ...
```

`MemorySetupContext` 是给 mechanism 的不可变、只读输入，只暴露 run/scenario/CodingTask
identity、公开的 CodingTask specification、selected-agent capabilities 和属于当前 run 的
MemoryState view。它不提供 workspace mutation、provider-specific path、credential 或
Docker capability；mechanism 只能返回声明，不能自行安装。

每个 BenchmarkRun 从 registry factory 获得一个独立的 MemoryMechanism 实例。这个实例
不与其他 runs 共享；它可以读取属于当前 run 的 `MemoryState`，但只允许在 CodingTask 开始时
构建 setup。`MemorySetupPlan` 是当前 CodingTask 内不可变的声明：

```python
@dataclass(frozen=True)
class MemorySetupPlan:
    mechanism_id: MechanismId
    coding_task_id: CodingTaskId
    contributions: tuple[MemoryContribution, ...]
    state_scopes: tuple[MemoryStateScope, ...]
    required_agent_capabilities: frozenset[AgentCapability]
    audit_policy: MemoryAuditPolicy
```

每个 CodingTask 开始、WorkspaceManager 已按 RepositoryScenario policy reset/continue 之后，
`MemorySetupManager` 调用一次 `build_coding_task_setup()` 并立即 materialize。该 CodingTask 后续所有
Attempts 重用 frozen setup output。开始下一 CodingTask 时可以生成不同的 plan，但不会清空
该 BenchmarkRun 已积累的 durable memory state。

```text
create one isolated MemoryMechanism instance + durable MemoryState per BenchmarkRun
→ for each CodingTask:
   prepare/reset candidate workspace
   build one per-CodingTask MemorySetupPlan
   materialize it once
   render AgentInstructions / skills / hooks for the selected CodingAgent
   start one CodingTaskSession
   run all Attempts in that session without copying setup or calling MemoryMechanism again
```

CodingTaskEnvironment 在 CodingTask 开始时 bind/mount 已准备好的 frozen memory bundle，并在
该 CodingTask 的所有 Attempts 中保持不变；不会为每个 Attempt 复制 setup。`materialize(plan)`
专指 CodingTask setup，后续 Attempts 只继续使用同一个 CodingTaskSession 与 environment。

### Memory integration points

`touchpoint` 在这里表示“setup 可以嵌入到哪里”，不是运行时 event callback，也不要叫
`checkpoint`（checkpoint 已表示 Workspace 的代码快照）。第一版提供这些
provider-neutral integration points：

| MemoryIntegrationPoint | Contribution | 用途 |
|---|---|---|
| workspace assets | `WorkspaceOverlay` | 创建 `ai-wiki/`、索引或其他 repo-visible assets |
| agent instructions | `AgentInstructions` | standing instructions；由 Agent renderer 决定具体文件 |
| agent skills | `SkillBundle` | 安装 Agent 可发现的 skills |
| agent tools | `ToolBundle` | 声明 CLI/MCP 等可用 memory tools |
| agent-native hooks | `AgentHookBundle` | 在 Agent 启动前安装 Session/Prompt/Tool/Stop hooks |
| external runtime | `SidecarRequirement` | 声明机制需要的独立进程、服务或受控网络能力 |
| durable state | `MemoryStateMount` | 声明跨 CodingTask、但不跨 BenchmarkRun 的 state root |

`AgentInstructions` 是 `AGENTS.md` / `CLAUDE.md` 的 generic 名称。AI Wiki 返回带稳定
managed-block ID 的 instruction contribution；Claude renderer 把它写入 `CLAUDE.md`，
Codex renderer 把它写入 `AGENTS.md`。机制不能覆盖整个 instruction file。

Agent-native hooks 是 `AgentHookBundle` 内部的配置。它们在 CodingTask setup 时安装，之后由
Claude/Codex runtime 自己在 `SessionStart`、`UserPromptSubmit`、`PreToolUse`、
`PostToolUse`、`Stop` 或 `SessionEnd` 等时刻触发。它们不是 execute_run 的额外 callback。

Agent Memory Lab 的逻辑 CodingTaskSession 只 start/finalize 一次，但 provider-native
hook cadence 不得
假定完全相同：如果 implementation 每个 Attempt 都启动 CLI 并 `resume` provider session，
原生 `SessionStart`/`SessionEnd` 可能重复触发。hook handler 必须按 CodingTask/session/event id
幂等；每次向同一 session 发送 initial CodingTask 或 PublicFeedback 会形成新 turn，因此
`UserPromptSubmit` 和 `Stop` 可以在每个 Attempt 触发。container execution feasibility
checks 必须把 pin 版本的实际 cadence 固化成 contract evidence。

### Generic extension model

`MemorySetupManager` 不使用按 mechanism 名称展开的 `if/elif`。每种 contribution 由一个
`MemoryContributionApplier` 处理：

```python
class MemoryContributionApplier(ABC):
    contribution_type: type[MemoryContribution]

    def apply(
        self,
        contribution: MemoryContribution,
        context: ContributionApplyContext,
    ) -> AppliedContribution: ...
```

`ContributionApplyContext` 则由 harness 拥有，只提供安装一种已验证 contribution 所需的
窄能力，例如 WorkspaceManager mutation、agent renderer、state-mount allocator 和
RunRecorder sink。它不向 applier 暴露完整 MemoryMechanism。两个 context 故意不是同一类型：
前者负责“安全地生成 plan”，后者负责“安全地执行 plan”。

增加一种新的嵌入方式时，新增一个 frozen typed contribution 和对应 applier，并在
composition root 注册；不修改已有 mechanisms 或 execute_run。禁止使用裸 `dict`、
任意 callable、任意 shell string 或 host path 作为“通用扩展”。

所有 setup contributions 只在 CodingTask setup 阶段应用，因此不再存在
“FeedbackPublished 时返回 Stop hook”这种运行时组合。当前协议也不会在 AgentFinished、
FeedbackPublished 或 AttemptFinished 时重新调用 MemoryMechanism。未来若真实机制确实
需要新的 runtime integration point，先用可执行 spike 证明需求，再增加新的 typed
contribution + applier；不预先建立一个任意事件总线。

### AIWikiMemory

AIWikiMemory 的 setup plan 至少包含：

```text
WorkspaceOverlay        -> materialize ai-wiki/
MemoryStateMount        -> ai-wiki/**，跨 CodingTask 保留、跨 BenchmarkRun 隔离
AgentInstructions       -> 告诉 Agent 如何路由、读取和写回 AI Wiki
optional AgentHookBundle -> prompt/tool/Stop 等 hook-enabled variants
```

纯 prompt 版本在 setup 后不再需要 harness 代码：Agent 根据 standing instructions 自己
读写 `ai-wiki/`。hook-enabled 版本同样只在 setup 时安装 hooks；Attempt 中真正触发 hook
的是 Agent runtime。

### SessionExtraction / Chat2Skill

v1 只有一个 “chat2skill-shaped” 的 post-attempt extractor，不是经过验证的真实
Chat2Skill adapter。setup-only interface 不为这个假设提前保留 `after_attempt()`。

真正接入前必须先确认 Chat2Skill 的 storage、skill discovery、native hook、extractor
和 maintenance loop：

- 如果它通过 Agent-native `SessionEnd` hook 工作，使用 `AgentHookBundle` +
  `SkillBundle` + `MemoryStateMount`。
- 如果它需要独立 sidecar，使用 `SidecarRequirement`。
- 如果它确实要求 harness 在 agent exit 后调用 processor，再新增明确命名的 typed
  contribution 和 applier，而不是恢复通用 `handle(event)`。

在此之前，概念验证实现只称 `SessionExtractionMemory`，不能声称等同 Chat2Skill。
prototype 只放在 `tools/feasibility_checks/session_extraction/`，不进入
`implementations/memory_mechanisms/` 或正式 registry；它必须等自己的真实 execution
requirement 被建模后才可成为正式 mechanism。

### Preflight 与执行后审计

每个 CodingTask setup 后、第一次模型调用前只做一次结构性 preflight：plan schema、
sandbox-relative paths、path collisions、Agent capabilities、hook renderer 支持和
state isolation。它不是每个 Attempt 的动态 contribution-phase 检查。

Agent 执行期间不做 contribution phase validation，也不改变 mechanism behavior。
RunRecorder 只记录实际发生的文件、hook、tool、network 和 usage evidence。一个
ExperimentPlan 的所有 BenchmarkRuns 封存后，离线 `MemoryAudit` 检查：

- memory 或 transcript 是否包含 hidden-test/private path/credential material；
- 是否写出声明的 state scopes；
- managed instruction/hook files 是否被篡改；
- 是否出现跨 BenchmarkRun/Variant 的可变状态污染；
- 同一 CodingTask 的 Attempts 是否保持同一 agent session，下一 CodingTask 是否确实更换 session；
- setup plan、实际安装内容和记录到的 mechanism identity 是否一致。

审计失败的 BenchmarkRun 标记为 `invalid`，不得进入正式 metrics。事后审计不能代替
运行时安全隔离：hidden tests 不进入 agent phase；宿主原始 credential 不进入 candidate
workspace 或 agent-controlled tools，agent CLI 只获得 per-CodingTask 最小材料；gateway
仍按 Attempt 记录预算与 usage；网络只走受控 gateway。这些约束仍必须由
ExecutionEnvironment 强制。

第一批正式 mechanisms 是 none + seeded-readonly。contract tests 使用确定性的
SyntheticSetupMechanism 覆盖 workspace overlay、generic instructions、hook rendering、
跨 CodingTask state persistence、Attempt 内不重复 setup 和离线 MemoryAudit。

## ExecutionEnvironment interface

ExecutionEnvironment 对 execute_run 暴露高层操作，不暴露 Docker container ID、mount
或 docker exec 细节。目标形状：

```python
open_coding_task_environment(request) -> CodingTaskEnvironment
run_evaluation_phase(request) -> EvaluationExecutionResult

class AgentProcessTransport(ABC):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult: ...

class CodingTaskEnvironment(ABC):
    def agent_phase(
        self,
        request: OpenAgentPhaseRequest,
    ) -> ContextManager[AgentProcessTransport]: ...

    def finalization_phase(
        self,
        request: OpenFinalizationPhaseRequest,
    ) -> ContextManager[AgentProcessTransport]: ...

    def close(self) -> None: ...
```

`CodingTaskEnvironment` 在一个 CodingTask 内持续存在，承载同一个 CodingTaskSession 的 HOME、
provider session metadata 的 filesystem representation、process/cache state 和 prepared
memory setup。Evaluator 每个 Attempt 仍使用独立、无网络、无模型凭证的临时环境。

两者的所有权边界必须明确：`CodingTaskSession` 拥有逻辑 session id、provider session
reference、turn 顺序和 transcript/parser state；`CodingTaskEnvironment` 拥有 container、
process、filesystem、HOME 和实际执行命令的 `AgentProcessTransport`。Agent implementation
只在 phase context 内获得 transport，不能直接学习 Docker container id 或 mount 细节。

`agent_phase()` 是 Attempt 的原子 execution lease，而不是三个可被 orchestrator 分开调用的
`resume / revoke / quiesce` helpers：

```text
enter:
  open attempt transcript + usage segment
  → activate this AttemptGrant
  → resume agent processes and expose transport

exit（无论正常返回、timeout、parser error 或 transport exception，都在 finally 执行）:
  freeze/stop every agent-owned process
  → revoke AttemptGrant
  → seal transcript + usage segment
  → return environment to quiescent state
```

关闭 barrier 必须 fail closed。只有 context exit 完整成功后，WorkspaceManager 才能冻结
submission，Evaluator 才能读取该私有快照；若无法证明所有 Agent process 已停止，environment
必须被强制终止、Attempt 标记为 infrastructure failure，并跳过 evaluator。下一 Attempt
只通过新的 `agent_phase()` lease 恢复，因此恢复后的全部活动都属于新 Attempt 并被记录。

CodingTask 正常通过、预算耗尽或发生仍可安全收尾的 Agent failure 时，不从 quiescent state 直接
销毁 container。
orchestrator 打开一次 `finalization_phase()`：candidate-code paths 只读、model gateway 与外部
网络不可用，只有已声明的 MemoryStateMount/hook state 可写；随后在该 context 内对逻辑
`CodingTaskSession` 调用一次且仅一次 `finalize()`，捕获最终 transcript、memory evidence 和
session summary，最后关闭 environment。逻辑 finalize 必须幂等；provider-native
`SessionEnd` 的实际次数仍取决于长驻进程或 CLI resume 实现，不能把它误写成“一定只触发一次”。
若 agent-phase close barrier 本身失败并已强制终止 environment，则 finalization 不可伪造：
跳过 `finalization_phase()`，封存 partial evidence，将 run 标记为 infrastructure-invalid，且不
进入正式 metrics。finalization context 自身失败也使用相同的 invalid 结果。

Docker implementation 内部可以让 CLI process 长驻，也可以在同一 CodingTask container 内用
session id 恢复多个非交互 CLI 进程；它还可以使用 exec、tar import/export、tmpfs 和
snapshot。这些都是内部 seam，不是 experiment_orchestrator 必须学习的 interface。

## 一次 BenchmarkRun 的生命周期

```text
加载并验证 RepositoryScenario
→ 为 BenchmarkRun 创建独立 MemoryMechanism 实例和 workspace/memory/credential state
→ 对每个 CodingTask：
   1. 按 scenario policy reset 或继续 candidate code
   2. 调用一次 build_coding_task_setup()；保留已有 durable memory state
   3. materialize 并冻结本 CodingTask 的 AgentInstructions/skills/tools/hooks 配置
   4. 创建一个 per-CodingTask Agent container/environment，再创建新的逻辑 CodingTaskSession
   5. 对每个 Attempt：
      a. 选择 initial CodingTask 或上一轮 PublicFeedback，并分配本轮 Attempt id
      b. 打开原子 agent_phase lease；它激活新 AttemptGrant 后才恢复 environment
      c. 在 lease 内把 transport 交给同一个 CodingTaskSession.run_agent_phase()
      d. 离开 lease 时，无论成功或异常，都冻结 Agent processes、撤销 grant、封存 segment
      e. 只有关闭 barrier 成功，才冻结 candidate submission
      f. ephemeral evaluator container 在冻结的私有副本运行 hidden tests
      g. PrivateEvaluationResult -> FeedbackLeakGuard -> PublicFeedback
      h. RunRecorder 原子记录 attempt evidence、session id、feedback 和 usage
      i. 通过或预算耗尽则进入 CodingTask 收尾；否则开始下一 Attempt
   6. 若 environment 已安全 quiesce，打开一次 local/network-free finalization_phase；
      candidate code 只读，并对 CodingTaskSession 调用一次 finalize()
      若 close barrier 已强制终止 environment，则跳过 finalization 并标记 run invalid
   7. 捕获可用的 final 或 partial memory/session evidence，销毁 environment 和本题 credential
→ 封存 BenchmarkRun 与最终 memory snapshots
→ 所有 runs 完成后离线 MemoryAudit；通过后才进入 metrics
```

跨状态规则：

| 状态 | 下一 Attempt | 下一 CodingTask | 下一 BenchmarkRun |
|---|---|---|---|
| CodingTaskSession history | 保留 | 不保留 | 不保留 |
| CodingTaskEnvironment（container/HOME/tmp/cache） | 保留；两轮之间保持 quiescent，只由新 lease 恢复 | 不保留 | 不保留 |
| candidate code | 保留 | 按 RepositoryScenario policy reset/continue | 不保留 |
| mechanism memory | 保留 | 保留 | 不保留 |
| CodingTask setup plan | 不变 | 生成下一 CodingTask 的新 plan | 独立 mechanism 生成 |
| 当前 PublicFeedback input | 成为下一 turn 的输入；随后更新当前指针 | 清空 | 不保留 |
| 已进入 session history 的 feedback | 随 session history 保留 | 不保留 | 不保留 |
| provider credential / CodingTask gateway identity | 保留到 CodingTask 结束 | 不保留 | 不保留 |
| server-side AttemptGrant | agent_phase lease 退出时必撤销；下一 Attempt 新建 | 不保留 | 不保留 |
| finalization model/network grant | 不存在；finalize 严格 local/network-free | 不存在 | 不存在 |
| evaluator container/private copy | 当前 Attempt 后销毁；下一 Attempt 新建 | 不保留 | 不保留 |
| run records | harness append-only | harness append-only | 独立封存 |

## 认证与网络

- container authentication feasibility checks 先验证 Claude/Codex OAuth 在 Linux
  container 中的官方认证路径、headless、refresh。
- 原始宿主 credential 不 RW mount；每次检查只使用 tmpfs/scratch 副本。
- 正式运行的最小 provider credential material 只活到 CodingTask 结束。
- gateway 模式下，container 可以在 CodingTask 内持有稳定且最小的 `CodingTaskGatewayIdentity`；gateway
  server 由 `agent_phase()` lease 在每个 Attempt 开始前激活新的 `AttemptGrant`，并由 lease
  的 fail-closed exit barrier 撤销它。这样长驻 CLI 不需要轮换环境变量，但旧进程不能在
  评估期间继续消费模型预算；usage 和 budget 仍严格按 Attempt 分段记录。
- `finalization_phase()` 不创建 AttemptGrant 或其他网络授权；即使 CodingTask credential 尚未销毁，
  environment 也必须阻断 model gateway 和外部网络，并记录 finalize 的 model usage 为零。
- OAuth forwarding gateway 是 provisional 方案，不从 OAuth 直接推导为唯一方案。
- agent container 无一般 Internet route，只允许访问固定 model gateway。
- credential redaction 属于 RunRecorder 的 secret-filtering pipeline，不属于 feedback sanitizer。

## 可复现性

- image pin 到 digest；记录 resolved platform、CLI、Python、Node 和 dependency versions。
- manifest 记录 benchmark id、BenchmarkSuite version/hash、RepositoryScenario hash、
  Variant config hash、model request parameters 和日期。
- raw provider streams 保存原文并记录 producer/parser version；normalized records 带
  `schema_version`。
- LocalExecutionEnvironment 结果标记为 non-isolated，不能与正式 Docker runs 混算。

## Decision Log

D1-D15 保留决定形成时使用的历史术语；D16 起定义当前 canonical language。Decision Log
中的 `Task`、`TaskAgentSession` 或 `BenchmarkCase` 不是仍可用于 active code 的 alias。

| # | 决定 | 日期 |
|---|---|---|
| D1 | agent 使用 Task-scoped Docker environment；evaluator 每 Attempt 使用独立 ephemeral container | 2026-07-11 |
| D2 | 实测优先验证 OAuth；interface 保留 API-key 路径 | 2026-07-11 |
| D3 | PrivateEvaluationResult 与 PublicFeedback 保持独立 interfaces/types | 2026-07-11 |
| D4 | 代码目录使用 interfaces/implementations，不使用 ports/adapters 作为目录名 | 2026-07-11 |
| D5 | internal network + forwarding model gateway 为 provisional OAuth MVP 方案 | 2026-07-11 |
| D6 | F0 OAuth feasibility checks 先行，完成后冻结 authentication/execution interfaces | 2026-07-11 |
| D7 | 首批正式机制 none + seeded-readonly；contract 加 SyntheticSetupMechanism | 2026-07-11 |
| D8 | mini-smoke 先验证 harness；Flask 是第一个真实 BenchmarkCase（现称 RepositoryScenario） | 2026-07-11 |
| D9 | GoldAgent 改名 ReferenceSolutionAgent，仅用于诊断 case/harness | 2026-07-11 |
| D10 | World/Arm/Trial 改名 BenchmarkCase/Variant/BenchmarkRun | 2026-07-11 |
| D11 | 每个 BenchmarkRun 使用独立 MemoryMechanism；每个 Task build/materialize 一次 frozen setup plan；Attempts 内不 setup | 2026-07-11 |
| D12 | contribution phase 不在 Attempt runtime 动态检查；所有 runs 后 MemoryAudit 决定有效性，安全隔离仍实时强制 | 2026-07-11 |
| D13 | 一个 Task 只创建一个 TaskAgentSession；所有 Attempts 继续该 session；下一 Task 必须全新 session | 2026-07-11 |
| D14 | Agent phase 只能通过 fail-closed execution lease 开关；grant、process 与 evidence segment 不由 orchestrator 分步操作 | 2026-07-11 |
| D15 | 第一版 finalization 严格 local/network-free 且 candidate code 只读；未来模型辅助收尾必须使用独立 typed grant | 2026-07-11 |
| D16 | 平台定名 Agent Memory Lab；标准 benchmark 定名 Coding Agent Memory Continuity Benchmark；BenchmarkCase/Task 改名 RepositoryScenario/CodingTask，并引入 BenchmarkSuite | 2026-07-11 |
| D17 | 一个 BenchmarkRun 只运行一个 Variant × 一个 RepositoryScenario × 一次 repetition；BenchmarkSuite 只展开与聚合，MemoryState 不跨 scenario | 2026-07-11 |

## Container execution feasibility checks

代码使用描述性目录名放在 `tools/feasibility_checks/container_execution_*`，结论写入对应
docs。每个检查只回答一个高风险问题：

1. 无凭证安全骨架：per-CodingTask tmpfs HOME、无 RunRecorder mount、CodingTask 结束销毁、外网 denial。
2. Claude OAuth/headless：使用隔离 credential 副本，在同一 CodingTask environment 内完成两次
   Attempt 并证明第二次恢复同一 provider session；观察 refresh 行为。
3. Codex OAuth/headless：最小临时 CODEX_HOME，在同一 CodingTask environment 内完成两次
   Attempt 并证明 thread/session 连续；观察 auth.json refresh。
4. internal network + gateway enforcement：拒绝 direct provider/general Internet。
5. hooks：记录长驻进程与 CLI resume 两种实现下 `SessionStart`/`SessionEnd` 的实际 cadence，
   验证 `Stop` 每 Attempt/turn 可用、handler 对重复事件幂等、只读 harness config、
   block/timeout 和 agent 无法修改 hook。
6. CodingTask isolation：下一 CodingTask 使用新 session id、干净 HOME/tmp/cache，但能看到同一
   BenchmarkRun 的 durable MemoryState。
7. agent-phase lease：Agent 启动后台 writer 后，正常退出、timeout、parser error 与 transport
   exception 都必须执行同一个 close barrier；它会停止所有 Agent processes、撤销 grant、
   封存 evidence segment。barrier 成功时 evaluator snapshot 稳定并可恢复同一 provider
   session；barrier 失败时强制终止 environment，且绝不运行不稳定的 evaluator snapshot。
   后一种路径必须封存 partial evidence、跳过 finalization，并把 run 标记为
   infrastructure-invalid、排除出正式 metrics。
8. AttemptGrant：同一 CodingTask 使用稳定 gateway identity，但每轮 grant 独立；lease exit 撤销
   当前 grant 后，旧进程不能再消费模型预算，下一 Attempt 使用新 grant 且 usage 分段正确。
9. finalization：从 quiescent state 进入只读 candidate-code 模式，逻辑 finalize 恰好一次，
   本地 memory state 成功 flush；所有 model/external-network 请求被拒绝且 model usage 为零，
   最终 memory/session evidence 仍被捕获。

任何 credential 读取都需要用户明确授权；禁止读取或修改宿主原始凭证内容。

## 实施顺序

采用可执行的 vertical slices，而不是先把所有 interfaces 横向写完：

1. Container execution feasibility checks，先不进入 production code。
2. 最小 models + BenchmarkSuite/RepositoryScenario validators + Agent/transport interfaces +
   RunRecorder envelope + `MemorySetupPlan` + none，先走通 suite expansion、CodingTask build
   和 CodingTask materialization。
3. `minimal-harness-scenario` + ReferenceSolutionAgent + none + DockerExecutionEnvironment
   + Evaluator + MemoryAudit，跑通一个 CodingTask、一个 Attempt 和严格 local/network-free 的只读
   finalization，并证明 finalize model usage 为零。
4. 在同一个 CodingTask 增加失败后的第二 Attempt，验证 PublicFeedback 回到同一个
   CodingTaskSession、session id 不变、setup 不重复；同时覆盖正常、timeout、parser error
   和 transport exception，证明 phase exit 后 snapshot 稳定、旧 AttemptGrant 已撤销、
   evidence segment 已封存、恢复后使用新 grant，且 evaluation 仍是独立容器。
5. 再增加第二个 CodingTask、seeded-readonly 和 SyntheticSetupMechanism，验证 CodingTaskSession
   已更换、HOME/cache 已清空、repo reset 后生成新 CodingTask plan、MemoryState 跨 CodingTask 保留、
   上一 CodingTask 已完成一次逻辑 finalize、observer diff、audit 和 run-record isolation。
6. 接 Claude/Codex OAuth implementations，继续使用 `minimal-harness-scenario`，并 contract-test
   AgentInstructions 与 AgentHookBundle renderer。
7. 接 AIWiki 纯 prompt 版本，再接 hook-enabled variants；setup 仍只发生在 CodingTask 开始。
8. 移植 Flask RepositoryScenario，加入 `core-v1` suite；先用 ReferenceSolutionAgent 验证
   suite/scenario，再运行 none/seeded/AIWiki。
9. 最后扩 metrics、reports、CLI；真实 Chat2Skill 的 integration requirements 经 spike
   验证后再决定是否增加新的 typed contribution。

每个 module 在实现前单独评审 interface；每个阶段结束时必须有可运行的端到端证据。
