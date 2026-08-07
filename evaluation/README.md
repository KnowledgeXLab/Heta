# HetaDB 五数据集评测

该目录提供独立的四阶段 benchmark，直接复用 HetaDB 的正式索引、检索和回答实现，不需要启动 FastAPI：

1. 将 corpus 转换为 UnifiedDoc，并运行 chunk、KG extraction、dedup、embedding 全流程；
2. 仅检索并持久化有序 context；
3. 仅从阶段 2 的 context 生成简短答案；
4. 清理 Heta 引用并计算 multiset token F1。

## 数据与索引

| QA 数据集 | corpus | 物理 KB |
|---|---|---|
| 2WikiMultiHopQA | `2wikimultihopqa_corpus_kg_input.json` | `heta_eval_2wikimultihopqa` |
| HotpotQA | `hotpotqa_corpus_kg_input.json` | `heta_eval_hotpotqa` |
| MuSiQue | `musique_corpus_kg_input.json` | `heta_eval_musique` |
| NQ / PopQA | `2021wiki_corpus_kg_input.jsonl` | `heta_eval_2021wiki`（共享） |

源文件始终只读。扩展名为 `.json` 的三个 corpus 实际按 JSONL 流式读取，同时兼容标准 JSON 数组。HotpotQA 的内部 ID 使用“数据集 + 行号”，所以重复原始 `_id` 不会丢样本；MuSiQue 的 `answer_aliases` 不参与评分。

## 运行

先在仓库根目录准备 `config.yaml`，并确保 PostgreSQL、Milvus、Embedding 服务和 LLM 服务可用。然后执行：

```bash
python evaluation/run.py \
  --datasets 2wikimultihopqa hotpotqa musique nq popqa \
  --stages 1+2+3+4 \
  --query-mode naive
```

开发冒烟运行：

```bash
python evaluation/run.py --stages 1+2+3+4 \
  --max-kg-samples 10 --max-qa-samples 2
```

可用参数包括 `--dataset`（可重复）、`--datasets`、`--stages`、`--query-mode naive|rerank`、`--max-kg-samples`、`--max-qa-samples`、`--top-k`、`--max-results`、`--max-concurrent-queries`、`--force-rebuild`、`--no-resume` 和 `--results-dir`。

`rerank` 使用 BM25 + vector RRF；配置远程 reranker 时继续 cross-encoder 排序，否则保留 RRF 顺序，实际策略写入每条记录的 `query_info`。`--force-rebuild` 仅重建确定性命名的评测 KB。索引 manifest 不匹配时必须显式提供该参数。

## 产物与恢复

默认写入 `evaluation/results/`：

```text
index/<corpus_key>/manifest.json
query/<dataset>/<mode>/
  run_manifest.json
  .checkpoint_stage2.jsonl
  retrieved_context.json
  .checkpoint_stage3.jsonl
  answer_results.json
  evaluation_results.json
```

checkpoint 是 append-only JSONL，每条写入后 `fsync`。重启时会修复不完整尾行，跳过成功记录并重试失败记录。public JSON 使用临时文件原子替换，并恢复为原 QA 顺序。修改样本范围、query mode、top-k、max-results 或索引指纹后，旧 run manifest 会被拒绝，以免混用结果。

运行离线测试：

```bash
pytest -q evaluation/tests
```

