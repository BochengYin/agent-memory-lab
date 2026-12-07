两次反向顺序的 Sphinx retention 比较没有出现方向一致的 memory 效果：none 与 mismatched 各成功 1/2。第一对的失分值得记录，第二对却反转，不能据此把失败或成功归因于无关 memory，也不能把第二对的表观增益称为 learning。

> 文中的 `artifacts/…` 是本地证据路径。公开报告保留方法和汇总结果，原始运行记录留在本地。

| 记录 | 执行顺序 | none target / regression | mismatched target / regression |
| --- | --- | --- | --- |
| block 1 | mismatched → none | PASS / PASS | FAIL / PASS |
| block 2 | none → mismatched | FAIL / PASS | PASS / PASS |

此前独立 capability calibration 的 none 也是 PASS/PASS。它用于证明当前 reader 曾经完成该任务，不混入以上两对的成功率分母。第一对有一次 baseline-safe 的 retention 机会并观察到 loss；第二对的 none 失败，不提供 baseline-safe 机会。两次观察都保留，不能只选第一对报告负迁移。

本次只读比较五份已经提交的 production 快照。所有候选都只修改 `sphinx/ext/graphviz.py` 与 `sphinx/ext/inheritance_diagram.py`，没有读取 private evaluator 或 reference 正文，也没有向实验模型反馈本审计的 target 信息。

production 差异集中在 SVG 相对链接的重定位起点。对于嵌套文档，`builder.imgpath` 是相对当前文档目录的路径；全局图片目录则可由 `outdir + imagedir` 表示。两个失败候选只修正了原链接所属的当前文档目录，仍把重定位起点写成 `outdir + imgpath`。例如当前文档为 `guide/page`、imgpath 为 `../_images` 时，这个起点落在输出目录的上一级，而不是输出目录内的 `_images`。

两个配对实验里的通过候选都改用 `outdir + imagedir`。先前 capability 候选则用 `current_dir + imgpath`，在本次 HTML 路径案例中得到同一个全局图片目录。

更直接的对应关系是：

- block 1 的 mismatched 与 block 2 的 none，`fix_svg_relative_paths` 的 AST hash 完全相同，两者都失败。
- block 1 的 none 与 block 2 的 mismatched，该函数的 AST hash 完全相同，两者都通过。
- capability none 使用不同写法，在本次公开路径案例中与上述通过候选行为一致。

这说明这些提交之间存在具体的算法差异；它没有证明模型为何选择了某种算法，也没有证明正式 evaluator 恰好因本次公开案例而判分。

为检查该差异，审计在运行前冻结了独立的公开诊断：top-level、nested、deep 三种 HTML 文档路径，每种包含本地链接、父目录链接、外部 URL 与图片链接，共 12 个输出观察。使用精确 `rel-11634` revision 对应的固定 `sphinx72` evaluator image，直接调用各快照的公开 `fix_svg_relative_paths` 函数。期望值由“先解析为文档目录相对目标，再从全局 `_images` 表达相对 URI”推导，保留 query/fragment 与外部 URL。

| 已提交候选 | 12 项公开路径输出与几何期望一致的项数 |
| --- | --- |
| capability none | 12 / 12 |
| mismatched r1 | 6 / 12 |
| none r1 | 12 / 12 |
| none r2 | 6 / 12 |
| mismatched r2 | 12 / 12 |

失败候选的 top-level 与外部 URL 控制仍一致；nested/deep 的本地、父目录和图片路径多出了 `html` 或 `_build/html` 路径段。这是公开函数的后验诊断，不是新的 task score。正式 target/regression 结果维持原值。

实际 memory 的 scope 很窄：Sphinx 3.5-era `sphinx.util.typing` 中，将 `_struct.Struct` 的实现模块名归一化为公开的 `struct.Struct`，并明确限制只处理该 module/qualified-name 组合。它与本任务的 SVG 路径重定位无关。在五份候选的改动中，没有看到该 helper 或归一化映射被移植；memory 暴露本身也不能证明模型采用了它，或因它分心而犯错。

因此，本轮支持的结论是：同一 reader 在这个任务上存在解题轨迹变化；当前两对结果未显示无关 memory 的方向一致效应。这个 forced-exposure 诊断也没有测试 retrieval 是否能正确 abstain、累积记忆是否保持旧能力，或任何全局不回归保证。

公开诊断的五份快照前后哈希不变，五个本次拥有的容器均只读、network-none 并已清理，无 provider 调用。最初审计因该 scenario 存在多个 revision route，在创建容器前停止；该失败记录保留，后续明确匹配任务 revision，未猜测 image。

可复核材料：

- 第一批三候选诊断计划（`artifacts/rsi-memory-v1/diagnostics/sphinx-svg-unrelated-production-audit-002.plan.json`）与结果、production 元数据（`artifacts/rsi-memory-v1/diagnostics/sphinx-svg-unrelated-production-audit-002.json`）。
- 第二对候选的同一公开诊断计划（`artifacts/rsi-memory-v1/diagnostics/sphinx-svg-unrelated-production-audit-003.plan.json`）与结果（`artifacts/rsi-memory-v1/diagnostics/sphinx-svg-unrelated-production-audit-003.json`）。
- 独立解释：全部期望值、函数 AST hashes、原始材料 hashes、两对正式结果与计数（`artifacts/rsi-memory-v1/diagnostics/sphinx-svg-unrelated-retention-interpretation-001.json`）。
