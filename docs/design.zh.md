# membench2 设计方案 v1

v0 草案经过两次独立审阅（gstack codex consult：`docs/codex-feasibility-review.zh.md`；
用户侧 codex 的 ports/adapters 方案），两者独立收敛到同一方向。本文是合并后的
定稿方向；已拍板的决定见文末 Decision Log。

## 定位

测量"外部记忆机制"对 coding agent 跨任务表现的影响。被测对象是**机制**
（AI wiki、chat2skill、agent 自写回……），不是模型也不是任务链。
World 只是测量仪器；一切设计围绕"可复现的记忆实验"。

## 架构：领域模型 + ports/adapters

比较过三个方案：大 Runner + helpers（迟早重新膨胀）、全系统 event bus
（第一版过度抽象）、**领域模型 + ports/adapters（采纳）**。
typed lifecycle events 只用于 memory seam，不把整个系统事件化。

只在已有多个真实实现的 seam 上抽象：

| Port | 实现 |
|---|---|
| CodingAgent | claude_code / codex / gold |
| MemoryMechanism | none / seeded-readonly（首批）；aiwiki / chat2skill / v1 三件套（后续） |
| RuntimeBackend | local / docker |
| Evaluator | pytest / swebench |

不为其他 module 造空 interface。

## 目录

```
membench2/
├── src/membench/
│   ├── domain/              # 不可变类型、IDs、events、errors，零 I/O
│   ├── application/
│   │   ├── run_experiment.py
│   │   ├── run_trial.py     # orchestrator：唯一掌握生命周期顺序的状态机
│   │   └── ports/
│   │       ├── agent.py
│   │       ├── memory.py
│   │       ├── runtime.py
│   │       ├── evaluation.py   # Evaluator + FeedbackProjector 两个契约
│   │       └── credentials.py
│   ├── adapters/
│   │   ├── agents/          # claude_code/ codex/ gold/（runner 与 parser 分文件）
│   │   ├── memory/          # none.py seeded.py …
│   │   ├── runtimes/        # local/ docker/
│   │   └── evaluators/      # pytest.py swebench.py
│   ├── evaluation/          # 合并的 folder，内部分文件（Decision D3）
│   │   ├── projection.py    # PrivateEvaluationResult -> PublicFeedback
│   │   ├── sanitize.py
│   │   └── leak_audit.py    # 私有路径/测试名/OAuth token 不越过 seam
│   ├── world/               # WorldPackage loader + validator（只读运行时）
│   ├── workspace/           # materialize、reset、git checkpoint、protected guard
│   ├── credentials/         # CredentialMaterializer：per-attempt 最小认证材料
│   ├── gateway/             # 转发型 LLM gateway（Docker 阶段）
│   ├── artifacts/           # append-only 证据 + manifest，全部带 schema_version
│   ├── metrics/             # 纯离线 reducers，只读 artifacts
│   ├── reporting/
│   └── cli/
│       ├── main.py
│       └── composition.py   # 唯一组装具体 adapters 的地方
├── worlds/
├── experiments/
├── tools/
│   ├── world_builders/      # 导入 SWE-ContextBench、build flask world 等 authoring
│   └── spikes/              # 丢弃式验证实验（S0…）
└── tests/                   # unit / contract / integration / smoke
```

依赖方向是单向 DAG：adapters → application/ports → domain；
composition root（cli/composition.py）是唯一 import 具体 adapter 的地方；
实现包之间互不 import。

## Ports

### CodingAgent

```python
class CodingAgent(ABC):
    @abstractmethod
    def run(self, request: AgentRequest, runtime: RuntimeBackend) -> AgentResult: ...
```

- 抽象基类只定义契约；subprocess/timeout/JSON 解析等共享逻辑靠组合复用，
  不做塞满 if 的 BaseAgent。
- adapter 内 runner（启动 CLI）与 parser（version-specific event stream →
  统一 schema）分文件；原始 JSONL 永久保留为 artifact。
- **normalized transcript 必须保留 tool-use 的文件路径**——memory read
  attribution 由独立 observer 事后从 transcript 计算，agent 不再接收
  watched_patterns（v1 的耦合点）。
- agent 声明 capabilities；机制声明需求（如 Stop hook）；preflight 拒绝
  不匹配的组合。
- 保留意见（写 port 时给两个形状定夺）：宽松版 `run(request, runtime)` vs
  严格版"agent 只产出 ExecutionPlan + 解析结果"。暂用宽松版 + contract test
  约束 agent 只能走 runtime port 原语。

### MemoryMechanism（v1 的 7 个嵌入点拆成四类归属）

| v0/v1 旧设计 | 新归属 |
|---|---|
| init_run / prepare_step / after_attempt | typed MemoryEvent → MemorySession.handle |
| claude_md_section / prompt_pointer | agent-neutral AgentContextContribution |
| snapshot / diff | MemoryStateObserver（harness 侧） |
| mechanism_cost | UsageLedger |

```python
class MemoryMechanism(ABC):
    def open(self, context: TrialContext) -> MemorySession: ...

class MemorySession(ABC):
    def handle(self, event: MemoryEvent) -> MemoryEffects: ...
    def close(self) -> MemorySummary: ...
```

- **MemoryEffects 是声明式的**（要写哪些 memory 文件、要记什么账），由
  harness 经 RuntimeBackend 应用——机制不做任意 I/O，不接触 host path，
  无法作弊。
- AgentContextContribution 包含：instructions section、prompt pointer、
  需要物化进 workspace 的文件（hook 脚本、settings）、所需 capabilities。
  Claude adapter 渲染成 CLAUDE.md，Codex adapter 渲染成 AGENTS.md。
- **memory scope 由机制声明，由 observer 执行** snapshot/diff。
- 机制自身的 LLM 调用跑在宿主机 harness 侧，花费入 UsageLedger，与做题
  花费分账。

### RuntimeBackend（Sandbox 规格）

核心原语（详见 codex 审阅第 9 节的完整 ABC）：

- `exec(ExecSpec)`：只收 argv，不收 shell string；env 默认不继承宿主；
  ExecSpec 带 phase（agent/hook/test/setup）与声明式 network_profile。
- `import_tree / export_tree`：normalized tar stream。
- `snapshot / diff / restore`：按 state name（workspace/memory/artifacts/
  checkpoints）操作。
- 所有路径都是 sandbox 内绝对路径；拒绝 `..`、symlink escape。
- LocalRuntime 执行同样语义但明确标注 non-isolated，只用于开发迭代。

### Evaluation（合并 folder，分文件；Decision D3）

```
Evaluator → PrivateEvaluationResult → projection/sanitize/leak_audit → PublicFeedback
```

test source、raw path、private output、**OAuth token** 永远不越过这条 seam。
PublicFeedback 的消费者：agent 重试 + 允许读 feedback 的机制。

## 生命周期（orchestrator 状态机）

每个 attempt：

```
provision 持久 volumes（workspace/memory/artifacts）
→ materialize：代码 reset 到 step commit + memory + contribution 渲染
→ AGENT PHASE：per-attempt ephemeral 容器（无 hidden tests、有 OAuth 凭证、
  internal network → gateway）
→ export transcript/artifacts → 销毁 agent 容器
→ EVALUATOR PHASE：独立镜像的临时容器（有 hidden tests、无凭证、network none）
→ feedback projection → 写 PublicFeedback
→ memory after_attempt 事件（宿主机侧）→ 应用 MemoryEffects → observer diff
→ protected guard 校验回滚 → checkpoint
```

关键不变量：

- **hidden tests 与 agent 容器在时间和空间上都不相遇**（v1 smoke-003 的
  agent 翻目录找 gold 事故的容器化版防御）。
- 禁止 per-arm 长驻容器——容器残留（/tmp、HOME、cache、进程）会成为
  未声明的 memory mechanism。
- 唯一跨 step 状态是机制记忆，由 fresh container + minimal HOME +
  explicit volumes 强制，不靠文档约定。
- per-arm venv 不默认持久；world 依赖装进 immutable image。

## 认证与网络（Decision D2/D5）

- **实测用 OAuth 订阅**；接口层兼容 API key（ANTHROPIC_API_KEY /
  ANTHROPIC_AUTH_TOKEN / OPENAI_API_KEY 路径保留）。
- OAuth 后果一：gateway 不能持有凭证 → **转发型 gateway**：
  `docker network create --internal` + gateway 白名单 API 域名、
  记录 usage 与 429、token 直通。"无网络"的精确定义 =
  agent 容器无一般外网 egress，只能经受控 gateway 访问模型 API。
- OAuth 后果二：agent 容器内存在订阅 token（威胁模型接受，自测性质）；
  leak_audit 负责从所有 artifact 洗掉 token。
- OAuth 后果三：订阅配额是噪音源——UsageLedger 记录限流事件，metrics
  标注受影响的 attempt。
- CredentialMaterializer：per-attempt 物化最小认证材料（最小 CODEX_HOME
  的 auth.json + config.toml；claude 凭证文件），绝不挂载整个
  `~/.claude` / `~/.codex`。

## 可复现性

- image pin 到 digest；CLI 版本、Python、node、apt/npm/lockfile 全固化；
  `--platform` 显式。
- manifest 记录：agent/test/gateway image digest、platform、CLI 版本、
  world commit、chain hash、mechanism config hash、日期与 request 参数
  （provider-side model drift 无法由 Docker 消除，只能记录）。
- 所有 persisted record 带 `schema_version`。
- LocalRuntime 的结果一律标 non-isolated。

## Decision Log

| # | 决定 | 日期 |
|---|---|---|
| D1 | 整个 attempt（agent CLI + 测试）进 Docker；两阶段容器 | 2026-07-11 |
| D2 | 实测用 OAuth 订阅；接口兼容 API key | 2026-07-11 |
| D3 | evaluation 与 feedback 合并为一个 folder，内部分文件 | 2026-07-11 |
| D4 | 架构 = 领域模型 + ports/adapters；events 只用于 memory seam | 2026-07-11 |
| D5 | 网络 = internal network + 转发型 gateway | 2026-07-11 |
| D6 | S0 OAuth-in-container spike 先行，验完再冻结 runtime/credentials port | 2026-07-11 |
| D7 | 首批机制：none + seeded-readonly | 2026-07-11 |
| D8 | 首个 world：移植 v1 flask world（world_builder 归 tools/） | 2026-07-11 |

## S0 spike：OAuth in container（下一步）

丢弃式实验，代码放 `tools/spikes/s0/`，结论写
`docs/spike-s0-oauth-container.md`。要钉死的问题：

1. claude CLI 在 Linux 容器 headless + OAuth：凭证从 macOS Keychain 如何
   物化成容器内文件（`.credentials.json`？`claude setup-token` 生成的
   long-lived token 是否可用）；`--print --output-format stream-json` 全流程。
2. 凭证 refresh 是否要求 RW mount；跑长链是否掉线。
3. codex CLI：最小 CODEX_HOME（auth.json + config.toml +
   `cli_auth_credentials_store = "file"`）；auth.json refresh 写回行为。
4. Stop hook 在容器内触发 smoke（--settings 加载、blocked→continue、
   `--dangerously-skip-permissions` 不跳过 hook）。
5. 版本 pin：镜像内 npm 装死版本 + DISABLE_AUTOUPDATER。
6. 订阅限流的表现形态（429 事件长什么样，stream-json 里怎么记）。

通过标准：两个 CLI 都能在容器内用 OAuth 完成一次真实任务往返、transcript
完整落盘、hook 触发、凭证 refresh 路径明确。任何一条不通 → 回到本文修
credentials/runtime 设计再冻结。

## 写作顺序（S0 之后）

domain 最小类型（IDs/errors/events）+ CodingAgent port + contract tests
→ MemoryMechanism port → RuntimeBackend port（按 S0 结论冻结）
→ evaluation → workspace/world → orchestrator → adapters（gold agent 先行，
用于 world 校验）→ metrics → cli。每个 module 规划先过用户，再写码。
