"""Stage 3: answer only from the contexts persisted by stage 2."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from evaluation.checkpoint import AppendOnlyCheckpoint, atomic_write_json
from evaluation.config import DatasetSpec, query_results_dir
from evaluation.stage2_retrieval import ensure_run_manifest


async def run_stage3_async(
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
    concise_answers: bool = True,
) -> list[dict[str, Any]]:
    if max_concurrent_queries < 1:
        raise ValueError("max_concurrent_queries must be >= 1")
    output_dir = query_results_dir(results_dir, spec.name, query_mode)
    ensure_run_manifest(
        spec, query_mode, results_dir, max_qa_samples, top_k, max_results, index_manifest,
    )
    retrieval_path = output_dir / "retrieved_context.json"
    if not retrieval_path.exists():
        raise FileNotFoundError(f"Stage 2 output does not exist: {retrieval_path}")
    with retrieval_path.open("r", encoding="utf-8") as stream:
        retrieval_records = json.load(stream)

    if not resume:
        (output_dir / "evaluation_results.json").unlink(missing_ok=True)
    checkpoint = AppendOnlyCheckpoint(output_dir / ".checkpoint_stage3.jsonl", resume=resume)
    completed_ids = checkpoint.successful_ids()
    semaphore = asyncio.Semaphore(max_concurrent_queries)

    async def answer_one(record: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            base = {
                "id": record["id"],
                "question": record["question"],
                "ground_truth": record.get("ground_truth", ""),
                "retrieved_context": record.get("retrieved_context", []),
            }
            try:
                if record.get("status") != "success":
                    raise RuntimeError("stage 2 retrieval failed")
                content_texts = [
                    str(context.get("content", ""))
                    for context in record.get("retrieved_context", [])
                    if str(context.get("content", "")).strip()
                ]
                if not content_texts:
                    raise RuntimeError("stage 2 returned no context")
                prediction = await adapter.answer(
                    question=record["question"],
                    content_texts=content_texts,
                    request_id=f"eval-stage3-{record['id']}",
                    concise=concise_answers,
                )
                prediction = str(prediction or "").strip()
                if not prediction:
                    raise RuntimeError("answer LLM returned an empty prediction")
                return {**base, "prediction": prediction, "status": "success"}
            except Exception as exc:  # failed answers are scored as empty and retried later
                return {
                    **base,
                    "prediction": "",
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                }

    tasks = [
        asyncio.create_task(answer_one(record))
        for record in retrieval_records
        if record["id"] not in completed_ids
    ]
    for task in asyncio.as_completed(tasks):
        checkpoint.append(await task)

    state = checkpoint.load_latest()
    public_results: list[dict[str, Any]] = []
    for record in retrieval_records:
        answer = state.get(record["id"], {})
        public_results.append({
            "id": record["id"],
            "question": record["question"],
            "ground_truth": record.get("ground_truth", ""),
            "retrieved_context": record.get("retrieved_context", []),
            "prediction": answer.get("prediction", ""),
        })
    atomic_write_json(output_dir / "answer_results.json", public_results)
    return public_results


def run_stage3(*args, **kwargs) -> list[dict[str, Any]]:
    return asyncio.run(run_stage3_async(*args, **kwargs))
