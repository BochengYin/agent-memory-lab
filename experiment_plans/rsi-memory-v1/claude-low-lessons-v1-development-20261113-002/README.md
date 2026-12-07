002是新的前瞻cohort。001已关闭：1次基础设施无效启动、2项未启动、0次正式评价，旧记录不重评、不重跑、不借入本组。旧错误类别是cache_metadata_shape_invalid；实际旧cache对象未保留，不能据API文档或新canary宣称旧值就是某个TTL。

本次唯一实现变化为API合法cache_control TTL兼容：新observer schema v3，comparison policy claude2185-user-text-ephemeral-ttl-cache-v1。仅允许{type:ephemeral}及optional ttl=5m/1h；unknown字段/类型/值仍拒绝，原envelope不改、原始与稳定hash/相邻计数仍保留。其他reader、模型、P/base、正文、3fb/1e0b来源、预算和收益门槛全不变。新的canary/API契约不代替新公开3次资格；main不增开缓存环境标志。source pin尚未创建，任何状态都不是已资格。

新cell前缀claude-lessons2，新stage尾号002；文件basename qualification-001/development-001/confirm-001仍表示该新cohort中的首个注册阶段。不要把原R1 source路径内的001或3fb/1e0b改成002。新support额外读回v3 schema/policy的AST字面量以拒旧producer；其余launcher/close源码逐字复用已审查旧工具，由新目录support绑定新namespace。

本目录的新协议/配置/launcher仅注册前瞻实验，不表示已准入或通过。已存在的canary文件与封存结果保持不动。当前只允许root在离线验证、真实CLI canary证据和新完整source freeze读回后写入qualification预检；尚无preflight或phase gate由这些文件自动生成。

阶段依赖为：公开qualification3 → 原题development6（NONE/v2交错各3）→ 有条件v2 confirm5。总注册14是上限，初始许可只有公开3，始终串行1；历史Claude/Codex样本不混入。确认要求v2目标、回归和cleanup全3/3，并且目标通过数严格高于同时新client NONE；不是查看一个generic report accepted布尔。公开任务使用各自计划/绑定的评价语义；原题固定原fixed5，每个run的dynamic context只在该run内闭合。无source/writer/capture、36格retention或held-out许可。

启动器接口：

```text
launch_claude_lesson_stage.py --config P/qualification-001.json --config-sha256 RAW_SHA --preflight B/qualification-preflight-001.json --preflight-sha256 RAW_SHA --source-pins B/source-pins-001.json --source-pins-sha256 RAW_SHA [--verify-only]
close_claude_lesson_stage.py --launch-record B/launch-records/qualification-001/started.json --launch-sha256 RAW_SHA
```

P为本目录，B为artifacts/rsi-memory-v1/claude-low-lessons-v1-development-20261113-002。使用repo-relative完整路径。development/confirm沿用相同接口。verify-only只用stdlib读回，设置dont_write_bytecode，不写ledger/文件或启动任何进程；它不执行image/OAuth/native准入。正常启动先独占创建并fsync reservation及目录，再Popen原run_stage；接着拥有worker/caffeinate/有界observer3PID。任何输出/预留存在都拒绝重启，不自动续时、替换或恢复。close只查询精确3PID与实际run labels的container/network/volume，不清理资源、不提升质量；absence PASS只是关闭证明。

root后续preflight必须包含下列字段（schema为rsi-memory-v1.claude-lesson-stage-preflight/v1，status=PASS，但只有真实root验证后才能填写）：

- cohort_id=claude-low-lessons-development-20261113-002；phase=qualification/development/confirm；development_only=true；held_out_admitted/retention_admitted/source_writer_admitted/historical_results_pooled=false；native_gate_policy=existing_unmodified_gates_required_no_bypass。
- initial_admitted_cells_max=3；registered_total_cells=14；expected_wire={model:claude-sonnet-5,parameters:{effort:low,max_tokens:32000,thinking_type:adaptive}}；expected_image_content_id=原782 image。
- execution_limits精确等于support.LIMITS：reader900、idle800、evaluation120、source_attempts_unused2、target_max_attempts1、max_provider_requests_per_attempt100、max_concurrent_provider_requests4、max_native_processes_per_cell1、simultaneous_cells_max1。
- source_pins={path,sha256,canonical_sha256,pin_count}：map含全部src/agent_memory_lab及tools/rsi_memory_study的Python、12个执行helper、新launcher/close/support、observer、3config、protocol、必要JSON；所有当前字节及完整Python inventory都重验。
- implementation_manifest为原selected-module manifest的完整当前内容。code_freeze={path,sha256}指root的FROZEN/cohort记录，内部source_pins descriptor和implementation_manifest必须完全相同。
- protocol={path:本P/protocol.json,sha256}；stage_configs={qualification:{path,sha256},development:{path,sha256},confirm:{path,sha256}}；config_pins为3份路径→rawSHA。helper_pins恰为support.HELPERS的12份路径→SHA。
- launcher/close_reader/support/observer各为{path,sha256}，都必须在source pins里。observer可复用已封存observe-resources.py（cf0db45a…37bb），其连续覆盖有上限，最终ownedabsence才是terminal证明。
- required_json_pins至少包含原runtime-lock、0ce39…原solver-image lock、17fa99…原sourcepool descriptor，所有条目都在source map中。root可额外绑定独立canary/validation回执，但不能把它们叫正式任务样本或继承旧资格。
- prerequisites：qualification={}；development={qualification:{path,sha256}}；confirm={qualification:{path,sha256},development:{path,sha256}}。所有gate、report、audit、launch、absence必须属于本B；旧cohort不能解锁。

phase gate schema为rsi-memory-v1.claude-lesson-stage-qualification/v1。必须含status=PASS、cohort_id、phase（qualification或development）、config={path,sha256}、source_pins_sha256/source_pins_canonical_sha256、planned/started/valid_quality_results为3或6、infra_invalid/unknown/unstarted/retries_or_replacements=0、native_gate_bypassed=false，以及strict_report/independent_audit/absence/launch四个{path,sha256}。development再给v2_target_passes=3、none_target_passes、actual_target_gain=3-none>0。

strict_report是report.py的单stage.json，字段stage/terminal_status/request_and_plan_seals_valid/assigned_count/mapped_count/records/issues；并非旧solver-calibration report或整个campaign report。每个record须valid、completed、无exclusion，claude_lesson_chain schema=rsi-memory-v1.claude-lessons-proof/v1、status=verified，无evidence_issues。safe_success是TestStatus字符串pass/fail；raw target/regression仍为bool。helper同时重读terminal/cells/plan、每run telemetry/attempt、probe-binding和rawnative diagnostic，只核metadata，不读candidate/prompt/reference内容。

independent_audit schema为rsi-memory-v1.claude-lesson-stage-independent-audit/v1，必须含status=PASS/issues=[]、cohort_id/phase、config_sha256、source_pins_sha256/source_pins_canonical_sha256、strict_report_sha256/absence_sha256/launch_sha256、planned/actual_started/valid_quality_results、infra_invalid/unknown/unstarted及cells。gate.cells与audit.cells按cell_id闭合：cell_id/run_id/agent_session_id/attempt_id/evaluation_id、target_pass/regression_pass/cleanup_proven(bool)、model、parameters、evaluation_semantic_commitment，另strict_main_cell_proof_pass/native_typed_close_pass/paired_native_messages_chain_pass都true。可有附加审计字段；真实IDs必须各自新鲜且与actualtelemetry一致，native freshness若未保留仍UNKNOWN。

phase gate还会重新核absence里的原始ps/docker查询、相同launch/config/source及真实run列表，不相信一个裸PASS。公开NONE/positive/zero必须分别是none/v2/v2.empty，且exposed=false/true/false；zero保留assignedbank但无body/use协议。原题v2只复用exact3fb，公开卡只复用exact1e0b及原严格source provenance，不重捕获或重命名source。

尚未运行这些新helper、任何项目import、测试或actor。下一步由root读全文/D独立静态审查，然后真实写source freeze/preflight及verify-only guard验证；不自动启动模型。
