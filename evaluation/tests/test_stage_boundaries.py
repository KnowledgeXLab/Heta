from __future__ import annotations

import asyncio
import json

from evaluation.config import DatasetSpec, query_results_dir
from evaluation.stage2_retrieval import run_stage2_async
from evaluation.stage3_answering import run_stage3_async


def _spec(tmp_path):
    qa_path = tmp_path / "qa.json"
    qa_path.write_text(
        json.dumps([
            {"id": "raw-a", "question": "q1", "answer": "a1"},
            {"id": "raw-b", "question": "q2", "answer": "a2"},
        ]),
        encoding="utf-8",
    )
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text('{"id":"doc","text":"text"}\n', encoding="utf-8")
    return DatasetSpec("sample", qa_path, "sample", corpus, "eval_sample")


class FakeAdapter:
    def __init__(self):
        self.retrieve_calls: list[tuple[str, str]] = []
        self.answer_calls: list[str] = []
        self.fail_q2_once = True

    async def retrieve(self, *, question, query_mode, **_kwargs):
        self.retrieve_calls.append((question, query_mode))
        if question == "q2" and self.fail_q2_once:
            self.fail_q2_once = False
            raise RuntimeError("temporary")
        return {
            "success": True,
            "data": [{
                "content": f"context-{question}",
                "source_id": [f"chunk-{question}"],
                "kb_name": f"source-{question}",
                "score": 0.5,
            }],
            "query_info": {"retrieval_strategy": query_mode},
        }

    async def answer(self, *, question, content_texts, **_kwargs):
        self.answer_calls.append(question)
        assert content_texts == [f"context-{question}"]
        return {"q1": "a1", "q2": "a2"}[question]


def test_failed_queries_retry_successes_skip_and_stage_boundaries_hold(tmp_path):
    spec = _spec(tmp_path)
    adapter = FakeAdapter()
    index_manifest = {"fingerprint": "index-v1"}

    first = asyncio.run(run_stage2_async(
        spec, adapter, tmp_path / "results", index_manifest, max_qa_samples=2,
    ))
    assert [item["status"] for item in first] == ["success", "failed"]
    second = asyncio.run(run_stage2_async(
        spec, adapter, tmp_path / "results", index_manifest, max_qa_samples=2,
    ))
    assert [item["id"] for item in second] == ["sample:0", "sample:1"]
    assert [item["status"] for item in second] == ["success", "success"]
    assert adapter.retrieve_calls.count(("q1", "naive")) == 1
    assert adapter.retrieve_calls.count(("q2", "naive")) == 2
    assert not adapter.answer_calls  # stage 2 never calls the answer LLM

    answers = asyncio.run(run_stage3_async(
        spec, adapter, tmp_path / "results", index_manifest, max_qa_samples=2,
    ))
    assert [item["prediction"] for item in answers] == ["a1", "a2"]
    assert len(adapter.retrieve_calls) == 3  # stage 3 never retrieves
    asyncio.run(run_stage3_async(
        spec, adapter, tmp_path / "results", index_manifest, max_qa_samples=2,
    ))
    assert adapter.answer_calls == ["q1", "q2"]


def test_naive_and_rerank_outputs_are_isolated(tmp_path):
    spec = _spec(tmp_path)
    adapter = FakeAdapter()
    adapter.fail_q2_once = False
    index_manifest = {"fingerprint": "index-v1"}
    for mode in ("naive", "rerank"):
        asyncio.run(run_stage2_async(
            spec,
            adapter,
            tmp_path / "results",
            index_manifest,
            query_mode=mode,
            max_qa_samples=2,
        ))
    assert (query_results_dir(tmp_path / "results", "sample", "naive") / "retrieved_context.json").exists()
    assert (query_results_dir(tmp_path / "results", "sample", "rerank") / "retrieved_context.json").exists()

