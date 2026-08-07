"""Stage 2: retrieve and persist ordered contexts without answer generation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from evaluation.checkpoint import AppendOnlyCheckpoint, atomic_write_json, ensure_manifest
from evaluation.config import DatasetSpec, query_results_dir
from evaluation.data_loader import load_qa_samples


def run_parameters(
    spec: DatasetSpec,
    query_mode: str,
    max_qa_samples: int | None,
    top_k: int,
    max_results: int,
    index_manifest: dict[str, Any],
) -> dict[str, Any]:
    return {
        "dataset": spec.name,
        "qa_path": str(spec.qa_path.resolve()),
        "max_qa_samples": max_qa_samples,
        "query_mode": query_mode,
        "top_k": top_k,
        "max_results": max_results,
        "corpus_key": spec.corpus_key,
        "kb_id": spec.kb_id,
        "index_fingerprint": index_manifest.get("fingerprint"),
    }


def ensure_run_manifest(
    spec: DatasetSpec,
    query_mode: str,
    results_dir: Path,
    max_qa_samples: int | None,
    top_k: int,
    max_results: int,
    index_manifest: dict[str, Any],
) -> dict[str, Any]:
    output_dir = query_results_dir(results_dir, spec.name, query_mode)
    return ensure_manifest(
        output_dir / "run_manifest.json",
        run_parameters(
            spec, query_mode, max_qa_samples, top_k, max_results, index_manifest,
        ),
    )


def _contexts_from_result(result: dict[str, Any]) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for rank, item in enumerate(result.get("data", []), start=1):
        source_ids = item.get("source_id") or []
        contexts.append({
            "rank": rank,
            "content": str(item.get("content", "")),
            "chunk_id": str(source_ids[0]) if source_ids else "",
            "source": str(item.get("kb_name", "")),
            "score": float(item.get("score", 0.0)),
        })
    return contexts


async def run_stage2_async(
    spec: DatasetSpec,
    adapter,
    results_dir: Path,
    index_manifest: dict[str, Any],
    query_mode: str = "naive",
    max_qa_samples: int | None = None,
    top_k: int = 10,
    max_results: int = 20,
    max_concurrent_queries: int = 4,
    resume: bool = True,
) -> list[dict[str, Any]]:
    """Retrieve pending questions concurrently and checkpoint each completion."""
    if query_mode not in {"naive", "rerank"}:
        raise ValueError("query_mode must be 'naive' or 'rerank'")
    if max_concurrent_queries < 1:
        raise ValueError("max_concurrent_queries must be >= 1")

    output_dir = query_results_dir(results_dir, spec.name, query_mode)
    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_run_manifest(
        spec, query_mode, results_dir, max_qa_samples, top_k, max_results, index_manifest,
    )
    if not resume:
        for stale_name in (
            ".checkpoint_stage3.jsonl",
            "answer_results.json",
            "evaluation_results.json",
        ):
            (output_dir / stale_name).unlink(missing_ok=True)
    checkpoint = AppendOnlyCheckpoint(output_dir / ".checkpoint_stage2.jsonl", resume=resume)
    samples = load_qa_samples(spec, max_samples=max_qa_samples)
    completed_ids = checkpoint.successful_ids()
    semaphore = asyncio.Semaphore(max_concurrent_queries)

    async def retrieve_one(sample: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            base = {
                "id": sample["id"],
                "original_id": sample["original_id"],
                "question": sample["question"],
                "ground_truth": sample["ground_truth"],
            }
            try:
                result = await adapter.retrieve(
                    question=sample["question"],
                    spec=spec,
                    query_mode=query_mode,
                    top_k=top_k,
                    max_results=max_results,
                    request_id=f"eval-stage2-{sample['id']}",
                )
                if not result.get("success"):
                    raise RuntimeError(result.get("message") or "retrieval failed")
                return {
                    **base,
                    "status": "success",
                    "retrieved_context": _contexts_from_result(result),
                    "query_parameters": {
                        "query_mode": query_mode,
                        "top_k": top_k,
                        "max_results": max_results,
                    },
                    "query_info": result.get("query_info", {}),
                }
            except Exception as exc:  # one failed sample must not abort the dataset
                return {
                    **base,
                    "status": "failed",
                    "retrieved_context": [],
                    "error": f"{type(exc).__name__}: {exc}",
                    "query_parameters": {
                        "query_mode": query_mode,
                        "top_k": top_k,
                        "max_results": max_results,
                    },
                }

    tasks = [
        asyncio.create_task(retrieve_one(sample))
        for sample in samples
        if sample["id"] not in completed_ids
    ]
    for task in asyncio.as_completed(tasks):
        checkpoint.append(await task)

    state = checkpoint.load_latest()
    public_results: list[dict[str, Any]] = []
    for sample in samples:
        record = state.get(sample["id"])
        if record is None:
            record = {
                **sample,
                "status": "failed",
                "retrieved_context": [],
                "error": "missing checkpoint record",
            }
        public_results.append({
            "id": sample["id"],
            "original_id": sample["original_id"],
            "question": sample["question"],
            "ground_truth": sample["ground_truth"],
            "retrieved_context": record.get("retrieved_context", []),
            "status": record.get("status", "failed"),
            "error": record.get("error"),
            "query_parameters": record.get("query_parameters", {}),
            "query_info": record.get("query_info", {}),
        })
    atomic_write_json(output_dir / "retrieved_context.json", public_results)
    return public_results


def run_stage2(*args, **kwargs) -> list[dict[str, Any]]:
    return asyncio.run(run_stage2_async(*args, **kwargs))
