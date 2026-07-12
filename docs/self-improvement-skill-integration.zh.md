# pskoett `self-improvement` Skill：源码研究与 Agent Memory Lab 接入建议

## 结论

这个 skill 值得进入第一批正式机制比较，但要准确描述它，并补齐 upstream 自己定义的 retrieval
companion：

> `self-improvement` 是由 agent 执行的 Markdown capture/promotion 层，不是向量数据库、自动
> 检索器或 MCP 服务。第一批的完整机制 `SelfImprovementLoopMemory` 再配套同仓库的
> `pre-flight-check`，在新 CodingTask session 开始时注入累积状态的 counts/signals，提醒 Agent
> 主动读取相关 learnings。

它由五部分组成：

1. `SKILL.md` 定义什么时候记录、记录成什么格式、什么时候回看和晋升；
2. `.learnings/` 保存 corrections、errors、feature requests 等长期状态；
3. `UserPromptSubmit` 与 `PostToolUse(Bash)` hooks 向 agent 注入提醒；
4. `pre-flight-check` 的 `SessionStart` hook 扫描累积状态并把信号带入下一 CodingTask；
5. agent 自己读取、搜索、写入并决定是否把反复出现的规则晋升到 instruction file 或新 skill。

特别要注意：两个 hook **都不自动写 memory**。`activator.sh` 只输出一段提醒；
`error-detector.sh` 只从 tool payload 中匹配错误文本，再返回 `additionalContext`。真正的理解、
筛选、写入和复用仍由正在做题的 CodingAgent 完成。这正是 mechanism 表现的一部分：如果
agent 没发现、没写或下一题没读，run 仍然有效，不应由 harness 替它补做。

第一批建议只放三个 Variant：

- `none`：calibration baseline，不参加 production mechanism 排名；
- `ai_wiki_no_router@b6607b0-default-v1`：第一个 production mechanism，pin
  [`BochengYin/ai-wiki-toolkit@b6607b0`](https://github.com/BochengYin/ai-wiki-toolkit/commit/b6607b01140b095481a0aeaf733ae8553fea94e9)；
- `pskoett_self_improvement_loop@20e64cec-full-hooks-v1`：第二个 production mechanism，由 pinned `self-improvement +
  pre-flight-check` 组成。

两个 production mechanisms 已经可以形成 head-to-head 比较。第一批不需要再塞第三个生产机制；
Chat2Skill 等真实运行要求钉死后再加，避免同时调试太多不同的失败面。

## 研究范围与版本固定

- 官方仓库：[`pskoett/pskoett-ai-skills`](https://github.com/pskoett/pskoett-ai-skills)
- 用户指定目录：`skills/self-improvement/`
- 本次固定 commit：[`20e64cec1529d9c371fdcc20c751b7ef10b68af7`](https://github.com/pskoett/pskoett-ai-skills/commit/20e64cec1529d9c371fdcc20c751b7ef10b68af7)
- `skills/self-improvement/` Git tree：`2e3f284e630e296b3b566a0f1803cf6c5fe4e5f3`
- `skills/pre-flight-check/` Git tree：`a80878805cc02454675e062fb711d5f5c3db1815`
- commit 时间：2026-06-12

研究逐个检查了该目录下的 `SKILL.md`、三个 storage templates、skill template、三个 shell
scripts、multi-agent hook setup、examples 和 OpenClaw 文件。为了判断它能否构成完整跨题机制，
接入结论还核对了同一 commit 的 repository README、`pre-flight-check/SKILL.md` 与其
`scripts/pre-flight.sh`。没有安装或执行任何 skill。

正式实验不能在容器内运行 `gh skill install` 或 `npx skills add`：这些命令依赖网络和 mutable
upstream。构建 benchmark image 时应从上述 commit vendor 指定目录、记录内容 hash，并在 run
manifest 中保存 repo、commit、subpath、enabled hooks 与 adapter profile。第一批 final
SkillBundle 还要记录 deterministic adapter transform id/hash 与 transformed bundle hash：transform
把 promotion target 改成 `.learnings/PROMOTED.md`，并实际移除 `extract-skill.sh` 与 automatic
extraction 指令。上游给出的安装 slug
`pskoett/pskoett-skills` 当前会重定向到 `pskoett-ai-skills`；实验仍以 commit SHA 为准。安装命令和
目录布局见 [`SKILL.md` 8–25 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L8-L25)。

## 它实际如何工作

### 1. Capture

上游把机制定位成被动积累层：记录 correction、knowledge gap、best practice、历史错误和 feature
request；正在发生、需要当场修复并验证的故障属于另一个 `self-healing` skill，而不是这里。
边界见 [`SKILL.md` 27–46 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L27-L46)。

存储是 repo root 下的 Markdown 文件：

| 路径 | 用途 | 是否属于本机制核心状态 |
|---|---|---|
| `.learnings/LEARNINGS.md` | corrections、knowledge gaps、best practices | 是 |
| `.learnings/ERRORS.md` | 命令、API、tool 等历史错误 | 是 |
| `.learnings/FEATURE_REQUESTS.md` | 用户提出但尚不存在的能力 | 是 |
| `.learnings/HEALS.md` | 配套 `self-healing` 的已验证修复 | 否；第一批不安装 `self-healing` |

初始化路径与模板要求见 [`SKILL.md` 48–62 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L48-L62)。
条目带 ID、时间、priority、status、area、summary、details、suggested action 和 metadata；它不是
一个由代码强制校验的数据库 schema，格式正确性主要靠 agent 遵守 instructions。

### 2. Reminder hooks

完整 upstream profile 有两个 opt-in hooks：

| Hook | 脚本 | 行为 |
|---|---|---|
| `UserPromptSubmit` | `activator.sh` | 每个 prompt 都注入约 50–100 tokens 的学习评估提醒 |
| `PostToolUse`, matcher `Bash` | `error-detector.sh` | 检查 shell 输出的错误 pattern，命中后注入“考虑记录错误”的提醒 |

配置和事件见 [`SKILL.md` 397–449 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L397-L449)。
Activator 的完整行为只是输出 reminder，见
[`activator.sh`](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/scripts/activator.sh#L1-L20)。
Error detector 使用 `jq` 或 `python3` 解析 stdin JSON、匹配固定字符串，然后输出
`hookSpecificOutput.additionalContext`；它不修改 `.learnings/`，见
[`error-detector.sh` 23–100 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/scripts/error-detector.sh#L23-L100)。

在 Agent Memory Lab 里，一个 CodingTask 的后续 Attempts 是同一 session 的新 turns，所以
`UserPromptSubmit` 很可能每个 Attempt 都触发。这不是重复 setup，而是预装 hook 的正常 runtime
cadence；每次注入造成的 token、latency 和行为影响都属于 mechanism cost。

### 3. Retrieval / reuse

这个 skill 没有自动 query API。它要求 agent 在 major task 前、feature 完成后或处理相关 area 时
回看 `.learnings/`，并用 `grep` 搜索相似条目、链接重复项和提高 priority。也就是说 retrieval 是
agent-driven file discovery。若下一 CodingTask 没读旧条目，说明该机制的 discoverability 或
retrieval guidance 不够好；harness 只能记录 read evidence，不能代读。

但 upstream 对完整 outer loop 的说明更严格：repository README 把 `self-improvement` 标成
`Bridge (capture)`，把 `pre-flight-check` 标成 `Bridge (surface)`；后者的 SKILL.md 明确说明没有
session-start scan 时，新的 session 看不到累积 `.learnings/`。因此第一批 production profile 使用
`SelfImprovementLoopMemory = self-improvement + pre-flight-check`。如果以后要原样只装用户给出的
单个目录，应另名 `SelfImprovementStandaloneMemory` 并作为 capture-only diagnostic，不能与完整
capture/store/retrieve mechanisms 使用同一个名称。

这里的 “surface” 仍不是把 memory 正文自动塞给模型：当前 `pre-flight.sh` 只输出 entries/errors/
promotion-ready 等 counts 与提醒，再由 Agent 决定是否读取 `.learnings/`。所以 retrieval activation
仍是 mechanism 行为，harness 不替它筛选或注入事实。

来源：[`README.md` 的 two-loop 分工](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/README.md#L142-L197)、
[`pre-flight-check/SKILL.md`](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/pre-flight-check/SKILL.md#L1-L28)。

### 4. Promotion 与 skill extraction

上游允许把广泛适用的 learning distill 成短规则，写入 `CLAUDE.md`、`AGENTS.md` 或
`.github/copilot-instructions.md`；具体目标和步骤见
[`SKILL.md` 190–217 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L190-L217)。
重复 pattern 的正式 promotion threshold 是：至少出现三次、跨至少两个 tasks、位于 30 天窗口，
见 [`SKILL.md` 274–288 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/SKILL.md#L274-L288)。

它也带 `extract-skill.sh`，可在默认 `./skills/<name>/SKILL.md` 创建新 skill；脚本允许
`--output-dir`，实际文件创建见
[`extract-skill.sh` 153–190 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/scripts/extract-skill.sh#L153-L190)。
这是 maintenance 路径，不是每题必触发的 capture 路径，但所有写入都必须进入 observer 和 audit。

## 模型、网络与运行依赖

- Hook scripts 本身不调用 LLM，不访问网络，也不需要 sidecar。
- 它们使用本地 `bash`、`cat`、`grep`，error detector 优先用 `jq`，否则用 `python3`。
- “判断什么值得写、总结成什么、是否复用”由 CodingAgent 的现有 model turn 完成，因此没有独立
  `MechanismModelGrant`；它造成的额外 tokens 记在正常 Attempt usage 中。
- `gh` / `npx` 只属于安装路径，不应出现在正式 run。
- `extract-skill.sh` 会写文件，但不会自行联网或调用模型。

## Claude Code / Codex 兼容性

上游声称两个 agent 都可使用相同脚本，但 renderer 不同：

- Claude Code：project `.claude/settings.json`，事件 `UserPromptSubmit` 与
  `PostToolUse(Bash)`；
- Codex CLI：project `.codex/hooks.json`；上游文档仍写旧的
  `[features] codex_hooks = true`/experimental 表述。

配置矩阵见
[`hooks-setup.md` 8–28 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/references/hooks-setup.md#L8-L28)，
Claude 配置见 [30–66 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/references/hooks-setup.md#L30-L66)，
Codex 配置见 [68–112 行](https://github.com/pskoett/pskoett-ai-skills/blob/20e64cec1529d9c371fdcc20c751b7ef10b68af7/skills/self-improvement/references/hooks-setup.md#L68-L112)。

当前官方 Codex 文档已经把 hooks 列为正式 lifecycle surface，默认启用；canonical feature key 是
`features.hooks`，`features.codex_hooks` 只是 deprecated alias。官方文档也确认
`UserPromptSubmit`、`PostToolUse`、`SessionStart`、`additionalContext` 与 project trust，但非 managed
command hook 在运行前需要信任其精确 hash。adapter 必须跟随 pin 住的 Codex version/官方 contract，
不能照抄 upstream 已过期的 flag。来源：
[Codex Advanced Configuration](https://developers.openai.com/codex/config-advanced#hooks)、
[Codex Hooks](https://learn.chatgpt.com/docs/hooks)。

“上游声称兼容”仍不能替代 Agent Memory Lab 的 pinned-CLI feasibility check。正式启用某个 Agent 前
仍须验证：skill discovery path、project trust、实际 hook event 名称、payload、context injection、
每 Attempt 的 cadence 和 container 内路径。如果 Codex hook contract 没通过，就不能把静默 fallback
和 full-hook Claude profile 放进同一 head-to-head 结论；应先做 Claude-only batch，或把 fallback
定义成单独 Variant。

## 映射到现有 MemoryIntegrationPoints

核心 profile 不需要增加 runtime event bus，也不需要 harness 的 `after_attempt()`：所有 runtime
行为都由 CodingTask 开始前安装好的 skill、hooks 和 writable state 驱动，符合 setup-only 模型。

| 上游组成 | Agent Memory Lab contribution | 接入方式 |
|---|---|---|
| 固定版本的整个 `self-improvement/` 目录 | `SkillBundle` | read-only 安装到所选 agent 可发现的位置；记录 source SHA/hash |
| `.learnings/` 与三个初始 templates | `MemoryStateMount` | repo-visible、可写；跨 CodingTasks 保留，跨 BenchmarkRuns 隔离 |
| task 开始先回看旧 learnings、按 upstream skill 执行 | `AgentInstructions` | stable managed block；Claude/Codex renderer 分别落到其 instruction source |
| pinned `pre-flight-check/` | `SkillBundle` | 与 capture skill 一起只读安装 |
| `SessionStart` pre-flight scan | `AgentHookBundle` | 扫描 `.learnings/`，把 counts/signals 注入新 CodingTask session |
| `UserPromptSubmit` activator | `AgentHookBundle` | setup 时注册；之后由 agent runtime 每个 turn 触发 |
| upstream `PostToolUse(Bash)` detector | `AgentHookBundle` | contribution 使用 `ToolCategory.SHELL_COMMAND`；renderer 解析 native matcher |
| 标准 shell helpers | 不需要独立 `ToolBundle` | image contract 保证 `bash`，并记录 `jq/python3` availability |
| 外部服务 / 模型调用 | 不需要 `SidecarRequirement` | 上游 runtime 没有 sidecar 或独立 model call |
| `.learnings` 初始 headers | 不需要 `WorkspaceOverlay` | 作为 `MemoryStateMount` 的 deterministic initial files；若当前 type 不支持 seed，扩展该 contribution 的 initializer，而不是新增 touchpoint |

推荐 production adapter 名称：`SelfImprovementLoopMemory`；mechanism id 使用可版本化名称，例如
`pskoett_self_improvement_loop@20e64cec-full-hooks-v1`。只安装单个目录时才使用
`SelfImprovementStandaloneMemory`。不要只叫 `SkillMemory`，也不要把 upstream package
和实验 adapter 当成同一个概念。

## 需要 adapter 显式映射的 promotion 路径

`.learnings/` 很容易作为 durable state mount；但 upstream promotion 直接修改
`CLAUDE.md/AGENTS.md`，而正式机制比较通常会在下一 CodingTask reset candidate code。若什么都不做，
刚晋升的规则会随 code reset 丢失，benchmark 就没有忠实测试 upstream 的“durable rule”能力。

可选协议如下；design v7 已采用第 1 种，不能静默丢失：

1. **推荐：provider-neutral durable instruction fragment。** `MemoryStateMount` 再拥有一个
   `.learnings/PROMOTED.md`；adapter 的 `AgentInstructions` 把 upstream 的“写 CLAUDE.md/AGENTS.md”
   语义映射到该 fragment。下一 CodingTask 的 `build_coding_task_setup()` 读取 fragment，并由
   Claude/Codex renderer 注入新的 managed block。这样仍是 setup-only，也不需要新 touchpoint。
2. **若坚持原样直接写 provider file：** WorkspaceManager 必须只保留该 mechanism-own 的 managed
   block，并在 code reset 时与 benchmark 原始 instructions 安全合并。整份 instruction file 不能归
   mechanism 所有。
3. **若第一批禁用 promotion：** 必须把 Variant 命名成明确的 partial profile，例
   `pskoett_self_improvement_capture_only`，不能声称它就是完整 upstream mechanism。当前推荐 profile
   保留 promotion，但通过 hash-recorded transform 重定向目标；只禁用 automatic skill extraction。

已采用第 1 种。它深化现有 `MemoryStateMount + AgentInstructions`，不增加通用 callback 或新的
integration point。新 skill extraction 同理可以以后用 durable extracted-skill state + 下一题
`SkillBundle` 重建；第一批 final bundle 已通过 hash-recorded transform 移除 helper/相关指令，
manifest 同时明确 `skill_extraction_enabled=false`。

## 实验公平性与安全风险

1. **Hook overhead 是机制的一部分。** Activator 每个 prompt 都触发且没有 prompt matcher；必须统计
   其 tokens、latency 与 hook invocation count，不能从 cost 中扣掉。
2. **Error detector 可能误报。** 它按字符串匹配 `Error:`、`failed`、`TypeError` 等，即使命令最终
   exit 0 也可能注入提醒。这是 upstream 行为，不能为实验方便偷偷“修聪明”。
3. **Raw learning 可能污染或泄漏。** `.learnings` 可保存完整错误、路径和 feedback；只允许 agent
   看过的 public information，最终由 MemoryAudit 检查 hidden-test、credential 和跨 run 污染。
4. **Promotion/extraction 会改更多路径。** 这些路径必须事先声明为 mechanism-owned 或 candidate
   code；未声明写入不能被悄悄保留。
5. **Hook scripts 必须只读。** SkillBundle mount 为 read-only，避免 agent 修改 detector 后影响后续
   CodingTasks；只有声明的 MemoryState writable。
6. **不要自动补写。** 未观察到 `.learnings` write/read 不使 run invalid；这正是 mechanism 的
   capture/retrieval 成功率诊断信息。
7. **不要和 `self-healing` 捆绑。** 第一批只为 capture skill 配它的只读 retrieval companion
   pre-flight-check；额外安装 self-healing 会改变错误处理行为，构成另一个 complete mechanism。

## 第一批 adapter 的建议 setup plan

```text
SelfImprovementLoopMemory.build_coding_task_setup(context)
→ SkillBundle(transformed final bundle from pinned self-improvement + pre-flight-check trees, read-only)
→ MemoryStateMount(
     .learnings/,
     initializer = deterministic templates + PROMOTED.md,
     durable within BenchmarkRun,
   )
→ AgentInstructions(review prior learnings; map promotion to durable fragment)
→ AgentHookBundle(
     SessionStart -> pre-flight.sh,
     UserPromptSubmit -> activator.sh,
     PostToolUse(ToolCategory.SHELL_COMMAND) -> error-detector.sh,
   )
```

每个 CodingTask setup 一次。所有 Attempts 复用这份 frozen setup；hooks 在 turns/tool events 上运行，
agent 在正常 workspace 中读写 memory。下一 CodingTask 生成新 plan 时保留 `.learnings` 与 promoted
fragment，但不保留上一题 session、candidate code 或 hook process。

## 接入前验收清单

- [ ] source commit、两个 subpaths、tree hashes、adapter profile 写入 manifest；
- [ ] SkillBundle files 和 hook scripts 在 container 内只读；
- [ ] `.learnings/` 三个模板只初始化一次，下一 CodingTask 不覆盖已有内容；
- [ ] Claude pinned version 的三个 hook cadence 与 context injection 已实测；
- [ ] Codex 只有在独立 contract check 通过后才进入正式 comparison；
- [ ] observer 能区分 skill read、memory read、memory write、hook injection 和 promotion write；
- [ ] all hook overhead 进入 Attempt token/latency/cost；
- [ ] promotion 在 reset policy 下仍能作为 MemoryState 保留；
- [ ] private evaluator 永远不把 hidden details 暴露给该 mechanism；
- [ ] run 结束后 audit `.learnings`、promoted fragment、instruction block 和 extracted skills；
- [ ] `none`、AIWikiNoRouter 与 SelfImprovementLoop 使用相同 Agent、RepositoryScenario、
  AttemptPolicy 和调度协议。
