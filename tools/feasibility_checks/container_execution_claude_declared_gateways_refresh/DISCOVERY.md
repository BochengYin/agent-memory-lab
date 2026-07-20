# Claude Code 2.1.185 declared-gateways OAuth discovery

## 状态与边界

> **历史上下文（D48/D49）**：本文件保留 pre-D50 的 credential-free discovery、一次
> sanitized materialization finding，以及由旧 v3 observation window 暴露的问题。它不是
> current OAuth feasibility pass，也不是现行执行说明。当前 retained gates 是 Claude v5 与
> Codex v3；二者只允许从预先 enrollment 的 project Keychain `READY` 开始，不包含 login、
> browser handoff、device authorization 或 implicit enrollment。Claude v4/Codex v2 只作
> historical provenance，不能进入 current runtime lock。旧 `live_check.py` acknowledgement
> 已退役并在 UI、Docker、OAuth、模型调用之前固定拒绝。

本文件记录的历史检查对象固定为：

- provider image content ID：`sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc`
- image platform：`linux/arm64`
- first-party package：`@anthropic-ai/claude-code@2.1.185`
- executable：`/usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe`

所有动态探针都在一次性 container 中运行，并同时使用 `--network none`、只读 rootfs、空 tmpfs
`HOME`/workspace/credential directory、`--cap-drop ALL`、`no-new-privileges`；没有 host mount，没有
转发宿主环境变量，没有读取或复制宿主 credential，没有启动 `auth login`，也没有发模型请求。

证据等级：

- **直接**：pinned CLI 的 `--help` 或 credential-free 命令实际输出。
- **静态**：只读检查 pinned first-party executable 中与命名函数相邻的实现，不把单独字符串出现视为行为证明。
- **未证明**：必须由真实、经授权 OAuth/materialization/model traffic 才能回答的 gate。

## 结论摘要

| 问题 | D48/D49 当时的结论 | 证据 | 置信度 | current READY-only gate 仍需证明 |
| --- | --- | --- | --- | --- |
| Linux 订阅登录入口 | `claude auth login --claudeai`；`--claudeai` 是默认模式 | CLI help（直接） | 高 | 是：未启动登录，尚未观察 URL/code/browser/callback sequence |
| credential basename | `<CLAUDE_SECURESTORAGE_CONFIG_DIR>/.credentials.json` | pinned executable 中 secure-storage path builder（静态） | 高 | 是：尚未观察真实 materialization 后的 owner/mode/write behavior |
| OAuth JSON shape | top-level `claudeAiOauth`；non-empty access/refresh、positive numeric expiry 与 non-empty scopes 必需，`subscriptionType`/`clientId` 只作可缺席的 observational metadata | pinned executable（静态）+ 官方 CLI materialization 的 sanitized presence finding（真实） | 高 | shape finding 已确认；仍需 refresh/write/route 全链 pass |
| model base URL | `ANTHROPIC_BASE_URL` 优先，其次 `CLAUDE_CODE_API_BASE_URL`，默认 `https://api.anthropic.com` | pinned executable 中 base-URL resolver（静态） | 高 | 是：尚未以真实 model request 证明 path、proxy route 和无 direct route |
| Claude subscription authorize | `https://claude.com/cai/oauth/authorize`（host `claude.com`） | pinned executable endpoint table（静态） | 中高 | 是：浏览器可能经历额外 redirect host，未做流量观测 |
| token exchange / refresh | `https://platform.claude.com/v1/oauth/token`（host `platform.claude.com`） | pinned executable 的 refresh function 与 endpoint table（静态） | 高 | 是：未触发真实 refresh，静态实现不能替代实际 route 证据 |
| forced-expiry mutation | 只在 quiescent tmpfs store 中替换 `claudeAiOauth.accessToken` 并把 numeric `expiresAt` 设为过去；保留 refresh material | pinned executable 的 expiry/refresh/save path（静态）+ 安全约束 | 中高 | 是：真实请求、write behavior 和 token rotation 尚未证明 |
| session continuity arguments | 首次 `--session-id <uuid>`；后续 `--resume <same-uuid>`；不得使用 `--fork-session` | CLI help（直接） | 高 | 是：尚未跨两个真实 Attempts 证明 provider-side continuity |
| credential confinement evidence | 当时的 Claude v4 修正：只在同一 agent-uid force-expire action 的原子 quiescent window 比较 noncredential roots；另由 Docker storage topology 与 bounded known-secret scan 提供独立证据 | 已复现的 v3 反例 + executable v4 contract tests + credential-free Docker inspect | 高 | 是：该语义已继承到 current Claude v5，仍需 v5 READY-only live envelope 全链通过 |

## 1. 历史 enrollment discovery：官方 Linux browser/code-assisted materialization 入口

Pinned CLI 给出的 subscription 登录命令是：

```bash
claude auth login --claudeai
```

`claude auth login --help` 对 `--claudeai` 的原文语义是使用 Claude subscription，且为默认值；
`--console` 是 Anthropic Console/API usage billing 的另一条路径，不能与 subscription flow 混用。因此正式
Claude subscription bootstrap 应显式带 `--claudeai`，避免默认值随版本变化时产生歧义。

这里能确认的是**官方 CLI 入口**，不能确认 pinned Linux build 接下来一定采用哪一种 URL/code 展示、是否尝试
自动打开浏览器、callback 如何返回 container，以及完整 redirect host 集合。本次授权明确禁止启动 login，
所以这些行为必须保留为 credential-bearing gate，不能由 help 文本或静态字符串补猜。

另外两条边界已经明确：

- `claude setup-token` 的 help 只说明它生成 long-lived authentication token；冻结规范明确禁止用它替代
  forced-refresh 证据。
- `--bare` 的 help 明确写明不会读取 OAuth/keychain，只接受 API key/provider-specific credentials；正式
  subscription OAuth check 不能使用 `--bare`。

**D48/D49 当时的真实 OAuth gate：**在 disposable Linux container 中启动一次上述命令，仅把经过清洗的
prompt kind、是否出现 browser/code-assisted handoff、退出状态和 host counters 写入 evidence；不得记录 URL
query、authorization code、token 或 provider 原始输出。D50 之后，这项交互只属于独立
`project_oauth_enrollment/live_enroll.py`，不再属于 CodingTask、H2 或 formal execution；后续两个 Attempts
必须从 `READY` 完全 headless 地运行。

为实现上述 gate，又对同一 pinned executable 做了无网络只读 builder inspection。`buildAuthUrl` 固定追加
`code=true`、pinned subscription `client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e`、
`response_type=code`、manual callback、scope、`code_challenge`、`code_challenge_method=S256` 与 `state`；
manual input 以 `authorization-code#state` 拆分。调用链证明固定的无参数 `--claudeai` flow 没有设置
`inferenceOnly` 或 `oauthClient`，所以它使用 builder 的 exact union scope set：`org:create_api_key`、
`user:profile`、`user:inference`、`user:sessions:claude_code`、`user:mcp_servers`、`user:file_upload`。
这是 pinned 2.1.185 官方 subscription flow 的实际 authorize shape；不能把它描述成 inference-only 或
Console route，也不能任意增减 scope。因此 free contract parser 只接受这个 client/scope/query shape；
`orgUUID`、`login_hint`、`login_method` 或其他额外字段即使存在于通用 builder 的可选分支，也不属于本检查
固定的无参数 `--claudeai` flow，必须 fail closed。
这仍是静态 implementation evidence；只有真实 prompt 与该 parser 精确匹配后，才能确认 live gate。

## 2. 空 credential store 的 path 与 shape

### 路径契约

Pinned executable 的 secure-storage resolver 先读取 `CLAUDE_SECURESTORAGE_CONFIG_DIR`，并把固定 basename
`.credentials.json` join 到该目录。因此 harness 应显式、同时设置：

```text
CLAUDE_CONFIG_DIR=/credential-store/.claude
CLAUDE_SECURESTORAGE_CONFIG_DIR=/credential-store/.claude
```

由此得到唯一 credential path：

```text
/credential-store/.claude/.credentials.json
```

credential-free status probe 与当前 Agent runtime 把两项固定到同一个 per-CodingTask tmpfs directory，
目的不是宣称二者语义相同，而是把 CLI config、session state 和 plaintext Linux secure storage 一并限制在
可销毁边界内。不能依赖未显式配置时的 `$HOME` fallback，也不能把 macOS Keychain 当作可导出的文件来源。

### 空 store 探针

credential-free 探针把两项环境变量都设为一个空的 `/credential-store` tmpfs，然后运行：

```bash
claude auth status --json
```

固定输出为：

```json
{
  "loggedIn": false,
  "authMethod": "none",
  "apiProvider": "firstParty"
}
```

退出码为 `1`。命令没有创建 `.credentials.json`，但创建了下列非 credential state：

```text
.claude.json                                      regular file, mode 0600
backups/                                          directory, mode 0755
backups/.claude.json.backup.<timestamp>           regular file, mode 0600
```

因此“空 store”不能定义为目录在 `auth status` 后仍完全无文件；正确判据是
`<CLAUDE_SECURESTORAGE_CONFIG_DIR>/.credentials.json` 不存在，且 auth status 为 `loggedIn=false`。
正式 check 应在 CLI 启动前由 harness 创建 agent-owned、mode `0700` 的 store directory，而不是接受 CLI
自行创建目录时观察到的宽松默认 mode。

### D61 reusable project-source materialization boundary

真实失败回溯与一个 `--network none`、synthetic-token 探针共同证明：Claude Code 2.1.185 在
`claude auth login --claudeai` 未成功时也会把 `.claude.json` 与 `backups/` 写入
`CLAUDE_CONFIG_DIR`。reusable materializer 在 login 前要求 secure credential root 为空，并在成功后要求
该 root 精确只含 `.credentials.json`；若 config 与 secure storage 共用目录，即使 provider login 成功也会因
ordinary sidecar 混入而被拒绝。

因此 D61 只对 READY project-source materialization subprocess 固定：

```text
CLAUDE_CONFIG_DIR=/home/agent/.claude
CLAUDE_SECURESTORAGE_CONFIG_DIR=/credential-store/.claude
```

synthetic failure check 必须观察到 ordinary sidecar 只出现在前者、secure root 仍为空。official enrollment、
credential-free status probe 与 Agent runtime 的既有环境不由该窄修订改写；后两者产生的 state 仍受
per-CodingTask tmpfs destruction 与 v5 noncredential-root scan 约束。Codex 的环境、Keychain item 与
`.codex` store 均保持不变。

### 静态 credential shape 与 sanitized live materialization finding

Pinned executable 的 OAuth save path 写入 top-level `claudeAiOauth` object，并读取/写入这些字段：

```text
accessToken
refreshToken
expiresAt
scopes
subscriptionType
rateLimitTier
clientId
```

401 recovery path 也从 credential store 重新读取 `claudeAiOauth`。上述列表是 Claude Code `2.1.185`
pinned-version 的读写 vocabulary，不表示每个字段都必然 materialize，也不应外推到其他版本。

本次经授权的官方 CLI materialization 只保留 fixed-schema presence booleans，没有返回 OAuth 值、原始
credential document 或 token-derived fingerprint。该 sanitized live finding 证明 `subscriptionType` 可以
缺席，因此 materialization contract 固定为：

- `accessToken` 与 `refreshToken` 必须是 non-empty strings；
- `expiresAt` 必须是 positive numeric expiry；
- `scopes` 必须是 non-empty array，且每项都是 non-empty string；
- `subscriptionType` 与 `clientId` 只作为 retained observational metadata，允许存在或缺席；其缺席不能判定
  materialization failure。

正式 parser 遇到上述必需字段缺失或类型不符时仍必须 fail closed。credential file 的 owner/mode、
symlink/regular-file/hard-link/stat identity、bounded shape、secret scanner、tmpfs confinement、host-source
absence 与 network isolation 要求均不变。未知字段必须原样保留，不能静默删除或套用猜测 schema；可选字段存在
时保留原值，缺席时不得由 harness 补写。

**D48/D49 当时的真实 OAuth gate：**证明官方 login 只在 disposable enrollment tmpfs store 内产生
credential；记录 fixed-schema 的存在性、owner/mode、generation/change booleans，不返回 token、
token-derived fingerprint、原始 JSON 或文件内容；同时证明宿主来源未被读写。Current CodingTask 只从
project Keychain `READY` materialize 到自己的 tmpfs store，不得重新登录。

## 3. model endpoint 与 base URL override

Pinned executable 的 base-URL resolver 等价于：

```text
ANTHROPIC_BASE_URL
  || CLAUDE_CODE_API_BASE_URL
  || https://api.anthropic.com
```

因此 declared model reverse proxy 的首选 override 是 `ANTHROPIC_BASE_URL`。第二个变量虽然在 pinned
implementation 中是 fallback，但没有必要把 internal-looking alias 固化为正式接口。默认 model host 是
`api.anthropic.com`。

这项发现只证明 base selection，不证明所有 model method/path、streaming、usage 和 retry 都经过 override。
尤其不能把 `ANTHROPIC_BASE_URL` 当作 OAuth endpoint 也被重写的证据：token endpoint 是另一套常量，冻结规范
要求 model reverse proxy 与 OAuth HTTPS egress proxy 分别声明、授权、计数和 seal。

仅在 executable 中发现某个 OAuth-related environment variable 的字符串，不足以冻结一个 OAuth base-URL
override。当前没有 credential-free 证据表明 Claude Code 2.1.185 提供受支持的、与 model base URL 对称的
OAuth base override；正式 topology 应把 OAuth gateway 作为受限 HTTPS egress/CONNECT surface，并由真实
refresh traffic 验收兼容性。

**真实 OAuth/model gate：**一个经授权、tool-free 的最小 model turn 必须证明 request 到达 model gateway、
没有 direct provider route，并以 sanitized method/path counters 证明实际 endpoint；本 discovery 没有发出该
请求。

## 4. OAuth authorize、callback 与 refresh hosts

Pinned first-party executable 的 endpoint table 包含：

| Flow/role | Exact URL | Host | 当前可作何结论 |
| --- | --- | --- | --- |
| Claude subscription authorize | `https://claude.com/cai/oauth/authorize` | `claude.com` | `--claudeai` 的静态 authorize candidate |
| Console authorize | `https://platform.claude.com/oauth/authorize` | `platform.claude.com` | 仅 `--console` 路径；不能拿来代表 subscription authorize |
| token exchange / refresh | `https://platform.claude.com/v1/oauth/token` | `platform.claude.com` | pinned refresh function 对该 URL 发 POST；实际流量仍需证明 |
| success page | `https://platform.claude.com/oauth/code/success?app=claude-code` | `platform.claude.com` | browser completion surface candidate |
| manual callback | `https://platform.claude.com/oauth/code/callback` | `platform.claude.com` | manual-code callback candidate |
| Claude AI origin | `https://claude.ai` | `claude.ai` | endpoint table 的 origin；不等于一定发生 request |
| client metadata | `https://claude.ai/oauth/claude-code-client-metadata` | `claude.ai` | 静态 metadata endpoint candidate |

因此，针对 Claude subscription，当前能高置信度给出的**静态**分离是：

- authorize 起点：`claude.com`；
- token exchange/refresh：`platform.claude.com`；
- model API：`api.anthropic.com`，不属于 OAuth gateway。

上表是 Claude Code `2.1.185` 的 pinned-version implementation detail，不是跨版本 provider contract。
它还不是可以直接冻结的完整 allowlist。浏览器可能在 `claude.com`、`claude.ai` 与
`platform.claude.com` 之间 redirect；container 也可能读取 client metadata。只有实际 browser-assisted
bootstrap 和 headless refresh 的 sanitized CONNECT/host counters 才能区分“常量存在”与“网络确实使用”。

**真实 OAuth gate：**分别记录 authorize bootstrap 与 Attempt-2 refresh 的 exact host/port counters；
OAuth gateway 必须 deny 任何未声明 host，model gateway 必须看不到 token request，并且 container 没有 direct
provider/general-Internet route。若 exercised host 集合与上表冲突，应暂停并报告 pinned-version evidence，
而不是扩大为 general-purpose proxy。

## 5. 可安全强制 expiry 的语义

forced refresh 只能在 Attempt 之间、provider process 已退出且 store quiescent 时进行。Pinned executable
给出了比单独字段名更强的静态证据：expiry predicate 在 `expiresAt !== null` 时判断
`Date.now() + 300000 >= expiresAt`；为真时 refresh path 使用 `refreshToken` 调用 token function；该 function
向 endpoint table 的 `TOKEN_URL` 发出 POST；成功结果以
`expiresAt = Date.now() + expires_in * 1000` 保存回 store。由此可知该 pinned version 使用 epoch
milliseconds，并在到期前五分钟进入主动 refresh path。

expiry predicate 与 refresh 调用链仍是 Claude Code `2.1.185` 的 implementation detail，而不是实际
refresh 网络/文件行为证据；credential 必需/可选字段边界则已有上述 sanitized live materialization finding。
下一版 disposable check 采用以下 fail-closed mutation；refresh 行为本身仍是**待真实 OAuth 验证的验收方案**：

1. 在 container 内以 agent uid 打开固定 `.credentials.json`；拒绝 symlink、非 regular file、多 hard-link、
   owner/mode/size 不符或 read 前后 identity/metadata 改变。
2. 严格解析 top-level object 与 `claudeAiOauth`；要求 non-empty `accessToken`、non-empty `refreshToken`、
   positive numeric `expiresAt` 和 non-empty `scopes`。`subscriptionType`、`clientId` 只记录 sanitized
   presence observation，允许存在或缺席；必需 schema 不符立即停止。
3. 只把 `claudeAiOauth.accessToken` 替换为固定、非 secret、非空且 provider 必然不接受的 sentinel，并把
   `claudeAiOauth.expiresAt` 设为正数但明确早于当前时间的 epoch-millisecond value（例如 `1`）。不能设为
   `null`，因为 pinned expiry predicate 对 `null` 明确返回 false。mutation 必须从完整 parsed document
   read-modify-write；除这两个明确字段外，`refreshToken`、`scopes`、所有未知字段及所有可选字段保持逐值不变，
   可选字段原先缺席时继续缺席，不得重建 allowlisted subset。
4. 在同一目录创建 exclusive temporary regular file，使用 private mode，写完并 fsync 后 atomic rename，再
   fsync directory；compare 也必须针对完整 document，不能添加、删除或归一化未知/可选字段。任何失败都不启动
   下一 Attempt。不得把 JSON 送回 host Python 或 run records。
5. 同一个 agent-uid action 在 mutation 前后分别取得 `/home/agent`、`/workspace`、`/tmp` 的 exact
   snapshot，并要求二者相等。这个窗口必须在 Attempt 1 close barrier 已完成且 grant 为 `REVOKED` 后开始，
   并在 Attempt 2 进入 `ACTIVE` 前完成；不得把 bootstrap、Attempt 1 或 Attempt 2 的正常 session/cache/
   workspace writes 纳入 equality 判据。
6. 只向 evidence 返回 fixed-schema booleans/counters，例如 `forced_expiry_applied=true`、credential generation
   是否改变、refresh endpoint request count；不返回 token、token 前后片段、hash/fingerprint 或原始 provider
   output。

同时替换 access token 与 expiry 的原因是提供 fail-closed 双重保证：pinned implementation 应因过去的
`expiresAt` 在 model request 前主动 refresh；即使运行行为偏离静态实现，旧的仍有效 access token 也不能让
第二个 Attempt 绕过 refresh。这个双重 mutation 只保留 refresh capability，不复制或暴露 refresh secret。

当前仍未证明：

- 静态 expiry predicate 与主动 refresh path 是否在真实 subscription credential 上按预期执行；
- refresh POST 是否确实只经 OAuth gateway 到达 `platform.claude.com/v1/oauth/token`；
- 成功后 access token、expiry、refresh token 分别如何变化；
- mutation 后第二个 `--resume` Attempt 是否成功。

所以正式 check 必须同时要求 OAuth gateway 的 refresh traffic、第二个 model turn 成功、credential store
generation 变化、records 无 secret，以及 current v4 的三类 confinement evidence：

1. 上述同一 action 的 force-expire pre/post equality；
2. runtime Docker inspect 证明 Agent rootfs read-only、声明的 writable tmpfs topology 精确、host mount
   不存在；
3. 对 `/home/agent`、`/workspace`、`/tmp` 执行 bounded known-secret scan，scan 完成且没有发现当时已注册的
   bootstrap/access/refresh secret encodings。

第三项只证明扫描时已知编码未出现，不覆盖瞬时、已删除或派生编码。bootstrap 与完整 Attempts 横跨期间，
这些 noncredential writable roots 出现正常 session/cache/workspace 变化是允许的，不能再写成 phase-wide
“store 外无写入”；缺少任一 v4 evidence 都不能把 gate 标为通过。

## 6. session resume arguments

Pinned CLI help 提供三组直接证据：

- `--session-id <uuid>`：为 conversation 指定合法 UUID；
- `-r, --resume [value]`：按 session ID 恢复 conversation；
- `--fork-session`：resume 时创建新的 session ID，而不是复用原 session。

因此一个 CodingTask 的 exact argument shape 应为：

```text
# Attempt 1：harness 生成并持有一个稳定 UUID
claude -p --session-id <coding-task-session-uuid> ... <initial-coding-task-input>

# Attempt 2..N：同一 container、同一 config/session store、同一 UUID
claude -p --resume <coding-task-session-uuid> ... <public-feedback>
```

正式实现不得使用 `--fork-session`；不得用 cwd-dependent 的 `--continue` 代替显式 identity；不得使用会禁止
持久化、从而无法 resume 的 `--no-session-persistence`。新的 CodingTask 必须生成新的 UUID 和新的 tmpfs
credential/session boundary，绝不能 resume 上一题。

CLI help 足以冻结参数选择，但不能证明 provider/session history 实际连续。真实 gate 必须在两个 Attempts 的
sanitized stream evidence 中看到相同 session ID，并用第二次响应对第一轮公开上下文的依赖做 contract check；
本 discovery 没有发模型请求。

## 可复现的免费探针

下面的命令只读取 pinned image，且不启动 login 或 model turn：

```bash
docker run --rm --pull never \
  --network none --read-only --user 10001:10001 --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --tmpfs /workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc \
  claude --help
```

同一 wrapper 还分别以 `claude --version`、`claude auth --help`、
`claude auth login --help` 和 `claude setup-token --help` 作为尾部命令运行；这些都是 help/version
路径，不会启动登录。

空 store probe 使用同样的安全 flags，另加一个空 tmpfs，并只运行 status：

这里为便于直接列出空 store shape，把两个目录变量都指向 tmpfs mount root；生产 check 应按第 2 节固定到
同一私有子目录。两者使用的是同一个 resolver contract。

```bash
docker run --rm --pull never \
  --network none --read-only --user 10001:10001 --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --tmpfs /workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --tmpfs /credential-store:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700 \
  --env HOME=/home/agent \
  --env CLAUDE_CONFIG_DIR=/credential-store \
  --env CLAUDE_SECURESTORAGE_CONFIG_DIR=/credential-store \
  sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc \
  claude auth status --json
```

Static inspection 只读 image 内的上述 first-party executable；受限检查点为 secure-storage 的
`NV`/`gdn`/`mkr`/`wse`、base URL resolver `VPa`、endpoint table `D6o`，以及 expiry/refresh path
`gX`/`INr`/`hX`。没有把 executable 或任何 credential 复制到 repository。单独的 URL/env 字符串
presence 仅用于定位，本文只有在相邻 resolver/save/read implementation 支持时才把它升级为静态结论。

## Current READY-only feasibility gates 与历史问题映射

Claude declared-gateways OAuth refresh 仍是 **OPEN**，但 D50–D53 已改变证据取得方式：
交互式 login 只在一次性 project enrollment 中发生；current Claude v5 gate、H2 与 formal execution
只能消费 `READY`。以下 discovery questions 仍有历史定位价值，但不得把第 1 项解释为每个 CodingTask
都可交互登录：

### D68：已复现的 gateway alias 根因与当前 evidence 状态

回查所有文件名带 `passed`、`repair`、`d63` 或 `d65` 的既有 Claude v5 retained artifacts 后，
其 envelope `status` 均为 `failed`；文件名不是 verdict，这些 artifacts 不能关闭 READY reuse、
H2 或 formal gate。失败时三个 sanitized route counts
`platform_claude_connect_count`、`api_anthropic_denied_count`、`other_denied_count` 均为零，
credential file 也不存在，说明失败发生在 provider 发出 CONNECT 之前。

根因已由不读取真实 credential 的 real-Docker synthetic-token probe 精确复现：reusable materializer
的 authoritative proxy URL 是 `http://oauth:8082`，而旧 Claude v5 live harness 给 gateway 分配了
动态 network alias `aml-claude-v5-oauth-<suffix>`，使 Agent 无法解析固定主机名 `oauth`。本地
CONNECT observer 同时证明 pinned Claude CLI 会经 `oauth` 发出精确
`CONNECT platform.claude.com:443`。

第一次修订把新 alias 常量加入 production 文件并由 live entrypoint 导入，但 source-digest guard
立即发现 production 24-file closure 从 locked `ab3a098…` 漂移为 current `f616e064…`，
`test_harness_source_digest_seam...` 按预期 RED；一次真实入口尝试也在 Docker create 前固定返回
`live_execution_failed`。该失败没有启动 Docker container/network，project OAuth source 保持
`READY`。

最终修订把 `src/agent_memory_lab/authentication/official_oauth.py` 恢复为冻结的 exact literal
`OAUTH_GATEWAY_URL='http://oauth:8082'`；host-only Claude v5 live entrypoint 使用 `urlsplit`
从该 authoritative URL 严格解析 hostname `oauth`，动态 suffix 仍只用于 Docker resource name。
D68 combined tests 8 项通过，production closure 恢复 `ab3a098…`。H2 与 production topology
原本已经使用 stable `oauth` alias。

这是纯 host-side live-harness 修订，全程没有 rebuild 或 retag；production image 仍为
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`。
D67 的 process-control/document-pipe/profile pins、7200 秒 Agent clock 与独立
`agent_phase_close_timeout_seconds` 均不变。修订后的 enrollment repair、READY reuse 与后续 live
evidence 尚未在本段宣称通过；只有新产生且 envelope `status=passed` 的 sanitized artifact 才能关闭
对应 gate。

1. 一次性 enrollment 中，`claude auth login --claudeai` 在 pinned Linux container 中实际提供的 browser/code-assisted handoff、
   redirect hosts、callback 和 clean exit。实现已提供 fail-closed relay contract：只接受
   `https://claude.com/cai/oauth/authorize`、拒绝 duplicate/unknown query fields，在 browser/provider
   relay 前把 state、PKCE-like 值和 authorization code 注册到 root-only scanner，并在登录后用实际
   access/refresh material 扫描所有 retained output/evidence。具体 RawIO 已固定为 isolated
   `docker exec --interactive ... claude auth login --claudeai`，但 synthetic contract tests 不替代本项真实观察。
2. Enrollment 导出的 project source 在每个 CodingTask 的 tmpfs 中实际 materialize 的 credential
   path、owner/mode/stat identity，以及
   D48 完整 credential transition 与 D49 v4 confinement evidence 全部通过。正常 provider session/cache/
   workspace state 可以写入声明的 noncredential tmpfs；不得再用从 bootstrap 到 Attempt 2 的 phase-wide
   root equality 代替 credential confinement。必需/可选字段边界已由 D48 的 sanitized finding 固定，不再把
   `subscriptionType` 或 `clientId` 缺席列为 open gate。
3. `ANTHROPIC_BASE_URL` 下真实 tool-free model request 的 exact method/path、streaming 和 usage route，且无
   `api.anthropic.com` direct route。
4. 强制 expiry 后实际请求的 token/refresh host 与 endpoint、credential generation 变化、refresh-token
   rotation semantics，以及第二个 Attempt 成功。
5. 两个 Attempts 使用同一显式 UUID 时的真实 provider session continuity，并且全程零交互。
6. 共享原子 grant 下 model 与 OAuth 两个逻辑 surface 各自的 ACTIVE → REVOKING → REVOKED close
   evidence、in-flight drain、无 late usage 转嫁，以及所有 logs/records 无 secret。实现使用一个 owned
   gateway deployment、两个独立 alias/port；cleanup 的两个逻辑 removal verdict 都依赖同一 deployment
   的 identity-verified removal。
7. 真实运行中 7200 秒 Agent clock、Attempt close clock、environment-close clock 分别触发各自 watchdog，且
   cleanup driver 被 reap、其输出被 drain，所有 disposable resources 均被证明不存在。

Current free substrate 与 READY-only live 入口不能混用证据等级：

```bash
# 真实 Docker topology/state/cleanup；明确不启动 OAuth 或模型
.venv/bin/python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_contract_check

# current v5：只复用预先存在的 READY；不登录、不显示 UI
uv run python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_check \
  --acknowledge-real-claude-two-tool-free-model-turns-with-project-oauth-reuse \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks
```

第一个入口成功只证明 disposable substrate，固定输出同时包含 `oauth_started=false` 和
`model_started=false`；它还逐 Attempt 实测 ACTIVE 时的 wrong method/path/authority denial，以及进入
REVOKING 后对 otherwise-allowed model/OAuth 新请求的立即拒绝、agent process quiescence、drain 与 seal。
历史 `live_check.py` 曾进行过经授权的真实 materialization 尝试；本文件只把其 sanitized presence finding 用于
关闭 D48 的 credential 必需/可选字段边界，并把可复现的旧 phase-wide root-equality 失败用于 D49 修订。
该入口现在固定返回 `historical_v4_live_check_retired`，不会打开 UI、Docker、OAuth 或模型。历史 Claude
v4 修正了 v3 的错误 observation window，但 v4 与 v3 都不得进入 current runtime lock；current retained
artifact 必须是 `agent-memory-lab.claude-oauth-refresh-live/v5`，并由
`ready_reuse_live_check.py` 从预先存在的 project Keychain `READY` 产生。这里没有把未完成的 refresh、
route、session、clock、confinement 或 cleanup 链误报为 OAuth feasibility pass；任何 feasibility run
也不能代替正式 `BenchmarkRun` 的 exact-manifest 授权。
