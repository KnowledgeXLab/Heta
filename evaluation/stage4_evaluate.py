"""Stage 4: reference-compatible multiset token F1 evaluation."""

from __future__ import annotations

import json
import re
import string
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.checkpoint import atomic_write_json
from evaluation.config import DatasetSpec, query_results_dir
from evaluation.stage2_retrieval import ensure_run_manifest


_REFERENCES_RE = re.compile(r"(?im)^\s*(?:#+\s*)?references\s*:?.*$")
_CITATION_RE = re.compile(r"\[\s*\d+\s*(?:,\s*\d+\s*)*\]")
_ASCII_PUNCTUATION_TABLE = str.maketrans("", "", string.punctuation)


def strip_heta_references(text: str) -> str:
    """Remove inline numeric citations and a trailing References section."""
    text = str(text or "")
    match = _REFERENCES_RE.search(text)
    if match:
        text = text[: match.start()]
    return _CITATION_RE.sub(" ", text).strip()


def normalize_answer(text: Any) -> str:
    cleaned = strip_heta_references(str(text or "")).lower()
    cleaned = cleaned.translate(_ASCII_PUNCTUATION_TABLE)
    return " ".join(cleaned.split())


def token_f1(prediction: Any, ground_truth: Any) -> float:
    """Compute bag-of-token F1; empty predictions always score zero."""
    predicted_tokens = normalize_answer(prediction).split()
    truth_tokens = normalize_answer(ground_truth).split()
    if not predicted_tokens or not truth_tokens:
        return 0.0
    common = Counter(predicted_tokens) & Counter(truth_tokens)
    overlap = sum(common.values())
    if overlap == 0:
        return 0.0
    precision = overlap / len(predicted_tokens)
    recall = overlap / len(truth_tokens)
    return 2 * precision * recall / (precision + recall)


def run_stage4(
    spec: DatasetSpec,
    results_dir: Path,
    query_mode: str = "naive",
    *,
    index_manifest: dict[str, Any] | None = None,
    max_qa_samples: int | None = None,
    top_k: int | None = None,
    max_results: int = 20,
) -> dict[str, Any]:
    output_dir = query_results_dir(results_dir, spec.name, query_mode)
    if index_manifest is not None and top_k is not None:
        ensure_run_manifest(
            spec,
            query_mode,
            results_dir,
            max_qa_samples,
            top_k,
            max_results,
            index_manifest,
        )
    elif not (output_dir / "run_manifest.json").exists():
        raise FileNotFoundError(f"Run manifest does not exist: {output_dir / 'run_manifest.json'}")
    answers_path = output_dir / "answer_results.json"
    if not answers_path.exists():
        raise FileNotFoundError(f"Stage 3 output does not exist: {answers_path}")
    with answers_path.open("r", encoding="utf-8") as stream:
        answers = json.load(stream)

    scores = [token_f1(item.get("prediction", ""), item.get("ground_truth", "")) for item in answers]
    successful = sum(bool(str(item.get("prediction", "")).strip()) for item in answers)
    result = {
        "dataset": spec.name,
        "query_mode": query_mode,
        "sample_count": len(answers),
        "successful_answers": successful,
        "failed_answers": len(answers) - successful,
        "avg_f1": round(sum(scores) / len(scores), 4) if scores else 0.0,
    }
    atomic_write_json(output_dir / "evaluation_results.json", result)
    return result
