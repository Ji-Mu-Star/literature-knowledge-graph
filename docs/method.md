# 方法与复用说明

## 数据模型

实体类型固定为 `researcher`、`material`、`method`、`task`、`metric`、`conclusion`。每个公开节点同时保留稳定 `entity_id`、规范名、原始 surface form、别名、全部 occurrence 和首条证据的平铺字段。`source_id + paragraph_id + quote` 是证据定位的最小单位；quote 必须是指定段落的逐字子串。

关系类型为 `uses`、`compares`、`outperforms`、`supports`、`contradicts`、`measures`、`achieves`、`same_concept`。`direct` 表示原文明确陈述，`qualified` 表示原文含限定条件，`reported` 表示转述他人结果。普通边只有单篇证据；跨篇概念软边有两篇各自证据，且不合并实例或结论。

## 保守对齐的价值

朴素字符串匹配会把同名方法、通用材料或缩写误当成同一物理对象。本实现将“术语相同”与“身份相同”分开：篇内显式别名可确定性归并；跨篇只有强标识或带双篇证据的验证裁决可硬合并，其余候选保留 `kept_separate` 和可选 `same_concept`。被合并编号进入 `merged_ids` 与 `alias_of` 记录，不回收复用。

这种设计不能证明两个名称必然指不同对象，只能避免证据不足时错误合并。对齐候选仍需在真实语料上由模型或人工复核。

## 查询接口

单条请求示例：

```json
{"query_type":"entity_evidence","name":"实体名或别名"}
{"query_type":"relation_path","from":"起点","to":"终点","relation_types":["uses"],"max_depth":3}
{"query_type":"cross_source_concept","name":"共同概念"}
{"query_type":"relation","relation_type":"achieves","source_id":"可选来源"}
```

执行命令：

```bash
python3 -B scripts/query.py run --graph /app/output/graph.json \
  --request /app/work/request.json --output /app/output/query_result.json
```

结果包含查询语句、命中结果、结果子图和证据。无结果不是执行错误，返回检索范围与原因，不从外部知识补答案。

## 通用增量更新

新论文先经相同摄入、抽取、对齐和关系流程形成 incoming graph，再执行：

```bash
python3 -B scripts/update.py \
  --base-graph /app/work/base.graph.json \
  --incoming-graph /app/work/incoming.graph.json \
  --output-dir /app/work/incremental
```

基图节点 ID 保持不变，新节点从基图最大 E 编号续排。变更集分别记录 `added`、`merged`、`conflicted`、`unchanged` 的计数和明细。通用模式没有 corpus 时不能重新核对 quote，`validation.json` 会明确写 `not_checked_without_corpus`；正式运行应保留语料并另行运行全量验证。

## 可复核性与限制

脚本不生成当前时间字段，同一输入与响应产生相同图、查询和 GraphML。`validate.py` 检查 schema、逐字 quote、悬空边、类型枚举、GraphML、结果契约、3+1 查询和增量保号。示例中的 92、84 等数字仅来自虚构示例文本，不是 benchmark 或真实科研结果。

模型提取质量受输入文本和响应完整性影响；确定性脚本能验证证据位置和结构，不能证明语义抽取完全正确。摄入器可递归读取常见的嵌套段落对象，但每个段落仍必须具有明确 `source_id` 和 `paragraph_id`；不满足该最小结构的材料需先转换。运行环境未随开发材料提供正式 `resources.yaml`，因此实现不依赖第三方包，实际运行时仍须读取平台提供的资源声明。
