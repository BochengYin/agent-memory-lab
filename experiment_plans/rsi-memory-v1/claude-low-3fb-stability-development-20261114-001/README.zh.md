# Claude LOW / exact3fb 全新稳定性注册准备

这里只写私有文件；没有复制进项目、执行准备的脚本、运行FIRST/native/provider/Docker。`plan/` 是未来完整P目录的字节候选，源代码不因本方案改变；新的v4写回生产代码由另一条已授权任务独立验证。新CLOCK引用已到位，仍是待独立peer review及当期source4/实现资格的草案。最终只能在root检查、当前实现验证完成、新源冻结/preflight和明确启动授权后复制运行。

目标cohort、P/B leaf都是 `claude-low-3fb-stability-development-20261114-001`。三阶段 `qualification3 → screen6 → conditional confirm5`，14只是注册上限，初始仅3。现有 client/profile/default-v2、image782/lock0ce、3fb/1e0b源卡与原源池17fa保持；原任务rel19484 **1F2P+fixed8P2P**，不是full84。reader单child、900/idle800/eval120、100请求/4并发、target1；source2字段不用，没有writer/capture或额外90秒。

新3fb screen三次必须全部T/R/cleanup+实际LOW3、paired native/Messages v3、fresh formal evaluation和完整证据通过；相同freeze下再五次fresh正样本全部通过，才是本条件新8/8。NONE三次作为同时期对照，质量失败保留但不挡一个全safe正样本条件确认；infra/unknown/清理或proof失败锁确认。gain按原始screen通过数报告，0诚实写0。旧lessons2的3/3+gain0+confirm0和旧science gate保留，旧3不计进新8，clean NONE旧7/8另条件不混池。稳定性不等于记忆收益、语义正确性、泛化、population reliability或held-out证明。

## 项目复制与阶段接口

未来P路径：`experiment_plans/rsi-memory-v1/claude-low-3fb-stability-development-20261114-001/`。`plan/*.py` 依赖最终项目位置来确定ROOT；现在仅AST阅读，不能在私有位置直接import/执行来宣称guard资格。

三个配置为 `qualification-001.json`、`screen-001.json`、`confirm-001.json`，输出分别为同名B子目录。qualification沿用公开NONE numeric、1e0b positive numeric、1e0b zero render。screen交错NONE1/3fb1/NONE2/3fb2/NONE3/3fb3；confirm只有5次3fb。所有stage/cell ID新鲜，历史3fb provenance路径和schema原样。

`launch_claude_lesson_stage.py` 保留旧已reviewed启动语义：`--verify-only`不写文件、无Popen；实际启动先EXCL/fsync预约再worker/caffeinate/observer，禁止替换/重试。运行器原始native/image/OAuth/任务准入继续要求通过，没有从本preflight自动授予执行资格。若监督进程只部分启动，保留durable partial记录并停止自动推进，root必须另行证明所有已知所有权关闭，不能伪造正常STARTED。

`close_claude_lesson_stage.py` 保留精确owned三PID和每实际run三个production-run标签查询，不清理或判质量。whole terminal必须finished/stopped，没有running行；失败/unknown/unstarted全部保留。仅真实闭合与全部owned absent才形成absence-pass。

`closed_metadata.py` 只在各阶段wholeclosed后使用。全局参数先于子命令：`--base-preflight B/qualification-preflight-001.json --base-preflight-sha256 ACTUAL_SHA`。子命令为 `owner-ready --phase PHASE --report-sha256 ACTUAL --absence-sha256 ACTUAL --launch-sha256 ACTUAL`、`archive-audit-gate --phase PHASE --audit-path PRIVATE/PHASE-audit.json --audit-sha256 ACTUAL --ledger-path PRIVATE/PHASE-first-started.json --ledger-sha256 ACTUAL`、`next-preflight --phase screen|confirm`。默认preview不写；`--commit`才EXCL/fsync写新派生文件。它不会运行FIRST或启动任何actor。原始audit/ledger按返回的实际SHA逐字节归档，失败也保留，gate中的rows从raw FIRST原样复制。

## root需要实际构造的preflight

沿旧schema `rsi-memory-v1.claude-lesson-stage-preflight/v1`：`status=PASS`、本cohort、phase、development_only=true、held_out_admitted=false、retention_admitted=false、source_writer_admitted=false、historical_results_pooled=false、native_gate_policy='existing_unmodified_gates_required_no_bypass'；`execution_limits`精确等于support.LIMITS，expected wire/image精确旧LOW3/image782；initial_admitted_cells_max=3、registered_total_cells=14。

引用字段：`source_pins={path,sha256,pin_count,canonical_sha256}`、`code_freeze={path,sha256}`、`protocol`、`stage_configs`三exactrefs、`config_pins`、`launcher/close_reader/support/observer` exactrefs、`helper_pins`完整12个旧archive helper map、`implementation_manifest`来自当前受测源码的真实静态manifest、`required_json_pins`含旧solver/runtime lock、池17fa、两实际raw卡、必要source历史证明和本新验证/benchmark准入记录。

新增 `prior_source_window_closure` exactref必须指向 `artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/cohort-closure-001.json`；actual SHA只能在其wholecohort真实闭合后写入执行preflight，现在不伪造。该receipt须是source4本cohort、status以CLOSED开头、closed=true、all_owned_absent=true、source_pins_unchanged=true，并引用其实际445项source-pins-001.json；closure和原445pins文件都进入Claude新pins。**此处仅释放既有运行窗口，不要求source4新卡准入、源T/R成功或source FIRST为PASS。CLOSED_ADMITTED与CLOSED_INVALID两种结果，只要wholeclosed/全部ownedabsent/445finalunchanged，都可开启独立Claude历史3fb新窗口。** 本Claude配置不消费source4新卡；Codex的新卡reader才要求该新卡真正admitted且source/audit/clock资格通过。旧v3的b730只保留为已闭合历史。未来若另有运行窗口，root仍须遵守其冻结和资源所有权要求。

新增 `audit_preparation_pins`精确九项B/audit-preparation-001路径map：prepare_expected.py、expected-metadata.json、audit_closed.py、三个phase wrapper、owner-ready-interface.json、README.zh.md、handoff.json。九项、全P Python（含closed_metadata.py）、全src/rsi Python、12helpers及当前实现/需要的历史raw source proofs进入新sourcepins；父source-pins/code-freeze/preflight/gates不自包含，避免hash循环。代码/源卡的canonical SHA与raw file SHA分开。

`prerequisites`：qualification为空；screen仅qualification gate；confirm含qualification和screen gate。派生gate由deep raw report/telemetry/paired/native/wire/eval/actual verdicts/own audit/absence联接重验，screen只去除旧的正样本>N不等式；没有减免旧客户/renderer/native/卡片/正式评测检查。

## 墙钟900秒证据

`preflight.observer`固定引用 `artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/observe-resources-clock-witness-001.py` / `06479197de71cb4b270916c868a1e6335b085153b94e992e0ba31496448ee712`；新增 `preflight.wall_clock_policy`固定引用同B4的 `wall-clock-acceptance-policy-001.json` / `011119e786c4cfcbacb022bffd1a4ffc2d1bae69ebb11062752bbd5c759ffb35`。两文件都进入本新sourcepins。相同owned observer增加时钟字段，不加第四个进程或provider预算。

启动预约在worker之前记录并EXCL/fsync `recorded_at_utc` 与 `recorded_at_monotonic_seconds`，started必须是预约字段的exact copy，闭合重新绑定原预约rawSHA/cohort/phase/config/preflight/sourcepins/stageRoot。observer每20秒记录UTC零偏移ISO、monotonic_seconds、terminal_status和terminal_sha256；固定观察器在取最终clock pair之前已读取相应terminal原字节。

至少两个样本，UTC/mono从预约后正向增加；每个样本相对预约的UTC与mono差值偏差绝对值≤2秒，首UTC样本距预约≤60秒；最后一行必须含实际closed terminal status和rawSHA，`(finalMono-launchMono)-terminal.elapsed_seconds`在[-2,65]。超出、缺失、非有限值或未覆盖terminal都令timing unproven。stage每个900秒配置不因睡眠或间断延期；此处不观察provider内部时钟或证明模型执行自检。

close receipt仍只以资源不存在/源未变决定absence PASS，同时保存resources.jsonl SHA和 `wall_clock_observation`，不把时钟间断改写成模型质量失败。owner-ready可以交给FIRST记录这类无效流程；FIRST必须独立复核同policy/rawlog/预约/terminal，`wall_clock_observation.status=verified`及对应resourcesSHA/policy匹配才允许gate推进。时间失败的原T/R、unknown和未启动行保持原样，不补跑、替换或并入8次稳定样本。

独立auditor私有目录：`/private/tmp/aml-claude-low-3fb-stability-independent-audit-preparation-20261114-001`。owner-ready common8为protocol/source_pins/code_freeze/config/preflight/launch/absence/report；screen再加qualification_gate/audit为10，confirm再加screen_gate/audit为12。所有ref为exact `{path,sha256}`；sourcepins额外count/canonical只在preflight里保留。result schema和各typed row与旧reader链相同，cohort/path/phase严格换新；原始FIRST独占，未知不得补成功。

当前只完成AST解析、静态常量/配置/历史metadata核对；没有对这些脚本执行verify-only、fake tests或FIRST。root后续还需独立peer review、当前实现统一测试结果、有限guard正负例、完整新freeze/readback和公开qualification，才能开始正式新稳定性样本。
