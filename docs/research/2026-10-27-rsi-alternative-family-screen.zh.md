# 下一组 development 任务的环境与公共信息筛选

当前结论：不建议立即启动新 provider。Django 的现有环境最接近可复用，但本次限额筛选的两组任务都没有建立足够干净的信息增量。环境可用不能代替任务可迁移性。

这份笔记只用于任务选择，不能进入 source writer/proposer。未读取 target PR 解法、私有测试或 reference bodies；未调用模型、启动容器、构建或安装。

## 三个环境候补

| 候补 | 已有条件 | 未解决条件 |
| --- | --- | --- |
| Django | 本机有三套固定 evaluator image、16任务的 exact-revision route、专用 solver image | 本地8条关系中6条 source PR较晚、2条同PR同base；新正向任务需要重新导入、固定 contract 和资格检查 |
| pytest | 官方7571→7672是不同PR/base的正向关系；本机有pytest7/8镜像缓存 | 任务属于6.0历史，没有对应当前 evaluator route；公共信息增量、依赖和运行成本尚未核实 |
| Flask | 本地4步 authored reimplementation scenario；存在版本镜像缓存 | 唯一官方4045→4039关系同PR/base；authored序列只能作为明确标注的机制对照，不能充当独立自然历史任务 |

环境元数据、精确镜像、版本、PR/base/time和test-selector数量固定在 `artifacts/rsi-memory-v1/diagnostics/alternative-repo-environment-scan-001.json`。这里没有把selector数量当运行时间，也没有把缓存当任务准入。

## Django16560→34355：排除下一轮 primary

[source34338](https://code.djangoproject.com/ticket/34338)要求约束验证支持自定义错误code；[target34355](https://code.djangoproject.com/ticket/34355)要求BaseConstraint参数改为keyword-only并兼容旧调用。这确有构造函数、子类传递和序列化的概念联系，但官方source初始版本已经包含target所要求的位置参数弃用逻辑、warning和keyword-only未来签名。source历史生产diff的上下文也包含这些代码。

关键区别是时间：source PR创建于2023-02-16，target PR创建于02-20；然而source base在02-23提交，晚于target base的02-22。source merge也在02-23。不能只根据PR创建时间认定这是一组没有未来信息的历史经历。source问题早已公开，因而可以另行设计较早base的counterfactual exercise；直接使用现有官方source row则会混入答案相关上下文。

这项判断只比较了[source初始生产文件](https://github.com/django/django/blob/51c9bb7cd16081133af4f0ab6d06572660309730/django/db/models/constraints.py)和[target初始生产文件](https://github.com/django/django/blob/31cd2852cb86197d5f3f5a637184a078ab0615f8/django/db/models/constraints.py)，没有查看target PR解法。

## Django15695→27064：真实联系，但暂缓

[source33710](https://code.djangoproject.com/ticket/33710)涉及RenameIndex反复正向/逆向执行时的数据库状态和幂等性。其生产修复在旧新名称相同时跳过DDL。[target27064](https://code.djangoproject.com/ticket/27064)是长期存在的RenameIndex功能议题，包含自动检测及向后兼容要求。

这一组的source修复commit `11310e9abbdd784aea4ba50451144fc9c239f71f` 恰好就是target初始base；source PR、提交到target PR的顺序可以成立。不能因为修复已存在就断言经验无用：真实失败试验仍可能传递索引身份、数据库状态和避免冗余操作的知识。但target初始代码已明确体现这个no-op，而待实现部分更偏向autodetector的规划、配对和操作顺序。当前没有发现足够强的额外信息缺口。

此外，公共issue覆盖完整功能，target初始版本却已经具备RenameIndex操作，说明不能把整张issue当作这一row的精确验收范围。source报告的PostgreSQL故障与未来所选evaluator的数据库配置及覆盖关系也未建立。应先澄清公开任务范围与native contract，再决定是否值得能力校准。[target初始操作代码](https://github.com/django/django/blob/11310e9abbdd784aea4ba50451144fc9c239f71f/django/db/migrations/operations/models.py)、[target初始autodetector](https://github.com/django/django/blob/11310e9abbdd784aea4ba50451144fc9c239f71f/django/db/migrations/autodetector.py)。

下一步优先考虑对已固定元数据的pytest7571→7672做公共信息缺口筛选；通过后才投入环境准入。此次两个Django候补均未被选为provider任务。精确commit时间、ancestry、公共spec hash和生产blob hash保存在 `artifacts/rsi-memory-v1/diagnostics/django-two-pair-public-screen-001.json`。
