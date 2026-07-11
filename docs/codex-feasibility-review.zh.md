# Legacy Codex 可行性审阅 — Agent Memory Lab 设计草案 v0

> 这是 2026-07-11 在项目仍使用临时名称 `membench2` 时生成的历史审阅记录。
> 正文中的旧术语、schema 和 `membench-*` Docker identifiers 按原始证据保留；当前规范
> 以 [design.zh.md](./design.zh.md) 为准，不应从本文件复制 active naming。

- 日期：2026-07-11；codex-cli 0.144.1，model gpt-5.6-sol，effort medium
- 审阅对象：docs/design.zh.md v0 + 末尾 9 个可行性问题
- codex session：019f4ed5-df40-7c11-b587-84feee56beb1（存于 .context/codex-session-id，可续问）
- verdict：Feasible with changes（10 项必改，见文末）

---

我会先核对仓库内设计文档，再查 Claude Code 与 Codex 的官方 CLI 文档/实现细节。Codex 部分会使用 `openai-docs` skill，因为认证、headless flags 和容器行为属于易变的官方产品约束；无法由官方资料确认的点会明确标为 “unverified”。
[codex ran] /bin/zsh -lc "sed -n '1,240p' /Users/by/.codex/skills/.system/openai-docs/SKILL.md && sed -n '1,280p' docs/design.zh.md"
初步判断：关键风险不是“CLI 能否在容器里启动”，而是“API-only egress 是否真的可强制且可审计”、credential 隔离，以及把长期状态与容器生命周期混在一起。接下来我会把可验证的 flags、配置路径和 Docker Desktop 限制钉死。
[codex ran] /bin/zsh -lc 'node /Users/by/.codex/skills/.system/openai-docs/scripts/fetch-codex-manual.mjs'
[codex ran] /bin/zsh -lc "command -v codex || true
codex --version 2>/dev/null || true
codex exec --help 2>/dev/null | sed -n '1,240p'
command -v claude || true
claude --version 2>/dev/null || true
claude --help 2>/dev/null | sed -n '1,260p'"
# 可行性结论

**“整个 attempt 在 Docker 内运行”可行，但当前设计不可直接实现。必须改。**

核心阻塞不是 CLI，而是：

1. “agent 无网络、CLI 有网络”不能靠普通 Docker network 同时满足。
2. hidden tests 若预置在同一容器，agent 可以找到或执行它们。
3. credential 若直接放入 agent 进程环境，agent 可读取。
4. `per-arm venv`、workspace、memory 的生命周期没有被正式建模。
5. 当前包依赖规则“所有包只依赖 core，互不 import”不成立。

---

# 1. Claude Code CLI 在容器内 headless 运行

## 可行命令

当前本机验证版本：

```text
Claude Code 2.1.185
```

基本调用：

```bash
claude \
  --print \
  --output-format stream-json \
  --include-hook-events \
  --no-session-persistence \
  --dangerously-skip-permissions \
  --model claude-sonnet-... \
  "task prompt"
```

建议额外使用：

```bash
--max-budget-usd 5.00
--debug-file /artifacts/claude-debug.log
--setting-sources project
```

`--print` 是官方的 non-interactive 模式；`stream-json` 适合逐事件保存 transcript。[Claude CLI reference](https://docs.anthropic.com/en/docs/claude-code/cli-usage)

## API key

自动化首选：

```bash
docker run \
  --env ANTHROPIC_API_KEY \
  ...
```

但不要让真实长期 key 直接进入不可信 agent 环境。agent 能运行：

```bash
env
cat /proc/self/environ
```

更稳妥的是短期 token 或 harness-controlled gateway：

```bash
ANTHROPIC_BASE_URL=http://llm-gateway:8080
ANTHROPIC_AUTH_TOKEN=<attempt-scoped-token>
```

Claude Code支持 `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY` 和 `apiKeyHelper`。[Anthropic gateway configuration](https://docs.anthropic.com/en/docs/claude-code/llm-gateway)

## OAuth

可以在宿主机完成登录，再把 credential 注入容器，但：

- Claude OAuth credential 的稳定文件路径和格式：**unverified**。
- 不应把整个 `~/.claude` bind mount 进 benchmark。
- macOS Keychain credential 无法直接在 Linux container 使用。
- OAuth refresh 是否能在 read-only mount 下长期运行：**unverified**。

对于 CI/container benchmark，API key 或 gateway 明显比 OAuth 可控。

当前 CLI 还有：

```bash
claude setup-token
```

它能生成 long-lived subscription token，但其自动化使用、许可边界及容器内长期稳定性：**unverified**。

## 权限 flag

```bash
--dangerously-skip-permissions
```

只跳过 Claude Code 自己的 tool permission checks，不提供 OS 隔离。容器必须负责：

- filesystem mount 范围；
- capabilities；
- seccomp/AppArmor；
- PID/resource limits；
- network；
- read-only root filesystem。

建议：

```bash
docker run \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 8g \
  --cpus 4 \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g \
  ...
```

## 版本 pin

Dockerfile 不得安装 `latest`：

```dockerfile
ARG CLAUDE_CODE_VERSION=2.1.185
RUN npm install -g "@anthropic-ai/claude-code=${CLAUDE_CODE_VERSION}"
ENV DISABLE_AUTOUPDATER=1
```

还应在启动时记录：

```bash
claude --version
node --version
sha256sum "$(command -v claude)"
```

仅 pin npm version 不够；最终应 pin image digest。

---

# 2. 网络策略矛盾

## 普通 Docker 做不到你描述的语义

以下两种都不满足：

```bash
docker run --network none ...
```

CLI 无法访问模型 API。

```bash
docker run --network benchmark-net ...
```

agent 启动的 `curl`、Python、npm 等也拥有同一 egress。

Claude CLI 和它启动的 shell 通常是同一 UID、同一 network namespace。iptables 无法可靠区分“CLI 自己的 HTTPS”与“agent 调用的 HTTPS”。

## Docker Desktop for Mac 的限制

Docker Engine 位于 Linux VM 内。容器流量经 `com.docker.backend` 转发；macOS host 上没有可直接管理的容器 `docker0`。宿主机防火墙看到的主要是 Docker backend，不是易区分的单个容器流量。[Docker Desktop networking](https://docs.docker.com/desktop/features/networking/)

所以：

- 在 macOS 上直接写 host `iptables`：不适用。
- 进入 Docker Desktop VM 改 iptables：不稳定、非公开管理接口，不应成为 benchmark 基础。
- 按域名做 nftables：本身也不可靠；IP 会变化，CDN 会复用 IP，TLS SNI/DNS 都带来绕过问题。

## 可实施方案

建立 internal Docker network，只允许连接一个 harness-controlled LLM gateway：

```bash
docker network create --internal membench-attempt
```

拓扑：

```text
agent container ── internal network ── LLM gateway ── Internet/API
```

agent 容器没有默认 Internet route。gateway 单独拥有第二张可出网网卡。

Claude 配置：

```bash
ANTHROPIC_BASE_URL=http://llm-gateway:8080
ANTHROPIC_AUTH_TOKEN=<attempt-token>
```

Codex 对自定义 provider/base URL 的具体配置需按固定 CLI 版本验证；在完成该验证前是 **unverified**。

gateway 必须：

- 只接受需要的 API path/method；
- 不提供 CONNECT/general proxy；
- 拒绝任意目标 URL；
- 按 attempt token 授权；
- 记录 request metadata、usage、响应状态；
- 限制 body size/rate/budget；
- 持有真实 provider credential，agent 不持有。

即便如此，agent 仍可主动把文本放进合法 model request。这个设计保证的是“不能浏览一般 Internet”，不是信息流意义上的“完全无网络”。

Claude 官方列出的网络目的地包括 `api.anthropic.com`，以及 telemetry/error-reporting 域名。不要放行 telemetry；禁用或接受其失败。[Claude corporate proxy](https://docs.anthropic.com/en/docs/claude-code/corporate-proxy)

---

# 3. Codex CLI 在容器内

当前本机验证版本：

```text
codex-cli 0.144.1
```

## headless 命令

```bash
codex exec \
  --cd /workspace \
  --json \
  --output-last-message /artifacts/final.txt \
  --dangerously-bypass-approvals-and-sandbox \
  --ignore-user-config \
  --strict-config \
  -
```

prompt 从 stdin 输入。`--json` 输出 JSONL。

官方说明 `--dangerously-bypass-approvals-and-sandbox` 只适用于外部已经隔离的 runner。[Codex CLI reference](https://developers.openai.com/codex/cli/reference)

如果不关闭 Codex 内层 sandbox：

```bash
codex exec \
  --sandbox workspace-write \
  -c sandbox_workspace_write.network_access=false \
  ...
```

但这里存在重要问题：Codex 主进程仍需访问 OpenAI，tool subprocess 的网络是否在当前容器/kernel组合下确实被阻止，必须做 integration test，不能只相信配置。官方配置项确实存在。[Codex configuration reference](https://developers.openai.com/codex/config-reference)

外层容器已经正确隔离时，可使用：

```bash
--dangerously-bypass-approvals-and-sandbox
```

避免 nested sandbox 对不同 kernel/seccomp 环境产生偏差。

## API key 登录

官方方式：

```bash
printenv OPENAI_API_KEY | codex login --with-api-key
```

自动化不应假设仅设置 `OPENAI_API_KEY` 就一定被每个 CLI 版本直接采用；镜像构建或 entrypoint 中显式执行 login 更稳定。[Codex authentication](https://developers.openai.com/codex/auth)

## ChatGPT OAuth credential

Codex credential 可位于：

```text
$CODEX_HOME/auth.json
```

默认：

```text
~/.codex/auth.json
```

可在宿主机登录后复制或只挂载这个文件。官方明确说明它包含 access tokens，应视为密码。[Codex authentication](https://developers.openai.com/codex/auth)

配置：

```toml
# $CODEX_HOME/config.toml
cli_auth_credentials_store = "file"
```

不要挂载整个宿主 `~/.codex`；否则会污染 benchmark：

- `config.toml`
- AGENTS/global instructions
- skills/plugins
- session state
- hooks
- cached state

创建最小化容器目录：

```text
/run/codex/
├── auth.json
└── config.toml
```

然后：

```bash
CODEX_HOME=/run/codex
```

如果 `auth.json` 需要 refresh，read-only mount 可能失败。refresh 写回行为和频率：**unverified**。

## 网络

与 Claude 相同：CLI 和 tool subprocess 共享容器网络，单靠 Codex flag 不是 benchmark-grade enforcement。应使用 internal network + provider-specific gateway。

---

# 4. 容器粒度与持久状态

## 不要 per-arm 长驻容器

长驻容器会产生不可控隐状态：

- `/tmp`
- `$HOME`
- CLI caches
- daemon/background process
- shell history
- process tree
- package caches
- leaked environment
- agent session state

这些都会成为未经声明的 memory mechanism，直接污染实验。

## 建议：per-attempt ephemeral agent container

每个 attempt：

```text
创建容器
→ 注入本 attempt workspace/memory
→ 跑 agent
→ 导出 transcript/artifacts
→ 删除 agent container
→ 注入 hidden tests
→ 跑 ephemeral test container
→ checkpoint
```

持久对象应是显式 state volumes 或宿主管理的目录，而不是 container layer：

```text
/run-state/<arm-id>/
├── workspace/
├── memory/
├── toolchain-cache/      # 可选，默认不持久
├── artifacts/
│   └── step-001/attempt-001/
└── checkpoints/
```

## per-arm venv

“per-arm venv 跨 attempt 持久”是错误默认。

最好把 Python dependencies 安装进 immutable image。若 world 确实需要运行期 venv：

- 将它建成显式 named volume；
- 在所有 arm 使用同一初始 snapshot；
- agent 不应有权修改 benchmark runner venv；
- world venv 与 harness/test venv 必须分离。

例如：

```text
/opt/world-venv       immutable
/opt/test-venv        hidden-test phase only
/workspace/.venv      agent-owned，若任务允许
```

---

# 5. macOS：bind mount、UID/GID、权限

## 性能

Docker Desktop bind mount 经过 VM/filesharing 层。大量小文件和 metadata 操作通常比 Linux named volume 慢。Git、Python venv、`node_modules` 都是重灾区。

不要把 `.venv`、`node_modules` 放在 macOS bind mount 上。使用：

- named volume；
- container writable layer；
- tar/copy-in/copy-out。

workspace 若规模较小可 bind mount；正式 benchmark 应优先：

```bash
docker volume create membench-workspace-...
docker cp ...
```

或使用 tar stream。

## UID/GID

Linux container 内的 UID 与 macOS UID 只是数字映射，不等于 macOS ACL identity。常见问题：

- root 创建宿主不可方便清理的文件；
- executable bit 改变；
- Git 报 `dubious ownership`；
- bind-mounted credential 权限不满足 CLI 要求。

容器固定用户：

```dockerfile
RUN useradd --uid 10001 --create-home bench
USER 10001:10001
```

不要依赖：

```bash
--user "$(id -u):$(id -g)"
```

因为镜像内可能没有对应 passwd entry，导致 `$HOME`、CLI config 和 npm cache 异常。

导出 artifact 时由 harness 复制，不依赖宿主与容器 UID 相同。

---

# 6. Stop hook 在容器内是否触发

会。hook 是 Claude Code 进程本身触发的生命周期功能，与是否在容器内无关。配置位置包括：

```text
~/.claude/settings.json
.claude/settings.json
.claude/settings.local.json
plugin hooks/hooks.json
```

官方文档说明 `Stop` 在 Claude 完成响应时触发；返回 block decision 可让 Claude 继续。连续阻止 8 次后 CLI 会强制结束 turn。[Claude hooks reference](https://docs.anthropic.com/en/docs/claude-code/hooks)

必须满足：

- 不使用 `--bare`，因为它明确跳过 hooks。
- 不使用 `--safe-mode`。
- hook 文件在容器内存在且 executable。
- shebang 对应解释器安装在镜像内。
- hook 依赖的 `jq`、Python 等已 pin。
- `.claude/settings.json` 可被 CLI 加载。
- 不把 hook 放到 agent 可任意修改的位置，除非“修改 hook”本身就是机制的一部分。

建议命令：

```bash
claude \
  -p \
  --output-format stream-json \
  --include-hook-events \
  --setting-sources project \
  --dangerously-skip-permissions \
  ...
```

必须写 smoke test，断言：

1. `Stop` hook 被调用；
2. stdin JSON 含 `transcript_path`；
3. exit code/JSON block 行为正确；
4. hook timeout 行为正确；
5. `--dangerously-skip-permissions` 不跳过 hook。

最后一点从官方模型看应成立，但对 pin 版本的实际行为仍应由 smoke test 固化。

---

# 7. 机制自己的 LLM 调用放哪里

放宿主机 harness 或独立 mechanism worker，不能放 agent container。

否则会产生三个问题：

- extractor 与 agent 共用 filesystem/network，隔离边界失效；
- extractor credential 暴露给 agent；
- extractor dependencies 污染被测环境。

正确数据流：

```text
agent container
  → transcript/artifact export
  → host mechanism worker
  → memory update through Sandbox API
  → next attempt import
```

机制只能通过受控能力接触状态：

```python
read_artifact(...)
read_tree(memory_root)
write_tree(memory_root)
snapshot(memory_root)
```

不要把 Docker path 或 host path传给 mechanism。

机制调用要单独记录：

- provider/model/version；
- prompt hash；
- input/output tokens；
- latency；
- cost；
- failure/retry；
- memory patch。

---

# 8. 镜像可复现性

需要同时 pin 五层：

```dockerfile
FROM python:3.12.10-slim@sha256:<digest>

ARG CLAUDE_CODE_VERSION=2.1.185
ARG CODEX_VERSION=0.144.1
```

还要 pin：

- apt package versions，或保存 Debian snapshot repository；
- npm package version及 integrity；
- Python lockfile hashes；
- world dependencies；
- architecture：`linux/amd64` 或 `linux/arm64`；
- hidden-test image digest；
- gateway image digest。

运行命令应指定平台：

```bash
docker buildx build --platform linux/amd64 ...
docker run --platform linux/amd64 ...
```

manifest 至少记录：

```json
{
  "agent_image_ref": "membench-agent@sha256:...",
  "test_image_ref": "membench-test@sha256:...",
  "platform": "linux/amd64",
  "claude_version": "2.1.185",
  "codex_version": "0.144.1",
  "python_version": "3.12.10",
  "node_version": "...",
  "world_commit": "...",
  "chain_hash": "...",
  "mechanism_config_hash": "...",
  "sandbox_policy_hash": "...",
  "gateway_version": "..."
}
```

仅记录 tag 不可复现。

还必须控制：

- locale；
- timezone；
- umask；
- CPU/memory limits；
- random seed；
- environment allowlist；
- clock/time exposure；
- model完整 ID；
- provider-side model drift。

最后一点无法由 Docker 解决。即便 model name 相同，远端服务可能变化。必须记录日期、request parameters和 provider response metadata。

---

# 9. Sandbox interface

不要给 orchestrator 暴露 `docker exec`、container ID、bind mount 或 host path。

建议接口：

```python
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import BinaryIO, Mapping, Sequence, Literal


SandboxPath = PurePosixPath
StateName = Literal["workspace", "memory", "artifacts", "checkpoints"]


@dataclass(frozen=True)
class SandboxLayout:
    workspace: SandboxPath = PurePosixPath("/workspace")
    memory: SandboxPath = PurePosixPath("/memory")
    artifacts: SandboxPath = PurePosixPath("/artifacts")
    checkpoints: SandboxPath = PurePosixPath("/checkpoints")
    home: SandboxPath = PurePosixPath("/home/bench")


@dataclass(frozen=True)
class ResourceLimits:
    timeout_s: float
    cpus: float | None = None
    memory_bytes: int | None = None
    pids: int | None = None
    output_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True)
class ExecSpec:
    argv: Sequence[str]
    cwd: SandboxPath
    env: Mapping[str, str] = field(default_factory=dict)
    stdin: bytes | None = None
    limits: ResourceLimits = field(
        default_factory=lambda: ResourceLimits(timeout_s=900)
    )
    stdout_artifact: SandboxPath | None = None
    stderr_artifact: SandboxPath | None = None
    network_profile: str = "none"
    phase: Literal["agent", "hook", "test", "setup"] = "agent"


@dataclass(frozen=True)
class ExecResult:
    exit_code: int | None
    timed_out: bool
    started_at: str
    finished_at: str
    stdout: bytes
    stderr: bytes
    peak_rss_bytes: int | None
    cpu_time_s: float | None


@dataclass(frozen=True)
class SnapshotRef:
    id: str
    state: StateName
    digest: str


@dataclass(frozen=True)
class TreeChange:
    path: SandboxPath
    kind: Literal["added", "modified", "deleted", "mode_changed"]
    before_digest: str | None
    after_digest: str | None


@dataclass(frozen=True)
class SandboxSpec:
    run_id: str
    arm_id: str
    image_ref: str
    platform: str
    layout: SandboxLayout
    environment: Mapping[str, str]
    network_profiles: Mapping[str, str]


class Sandbox(ABC):
    @property
    @abstractmethod
    def layout(self) -> SandboxLayout:
        ...

    @abstractmethod
    def provision(self, spec: SandboxSpec) -> None:
        """Create declared persistent state; no attempt process yet."""

    @abstractmethod
    def start_attempt(self, *, step_id: str, attempt_id: str) -> None:
        """Create a clean attempt execution environment over declared state."""

    @abstractmethod
    def exec(self, spec: ExecSpec) -> ExecResult:
        """Execute argv without invoking an implicit shell."""

    @abstractmethod
    def write_file(
        self,
        path: SandboxPath,
        data: bytes,
        *,
        mode: int = 0o644,
        atomic: bool = True,
    ) -> None:
        ...

    @abstractmethod
    def read_file(
        self,
        path: SandboxPath,
        *,
        max_bytes: int,
    ) -> bytes:
        ...

    @abstractmethod
    def import_tree(
        self,
        destination: SandboxPath,
        source: BinaryIO,
        *,
        replace: bool,
    ) -> None:
        """Import a normalized tar stream."""

    @abstractmethod
    def export_tree(
        self,
        source: SandboxPath,
        destination: BinaryIO,
    ) -> None:
        """Export a normalized tar stream."""

    @abstractmethod
    def snapshot(self, state: StateName) -> SnapshotRef:
        ...

    @abstractmethod
    def diff(
        self,
        before: SnapshotRef,
        after: SnapshotRef,
    ) -> Sequence[TreeChange]:
        ...

    @abstractmethod
    def restore(self, snapshot: SnapshotRef) -> None:
        ...

    @abstractmethod
    def finish_attempt(self) -> None:
        """Stop processes and remove ephemeral state; retain declared state."""

    @abstractmethod
    def destroy(self) -> None:
        ...
```

## 接口约束

- 所有 path 都必须是 sandbox absolute path。
- 拒绝 `..`、symlink escape、device files、socket。
- `exec()` 必须接收 argv，不接收 shell string。
- env 默认不继承宿主环境。
- `network_profile` 是声明式 policy 名称，不是 Docker network 名称。
- `LocalSandbox` 也必须执行同样的 path、env、timeout、artifact 语义。
- `LocalSandbox` 不能声称提供与 Docker 相同的安全性；它只用于开发。

机制的 restore/snapshot 不直接访问 host path：

```python
before = sandbox.snapshot("memory")
mechanism.after_attempt(view)
after = sandbox.snapshot("memory")
changes = sandbox.diff(before, after)

if policy_violation:
    sandbox.restore(before)
```

transcript 必须是 artifact：

```text
/artifacts/<step>/<attempt>/
├── agent-events.jsonl
├── stdout.log
├── stderr.log
├── final-message.txt
├── usage.json
├── test-result.json
├── memory-before.json
├── memory-after.json
└── workspace.patch
```

`AgentResult` 应返回 artifact logical paths，不返回宿主路径。

---

# hidden tests 的致命结构问题

“agent CLI 与 hidden tests 都在容器内”不能解释为“同一个预装 hidden tests 的容器”。

如果测试文件存在于：

- image layer；
- `/opt/hidden-tests`；
- mounted volume；
- test runner executable；
- package cache；

agent 可能通过 `find /`、`ps`、`/proc`、image metadata 或直接执行测试来获取 oracle。

必须分两个 phase：

```text
Agent phase:
  agent image
  workspace RW
  memory按机制策略
  hidden tests完全不存在

Test phase:
  separate test image/container
  workspace mounted
  hidden tests只在这里出现
  no model credential
  network none
```

两者仍然都“在 Docker 内”。如果设计坚持“同一个 container”，则 hidden tests 不再是真正 hidden。

---

# 组件划分问题

## 1. “所有包只依赖 core”不可实现

实际依赖必然包括：

```text
orchestrator → world
orchestrator → agents
orchestrator → sandbox
orchestrator → mechanisms
orchestrator → testing
orchestrator → feedback
cli → orchestrator/config/registries
metrics → run records
```

应改成 dependency DAG，而不是禁止 package import。

## 2. `core` 被塞得过重

如果三个 ABC、所有 DTO、manifest、artifact schema、errors 全放 core，core 会变成 God package。

建议拆：

```text
contracts/     ABC + stable DTO
model/         run/step/attempt records
artifacts/     artifact schema/store
```

## 3. 缺少 ArtifactStore

transcript、patch、test output、snapshot、manifest 不是 `Sandbox` 的附带功能，而是 benchmark 的主要证据。

应有独立：

```python
ArtifactStore
RunManifestWriter
```

Sandbox 只负责执行和导入导出。

## 4. 缺少 CredentialBroker / LLMGateway

认证与网络不是 `Agent` 实现里的 env 拼接问题。它需要独立组件：

```text
CredentialBroker
NetworkPolicy
LLMGateway
```

否则不同 agent adapter 会泄漏和重复 credential 逻辑。

## 5. 缺少 AttemptState/WorkspaceManager

git reset、checkpoint、protected file rollback、workspace patch 和 step reset 目前散落在 world、sandbox、orchestrator 之间。

应有：

```text
WorkspaceManager
```

它拥有：

- checkout/reset；
- protected paths；
- patch；
- checkpoint；
- clean-state validation。

## 6. `testing` 与 `feedback` 可以先合并

现在没有代码，过早拆成两个 package。先做一个：

```text
evaluation/
  runner.py
  sanitize.py
  schema.py
```

只有出现多个 feedback renderer 后再拆。

## 7. transcript parsing 不应埋在 Agent 实现里

Agent adapter负责启动 CLI；parser 负责将 version-specific event stream 转成统一 schema。这两者变化速度不同。

```text
agents/
  claude/runner.py
  claude/parser_v2.py
  codex/runner.py
  codex/parser_v0.py
```

原始 JSONL必须永久保留，不能只留解析结果。

## 8. MemoryMechanism 的 7 个“嵌入点”混合了三类概念

当前接口混合：

- lifecycle callbacks；
- prompt contribution；
- observation/accounting。

应拆成明确返回值，而不是让 mechanism 任意 I/O：

```python
initialize(...)
prepare_step(...) -> MechanismSurface
after_attempt(...) -> MechanismUpdate
restore_policy(...) -> RestoreDecision
observe(...) -> MemoryObservation
```

否则机制能直接绕过 Sandbox、修改 workspace、访问 hidden state。

## 9. “唯一跨 step 状态是 memory”目前不可保证

CLI home、git config、cache、venv、daemon、artifact 和 workspace 本身都可能跨 step。

必须通过 fresh attempt container、minimal HOME、explicit volumes 强制，而不是文档约定。

## 10. 缺少 schema/version migration

以下格式都会变化：

- Claude stream-json；
- Codex JSONL；
- hook event schema；
- run manifest；
- mechanism observation；
- test result。

每个 persisted record 都必须有：

```json
{"schema_version": 1}
```

---

# 最终 verdict

**Feasible with changes。**

必须修改：

1. per-attempt ephemeral agent container，禁止 per-arm 长驻 container。
2. agent phase 与 hidden-test phase 使用不同 container/image。
3. 持久状态只通过显式 workspace/memory/artifact volumes 或 tar snapshots。
4. 使用 internal network + dedicated LLM gateway；不要尝试在 Docker Desktop for Mac 上靠容器 iptables 做域名白名单。
5. provider credential 留在 gateway；agent只拿 attempt-scoped credential。
6. immutable test/toolchain environments；不要默认持久化 per-arm venv。
7. 增加 `ArtifactStore`、`WorkspaceManager`、`CredentialBroker/LLMGateway` 和 schema versioning。
8. 将 package 依赖规则改为单向 DAG。
9. 对每个 pin 的 Claude/Codex CLI 版本做 container smoke tests：auth、headless output、hooks、timeout、network denial、transcript capture。
10. 将“无网络”重写为精确定义：**agent container 无 general Internet egress，只能访问受控 model gateway**。

不做这些修改，benchmark 会测到 container residue、credential/config 污染、hidden-test leakage 和网络策略差异，而不只是 memory mechanism。

tokens used: 288554
