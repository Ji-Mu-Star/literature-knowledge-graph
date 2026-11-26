---
name: literature-knowledge-graph
description: 当用户要求从带 JATS paragraph_id 的两篇或多篇论文材料构建可回查证据的知识图谱、抽取实体关系、跨篇对齐、执行图谱查询或增量更新时使用；不适用于无段落定位的裸 PDF 解析或不需要图谱与证据绑定的普通单篇摘要。
---

# 文献知识图谱构建

## 用途与边界

将段落索引论文材料转换为六类实体、八类关系、逐字证据、保守跨篇对齐记录和可执行查询。输入必须包含 `source_id + paragraph_id + text`；位置只能写 JATS 段落 ID，不得虚构 PDF 页码。裸 PDF 需先由其他工具解析为带稳定段落 ID 的材料包。

论文原文与 manifest 是唯一事实来源。不得依据领域常识、文件名或领域标签补全实体、数值、DOI、作者、页码或实验条件；未报告、无法判断和源内冲突必须分别保留。`primary-material.json` 的根元数据只属于第一篇，第二篇不得继承。

## 标准调用序列

平台安装目录通常为 `/skills/weekly-skill`，本地竞赛目录为 `/app/submission`。先读实际的 `/input/task.md`、`/input/case.json` 和 `environment/resources.yaml`，以 `task.md` 的原始 `output_contract` 为准。以下命令中的文件路径是运行时路径，不是 Skill 内硬编码资源。

```bash
SKILL_DIR=/skills/weekly-skill
INPUT_DIR=/input
WORK_DIR=/app/work
OUTPUT_DIR=/app/output
mkdir -p "$WORK_DIR" "$OUTPUT_DIR"

python3 -B "$SKILL_DIR/scripts/ingest.py" \
  --input "$INPUT_DIR" --resources environment/resources.yaml \
  --work "$WORK_DIR" --output "$OUTPUT_DIR"
python3 -B "$SKILL_DIR/scripts/extract.py" prepare --work "$WORK_DIR"
```

### 1. 摄入与实体抽取

`ingest.py` 以 `material.json` 为段落主索引，生成 `corpus.json`、`provenance.json` 和任务契约副本；单篇文件用于回退，`secondary-publisher.xml` 仅用于公式与上下标核对。缺失、JSON/XML 错误和元数据不一致写入 `issues.log`，不可处理时尽早写诚实的 `result.json`。

对 `extraction_batches/` 中每个批次，按 `prompts/entity_extraction.md` 抽取，将严格 JSON 保存为 `extraction_responses/<batch_id>.json`。每发一次模型请求立即执行：

```bash
python3 -B "$SKILL_DIR/scripts/extract.py" record-call --work "$WORK_DIR" --stage entity
python3 -B "$SKILL_DIR/scripts/extract.py" validate --work "$WORK_DIR"
```

若生成 `extraction_retry_requests/`，每批只纠正一次，响应写入 `extraction_responses_retry/`，随后运行 `validate --retry`。仍不合法的批次或条目记为 partial，不得伪造通过。无模型时只能使用 `heuristic` 降级，最终结果必须保持 partial。

### 2. 保守对齐与关系抽取

```bash
python3 -B "$SKILL_DIR/scripts/align.py" --work "$WORK_DIR"
python3 -B "$SKILL_DIR/scripts/relations.py" prepare --work "$WORK_DIR"
```

篇内大小写、全半角、连字符、复数和显式别名由脚本归一。跨篇同名默认 `kept_separate`；只有共享强标识或经双篇证据验证的裁决才能合并。疑难候选按 `prompts/alignment_adjudication.md` 写入 `alignment_decisions.json`，再运行 `align.py --decisions ... --record-call`。相同通用术语可形成带双篇证据的 `same_concept` 软边，但不表示相同样品、模型实例、数据集或条件。

对 `relation_batches/` 按 `prompts/relation_extraction.md` 生成 `relation_responses/<batch_id>.json`，逐次记录 relation 调用，再执行：

```bash
python3 -B "$SKILL_DIR/scripts/relations.py" validate --work "$WORK_DIR"
# 若要求重试：响应写 relation_responses_retry/ 后加 --retry，仅一次。
```

普通边只能有单篇证据；综述转述标 `reported`，条件与数值只能来自该边 quote。跨篇只允许 `same_concept`。冲突双方保留，不裁决谁正确。

### 3. 导出、真实查询与增量演示

```bash
python3 -B "$SKILL_DIR/scripts/export.py" --work "$WORK_DIR" --output "$OUTPUT_DIR"
python3 -B "$SKILL_DIR/scripts/query.py" demo \
  --graph "$OUTPUT_DIR/graph.json" --output "$OUTPUT_DIR/queries.json"
python3 -B "$SKILL_DIR/scripts/update.py" --demo \
  --work "$WORK_DIR" --output "$OUTPUT_DIR/change_record.json"
```

`query.py demo` 从实际图自动执行实体/别名证据、关系路径、跨篇概念对照三个有结果查询，并执行一个明确无结果查询；稀疏图无法支持时如实减少成功查询并由验证报错，不得补造结果。`update.py --demo` 以第一篇为基图、第二篇模拟后加入，保留旧编号并输出变更集。

若 `task.md` 要求图谱摘要之外的答案，依据已验证图和证据写 `work/answer.json`；额外交付字段写入 `work/result_extras.json`，不得覆盖 `case_id`、状态、证据或运行记录。需要模型汇总时逐次运行 `export.py --record-summary-call`，汇总不超过 6 次。

```bash
python3 -B "$SKILL_DIR/scripts/export.py" \
  --work "$WORK_DIR" --output "$OUTPUT_DIR" --finalize
python3 -B "$SKILL_DIR/scripts/validate.py" \
  --work "$WORK_DIR" --output "$OUTPUT_DIR"
```

验证失败时先修复对应响应并重跑相关步骤。只有明确需要隔离坏节点/边时才加 `--repair`；被隔离对象写入 `quarantine.json`，结果保持 partial。

## 输入与输出

| 输入 | 用途 |
|---|---|
| `task.md`、`case.json` | 原始输出契约与 `case_id` |
| `corpus-manifest.json` | DOI、题名、作者、hash、许可证的唯一权威来源 |
| `material.json` | 两篇段落的定位主索引 |
| `primary-material.json`、`secondary-material.json` | 两篇独立论文材料及回退段落 |
| `secondary-publisher.xml` | 仅核对第二篇线性化公式与上下标 |

最终目录必须包含 `result.json`、`graph.json`、`graph.md`、`graph.graphml`、`queries.json`、`change_record.json` 和 `validation_report.json`。`result.json` 至少覆盖 `case_id`、`status`、`status_reason`、`answer`、`graph_files`、`queries`、`evidence`、`uncertainty`、`merge_log`、`conflicts`、`change_record`、`provenance.papers`、`run_info.steps_completed/issues` 以及原 `output_contract` 的其他字段。状态只使用 `success`、`partial`、`uncertain`、`refused`。

## 异常处理

| 异常 | 处置 |
|---|---|
| 文件缺失或 JSON/XML 无法解析 | 列明文件和错误；能处理的部分继续并标 partial，核心材料不可用时 refused |
| quote 非逐字子串 | 单次重试；仍失败则丢弃或隔离并记日志，不带病入图 |
| 同名但身份不明 | `kept_separate`，记录理由；不得强行合并 |
| 跨篇结论冲突 | 双方边及证据保留，写 `conflicts`，不裁决 |
| 查询无结果 | 返回 `no_result`、原因、检索别名和范围 |
| 模型非法 JSON | 该批重试一次；仍失败保留其他合法结果并标 partial |
| 预算将尽 | 停止新模型调用，汇总 checkpoint 中已有结果并标 partial |

模型调用软上限分别为实体 20、关系 20、对齐 6、汇总 6，总软上限 54，为 64 次总预算保留余量。解析、归一、导出、查询、更新和验证均不调用模型。所有步骤落盘，图编号按确定性排序分配，输出不写当前时间。

## 最小合成示例

`examples/input/` 是明确标注 **SYNTHETIC EXAMPLE** 的虚构数据，不是正式案例或真实论文结论。`examples/output/` 是由下列命令实际生成的示例产物，预期因 heuristic 降级而为 partial。

```bash
SKILL_DIR=/app/submission
python3 -B "$SKILL_DIR/scripts/ingest.py" --input "$SKILL_DIR/examples/input" \
  --resources "$SKILL_DIR/examples/environment/resources.yaml" \
  --work /app/work/example --output /app/output/example
python3 -B "$SKILL_DIR/scripts/extract.py" prepare --work /app/work/example
python3 -B "$SKILL_DIR/scripts/extract.py" heuristic --work /app/work/example
python3 -B "$SKILL_DIR/scripts/align.py" --work /app/work/example
python3 -B "$SKILL_DIR/scripts/relations.py" prepare --work /app/work/example
python3 -B "$SKILL_DIR/scripts/relations.py" heuristic --work /app/work/example
python3 -B "$SKILL_DIR/scripts/export.py" --work /app/work/example --output /app/output/example
python3 -B "$SKILL_DIR/scripts/query.py" demo --graph /app/output/example/graph.json --output /app/output/example/queries.json
python3 -B "$SKILL_DIR/scripts/update.py" --demo --work /app/work/example --output /app/output/example/change_record.json
python3 -B "$SKILL_DIR/scripts/export.py" --work /app/work/example --output /app/output/example --finalize
python3 -B "$SKILL_DIR/scripts/validate.py" --work /app/work/example --output /app/output/example
```

## 限制与维护

不解析图像像素、补充附件或底层临床/实验数据，不推断其数值。heuristic 仅识别显式英文类型标签和动词模式，只用于无模型降级及合成演示，不是通用 NLP。查询路径默认有向；`same_concept` 不参与普通关系路径。通用增量接口见 `docs/method.md`。

版本：1.0.0。依赖：Python 3.9+，仅标准库，无安装步骤。文件包括 `SKILL.md`、九个 Python 脚本、三个提示模板、三个 JSON Schema、合成输入与实际生成示例输出、方法文档及 `GITHUB_URL.txt`。许可证：CC0-1.0。最终自查以 `validation_report.json` 的 `error_count: 0` 为准。
