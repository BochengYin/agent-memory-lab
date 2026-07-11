# membench2 设计方案（草案 v0，待可行性论证）

## 目标

测量"外部记忆机制"对 coding agent 跨任务表现的影响。被测对象是**机制**
（AI wiki、agent 自写回、hook 强制写回、session 结束后提取、chat2skill……），
不是模型也不是某条任务链。任务链（world）只是测量仪器。

三个可插拔轴，全部放在接口后面：

- **MemoryMechanism** — 被测的记忆机制
- **Agent** — 执行任务的 coding agent（Claude Code CLI / Codex CLI）
- **Sandbox** — 执行环境（本地目录 / Docker 容器）

## 组件划分

```
membench/
├── core/           # 契约层：数据类型 + 三个抽象接口，零 I/O，零外部依赖
├── world/          # 被测 repo + 任务链（chain）的加载与校验
├── mechanisms/     # 各记忆机制实现（每个一个文件）+ registry
├── agents/         # ClaudeCodeAgent, CodexAgent + transcript 解析
├── sandbox/        # LocalSandbox, DockerSandbox
├── testing/        # 隐藏测试执行
├── feedback/       # 给 agent 看的 sanitized 测试报告渲染
├── orchestrator/   # 编排：step 循环 → attempt 循环 → 调各组件收结果
├── metrics/        # 评估：first-attempt-pass、attempts-to-green、成本等
└── cli.py          # 参数解析 + 组装
```

依赖方向：所有包只依赖 core，包与包之间不互相 import。

## core 的三个接口

### MemoryMechanism（7 个嵌入点）

1. `init_run` — 整条链开始前初始化记忆状态（seed）
2. `prepare_step` — 每个 step 开始前调整状态
3. prompt surface — 机制自己决定在 CLAUDE.md / prompt 里怎么介绍记忆
4. `after_attempt` — 尝试结束后的工作钩子（可读 transcript、写记忆、花自己的 token）
5. `restore_after_attempt` — 强制钩子（只读机制在此回滚 agent 的违规写入）
6. observation surface — snapshot/diff，harness 观察记忆读写
7. mechanism cost — 机制自身 LLM 花费，与做题花费分开记账

### Agent

抽象：给定 workspace、prompt，跑一次 attempt，返回结构化结果
（status、usage、cost、transcript 路径、memory reads）。
实现：ClaudeCodeAgent（claude CLI headless）、CodexAgent（codex CLI）。

### Sandbox

**已定的决定：整个 attempt（agent CLI 进程 + 隐藏测试执行）都在沙箱内运行。**
只把测试放容器里、agent 在宿主机跑，环境一致性只有一半，不做。

- `LocalSandbox` — 本地目录，快速迭代
- `DockerSandbox` — 容器内执行，保证可复现

## 跨 step / attempt 的状态模型

- 每个 step 是一个全新的 agent 会话（无对话延续）
- 代码可按 world 配置 per-step 重置到指定 commit
- 唯一跨 step 存活的状态是机制的记忆（memory/ 或机制自定义布局）
- 保护文件（specs、feedback/）由 harness 校验并回滚
- 每个 attempt 后 git checkpoint / patch 存档

## 待论证的可行性问题（codex 咨询清单）

1. **claude CLI 在容器内 headless 运行**：认证怎么传（ANTHROPIC_API_KEY env？
   OAuth token 文件挂载？）；`--dangerously-skip-permissions` 在容器内的行为；
   CLI 版本 pin 进镜像。
2. **网络策略矛盾**：benchmark 规则要求 agent 做题时"无网络"，但 claude CLI
   本身必须访问 Anthropic API。容器 egress 怎么收紧到只放行 API 端点
   （iptables/nftables？代理白名单？独立网络 namespace？）。
3. **codex CLI 在容器内**的对应问题（认证、沙箱旗标、网络）。
4. **容器粒度**：per-attempt 起新容器，还是 per-arm 长驻容器 + `docker exec`？
   memory/、git repo、per-arm venv 这些状态怎么跨 attempt 持久？
5. **macOS 宿主机**：bind mount 性能、uid/gid 映射、文件权限。
6. **hook 类机制**（Stop hook 脚本阻断 agent 收尾）在容器内的 claude CLI
   是否照常触发。
7. **机制自身的 LLM 调用**（session-extract 的提取器）跑在宿主机还是容器内？
   （倾向宿主机：它是 harness 的一部分，不是被测环境的一部分。）
8. **镜像可复现性**：pin image digest，记录进 manifest；agent CLI 版本、
   Python 版本、依赖全部固化。
9. **Sandbox 接口形状**：暴露什么原语（exec、put/get 文件、快照？）能同时
   覆盖 local 和 docker 而不向 orchestrator 泄漏实现细节。

## 尚未定稿

- 组件边界通过 codex 可行性论证后再冻结
- 写作顺序（拟）：core → world → mechanisms → agents → sandbox → testing
  → feedback → orchestrator → metrics → cli
