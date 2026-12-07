# 原生进程故障诊断修复

本轮修复针对执行链路与日志，不改变 MEMORY-v2、medium、900 秒预算、任务顺序、评分和重试规则。之前两个已开始的故障格保留 UNKNOWN，不重跑，不补写未经观察的根因。

## 已确认的信息丢失

Codex MEDIUM 的 StageTransport 先看到非零退出，随后抛出通用 CodingAgentError；Codex 驱动再把它转换成 AgentSessionContinuityError。后者不能证明真的发生了会话身份变化。与此同时，日志只留下错误关键词计数，未知错误正文被丢弃。因此历史日志无法区分很多原因，也无法通过增加关键词恢复已经丢失的信息。

修复后，已分类的 CodingAgentError 保持原对象与类型；未知 transport 异常保留 cause，以固定安全消息归为 AgentTransportError。未产生 thread 的非零退出优先记执行失败；真正的 thread 身份变化仍是连续性错误。不会因此增加重试。

## 新日志保留什么

现有 Codex MEDIUM 的每格 `diagnostics/<cell_id>.json` 增加：

- run、任务、session、attempt 标识，原生进程调用序号、工作流角色的调用顺序观察，以及开始/结束时间。
- 顶层 `error`、`turn.failed` 的有界 message/code/request_id、数值 status/errno，附事件行号。保留未知错误的可读信息，不限于已知关键词。
- 非零退出进程的有界 stderr 末段；单独标注来源，不把工具输出或 stderr 的关键词当成终止原因。
- transport 异常可用的部分错误流。观察、脱敏、计时或写盘失败不得替换原 result 或异常；记录失败标志保持可见。
- 即使响应解析失败，也独立保留合法请求的既有参数摘要，以便关联到该调用。

错误详情最多保留 8 个事件、8 行 stderr，每个文本字段最多 2048 字节；扫描上限与截断/抑制状态写进日志。它不保存正常 stdout 工具/推理/助手正文，不保存 argv、请求 body 或 headers。日志仍是未经信任的故障线索，不能作为评分、自动重试或根因已经证实的凭据。

运行器把同一份、可持续注册轮换凭据的 credential registry 传给日志。常见认证字段、token、URL、路径和已知输入被脱敏；随后用实际 registry 检查字段与最终 JSON。无法安全检查的字段被抑制，禁止原文或原文 hash 回退。文件通过权限 0600 的临时文件原子替换。任意错误文本不能被保证完全不含未标注的个人信息，因此详情不自动转发到模型、记忆卡片、报告或聊天。

## 网关检查

HTTP 200 只证明 HTTP 状态成功，不能证明 SSE 中模型响应成功。合成 Node 上游用于验证 `response.failed`、`response.incomplete`、`error` 与正常完成之间的区别，并验证安全进度事件的请求序号不在桥接时丢失。错误 SSE 的修复不能反过来证明历史两次故障就是该原因。

本轮代码与合成测试不等于实际模型任务通过。实际启动器把 sidecar 源码通过 Node 的启动参数传入容器，并声明源码 SHA；它不是写死在网关基础镜像内的程序。因此本轮不能凭空要求重建基础镜像，但旧冻结计划仍不能自动获得新源码。恢复研究时必须按真实新源码/运行时绑定重新封定与资格验证，不能复用旧 proof 宣称新代码已经在原模型任务上运行。

## 排查顺序

先用 run/session/attempt 和进程序号定位 implementation 或 review；查看 exit_code、顶层错误字段和单独的 stderr。再核对同一阶段的网关请求序号、固定错误事件及 HTTP/流状态；最后独立核对预算、退出/流收尾和资源清理证据。缺少相应证据时继续标记根因未确定，不从 permission_denied、HTTP 200 或外层异常名直接推断权限、登录、额度或模型能力。

新日志与新 source epoch 仅用于后续诊断。旧 source archive、计划、两次失败、已评分结果及研究局限披露全部保留。
