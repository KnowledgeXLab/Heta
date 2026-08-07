from __future__ import annotations

import json

import pytest

from evaluation.checkpoint import ManifestMismatchError
from evaluation.config import DatasetSpec
from evaluation.data_loader import iter_corpus_documents
from evaluation.stage1_index import run_stage1
from evaluation.stage2_retrieval import run_stage2
from evaluation.stage3_answering import run_stage3
from evaluation.stage4_evaluate import run_stage4


class SmokeAdapter:
    def __init__(self, answers):
        self.answers = answers
        self.built: list[str] = []

    def index_config_snapshot(self):
        return {"build_model": "mock", "embedding_model": "mock"}

    def physical_index_exists(self, spec):
        return spec.corpus_key in self.built

    def build_index(self, spec, max_samples=None):
        documents = list(iter_corpus_documents(spec.corpus_path, spec.corpus_key, max_samples))
        assert len(documents) == 10
        self.built.append(spec.corpus_key)

    async def retrieve(self, *, question, query_mode, **_kwargs):
        return {
            "success": True,
            "data": [{
                "content": f"evidence for {question}",
                "source_id": [f"chunk-{question}"],
                "kb_name": f"source-{question}",
                "score": 1.0,
            }],
            "query_info": {"retrieval_strategy": query_mode},
        }

    async def answer(self, *, question, **_kwargs):
        return self.answers[question]


def test_five_dataset_four_stage_smoke_builds_four_indexes(tmp_path):
    corpus_keys = ["2wikimultihopqa", "hotpotqa", "musique", "2021wiki"]
    corpus_paths = {}
    for corpus_key in corpus_keys:
        path = tmp_path / f"{corpus_key}.jsonl"
        path.write_text(
            "".join(
                json.dumps({"id": f"{corpus_key}-{i}", "text": f"text {i}"}) + "\n"
                for i in range(12)
            ),
            encoding="utf-8",
        )
        corpus_paths[corpus_key] = path

    datasets = ["2wikimultihopqa", "hotpotqa", "musique", "nq", "popqa"]
    specs = []
    answers = {}
    for dataset in datasets:
        qa_path = tmp_path / f"{dataset}.json"
        rows = [
            {"_id": "duplicate", "question": f"{dataset}-q{i}", "answer": f"{dataset}-a{i}"}
            for i in range(2)
        ]
        qa_path.write_text(json.dumps(rows), encoding="utf-8")
        answers.update({row["question"]: row["answer"] for row in rows})
        corpus_key = "2021wiki" if dataset in {"nq", "popqa"} else dataset
        specs.append(DatasetSpec(
            dataset,
            qa_path,
            corpus_key,
            corpus_paths[corpus_key],
            f"heta_eval_{corpus_key}",
        ))

    # Exercise the same unique-corpus rule used by the CLI without relying on
    # the global registry paths in this synthetic smoke test.
    representatives = []
    seen = set()
    for spec in specs:
        if spec.corpus_key not in seen:
            representatives.append(spec)
            seen.add(spec.corpus_key)

    adapter = SmokeAdapter(answers)
    results_dir = tmp_path / "results"
    manifests = {
        spec.corpus_key: run_stage1(
            spec, adapter, results_dir, max_kg_samples=10,
        )
        for spec in representatives
    }
    assert len(adapter.built) == 4
    assert len(list((results_dir / "index").glob("*/manifest.json"))) == 4

    for spec in specs:
        manifest = manifests[spec.corpus_key]
        run_stage2(
            spec, adapter, results_dir, manifest, max_qa_samples=2, max_concurrent_queries=2,
        )
        run_stage3(
            spec, adapter, results_dir, manifest, max_qa_samples=2, max_concurrent_queries=2,
        )
        metrics = run_stage4(
            spec,
            results_dir,
            index_manifest=manifest,
            max_qa_samples=2,
            top_k=10,
        )
        assert metrics["sample_count"] == 2
        assert metrics["avg_f1"] == 1.0

    assert len(list((results_dir / "query").glob("*/naive/evaluation_results.json"))) == 5


def test_physical_index_mismatch_requires_force_across_results_dirs(tmp_path):
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text('{"id":"doc","text":"text"}\n', encoding="utf-8")
    spec = DatasetSpec("sample", tmp_path / "qa", "sample", corpus, "heta_eval_sample")

    class FingerprintAdapter:
        config_version = 1
        fingerprint = None
        builds = 0

        def index_config_snapshot(self):
            return {"version": self.config_version}

        def physical_index_exists(self, _spec):
            return self.fingerprint is not None

        def physical_index_fingerprint(self, _spec):
            return self.fingerprint

        def record_index_fingerprint(self, _spec, fingerprint):
            self.fingerprint = fingerprint

        def build_index(self, _spec, max_samples=None):
            self.builds += 1

    adapter = FingerprintAdapter()
    run_stage1(spec, adapter, tmp_path / "results-a")
    adapter.config_version = 2
    with pytest.raises(ManifestMismatchError, match="Physical index mismatch"):
        run_stage1(spec, adapter, tmp_path / "results-b")
    run_stage1(spec, adapter, tmp_path / "results-b", force_rebuild=True)
    assert adapter.builds == 2
