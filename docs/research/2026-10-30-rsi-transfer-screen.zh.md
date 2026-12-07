# RSI迁移任务筛选：2026-10-30

优先选择 **xarray6461→7220** 做development小对照；pytest7571→7672只适合作为便宜的能力/送达对照。当前证据不足以诚实地给出2–3条都适合主要学习实验的独立自然任务。Requests暂缓，Pylint保留为未完成代码筛选的备选。

本轮只读取公开issue、source历史生产代码和已授权的target初始代码；没有读取target PR解法、私有测试或reference bodies，也没有调用模型、构建、安装或启动容器。Requests、xarray、Pylint的公开target正文在后续隔离补充指令到达前已批量打开，因此三组全部转development。旧confirmation descriptor保持原样，新的曝光事件在审计JSON中单独记录，不能继续称为独立确认。

## 首选：xarray的回调层级，而不是重复旧patch

[source6444](https://github.com/pydata/xarray/issues/6444)报告scalar参与where时keep_attrs失败。source base为`851dadeb0338403e5021c3fbe80cbc9127ee672d`；历史PR6461于2022-04-12合并为`0cd5285c56c5375da9f4d27836ec41eea4d069f3`。target base为`3aa75c8d00a4a2d4acf10d80f76b937cadb666b7`，source fix是其祖先，且旧closure实现仍在。直接回放旧patch没有实现增量。

具体可复用的source调查流程有三个步骤。先确认attrs列表来自哪些对象：DataArray路径只收集符合类型的输入，所以Python scalar参与后，列表下标不能再当作原始cond/x/y参数位置。再跟踪同一个keep_attrs callback的多个调用点：它既进入坐标合并，又进入DataArray本身的attrs合并。最后检查坐标合并内部每个Variable传入的attrs列表与callback默认context；不能只看最外层x.attrs。[source computation](https://github.com/pydata/xarray/blob/851dadeb0338403e5021c3fbe80cbc9127ee672d/xarray/core/computation.py)、[source merge](https://github.com/pydata/xarray/blob/851dadeb0338403e5021c3fbe80cbc9127ee672d/xarray/core/merge.py)。

[target7220](https://github.com/pydata/xarray/issues/7220)已经指出旧lambda和坐标属性覆盖，但作者明确不理解跨多层merge的传播。上述调查方法因此可能填补诊断流程的缺口。**这仍是迁移假设**：尚无实际source agent轨迹证明它发现了这些调用关系。如果source记录只有scalar症状与最终一行改动，就应记录“没有获得预期额外流程知识”，不能由看过target的研究者替它补写。

初始production allowlist建议只含`xarray/core/computation.py`；`xarray/core/merge.py`是允许只读追踪的依赖。PR head38ef3b相对source base只有这一份生产文件变化。source base到最终merge还包含其他mainline变更，不能将它们冒认为该source修复。未来实际source候选若改动其他生产文件，须完整保留inventory并显式amend，不能静默丢弃。

## 其他候补的保留与否决

- **pytest7571→7672：能力/送达对照。** source修复handler teardown恢复，target题面已经指出重复setter覆盖初始值，并直接描述所需保存规则。额外历史很可能只是重复题面；其小范围可用于确认reader能做完整目标，不能因为容易成功就当作学习增益。[source issue](https://github.com/pytest-dev/pytest/issues/7569)、[target issue](https://github.com/pytest-dev/pytest/issues/7672)。
- **Requests3362→3481：先核对公开症状与初始状态。** source曾增加apparent_encoding fallback，而target初始utils又回到encoding未知时yield bytes。历史ancestry成立，但相关实现没有保留；公开报告版本和row初始状态不能直接等同。这不是已证明的导入错误，须先做公开reproducer的对齐。[source issue](https://github.com/psf/requests/issues/3359)、[target issue](https://github.com/psf/requests/issues/3481)、[target初始utils](https://github.com/psf/requests/blob/b2f6173a3833153f57d9e3baa6728c5cc46c0b29/requests/utils.py)。
- **Pylint6528→6964：未完成代码筛选。** source公开语义区分basename过滤与full-path过滤，target报告Windows递归ignore-paths问题；后续隔离指令到达后没有继续读取其target代码。因此修复是否已存在、历史经验是否有增量均未知，不能列为可立即运行的主要任务。[source issue](https://github.com/pylint-dev/pylint/issues/6471)、[target issue](https://github.com/pylint-dev/pylint/issues/6964)。

## 后续小对照与最小受控课程

先由opaque evaluator完成source/target的原始FAIL/regPASS与reference PASS/regPASS资格检查，固定环境后再比较AstraLOW的无记忆、原机制、人工选取合法source历史。人工选择不是数学上界；target-aware筛选文档不能进入writer或reader。

若自然source过程没有产生需要的调查知识，可以在真实xarray旧base上另行冻结一个**authored development课程**：围绕公开scalar/DataArray/Dataset例子记录keep_attrs调用点、对象类型及传入attrs列表，并解决source scalar问题；课程不挂载target材料，记录真实试验，不将事后解释冒充轨迹。它检验明确提供领域流程知识是否有用，不能称为自然历史迁移或独立确认。若合法人工历史也不能带来可重复的完整目标收益，应先诊断任务能力、信息与反馈，再扩大机制搜索。

审计与逐项否决：`artifacts/rsi-memory-v1/discovery/2026-10-30-transfer-screen/transfer-screen.json`。公共文件缓存仅7份文件、约337KB，不是完整checkout或环境准入；source-only与target-aware目录分开，所有完整文件均重新验证Git blob ID。
