"""Read benchmark QA/corpus files without modifying the source datasets."""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evaluation.config import DatasetSpec, get_dataset_spec


def _first_non_whitespace(path: Path) -> str:
    with path.open("r", encoding="utf-8") as stream:
        while chunk := stream.read(8192):
            stripped = chunk.lstrip()
            if stripped:
                return stripped[0]
    return ""


def _iter_json_array(path: Path, chunk_size: int = 1024 * 1024) -> Iterator[dict[str, Any]]:
    """Incrementally decode a top-level JSON array."""
    decoder = json.JSONDecoder()
    buffer = ""
    position = 0
    started = False
    eof = False

    with path.open("r", encoding="utf-8") as stream:
        while True:
            if position >= len(buffer) and not eof:
                buffer = stream.read(chunk_size)
                position = 0
                eof = not buffer
            while position < len(buffer) and buffer[position].isspace():
                position += 1
            if not started:
                if position >= len(buffer):
                    if eof:
                        raise ValueError(f"Empty JSON array file: {path}")
                    continue
                if buffer[position] != "[":
                    raise ValueError(f"Expected a JSON array in {path}")
                position += 1
                started = True

            while True:
                while position < len(buffer) and (
                    buffer[position].isspace() or buffer[position] == ","
                ):
                    position += 1
                if position < len(buffer) and buffer[position] == "]":
                    return
                try:
                    value, end = decoder.raw_decode(buffer, position)
                except json.JSONDecodeError:
                    if eof:
                        raise ValueError(f"Incomplete or invalid JSON array in {path}")
                    buffer = buffer[position:] + stream.read(chunk_size)
                    position = 0
                    eof = stream.tell() == path.stat().st_size
                    continue
                if not isinstance(value, dict):
                    raise ValueError(f"Expected object records in {path}, got {type(value).__name__}")
                yield value
                position = end
                if position > chunk_size:
                    buffer = buffer[position:]
                    position = 0
                break


def iter_json_records(path: Path | str) -> Iterator[dict[str, Any]]:
    """Read either a standard JSON array or line-delimited JSON records."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    if _first_non_whitespace(path) == "[":
        yield from _iter_json_array(path)
        return

    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}: {exc}") from exc
            if not isinstance(value, dict):
                raise ValueError(f"Expected object at {path}:{line_number}")
            yield value


def _stable_missing_id(dataset: str, row_index: int, record: dict[str, Any]) -> str:
    payload = json.dumps(
        [dataset, row_index, record.get("question", ""), record.get("answer", "")],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "generated-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def load_qa_samples(
    dataset: str | DatasetSpec,
    max_samples: int | None = None,
) -> list[dict[str, Any]]:
    """Load QA rows with a collision-free internal ID based on dataset and row."""
    spec = get_dataset_spec(dataset) if isinstance(dataset, str) else dataset
    samples: list[dict[str, Any]] = []
    for row_index, record in enumerate(iter_json_records(spec.qa_path)):
        if max_samples is not None and len(samples) >= max_samples:
            break
        original_id = record.get("id", record.get("_id"))
        if original_id is None or str(original_id).strip() == "":
            original_id = _stable_missing_id(spec.name, row_index, record)
        samples.append({
            "id": f"{spec.name}:{row_index}",
            "original_id": str(original_id),
            "row_number": row_index + 1,
            "dataset": spec.name,
            "question": str(record.get("question", "")),
            "ground_truth": record.get("answer", ""),
        })
    return samples


def _with_title(document_id: str, text: str) -> str:
    title = document_id.strip()
    body = text.strip()
    if not title:
        return body
    if body.casefold().startswith(title.casefold()):
        return body
    return f"{title}: {body}"


def _normalise_corpus_record(record: dict[str, Any]) -> dict[str, Any]:
    document_id = str(record.get("id", "")).strip()
    if not document_id:
        raise ValueError("Corpus record is missing a non-empty id")
    metadata = dict(record.get("metadata") or {})
    metadata["id"] = document_id
    metadata["source_id"] = document_id
    return {
        "id": document_id,
        "text": _with_title(document_id, str(record.get("text", ""))),
        "metadata": metadata,
    }


def iter_corpus_documents(
    corpus_path: Path | str,
    corpus_key: str,
    max_samples: int | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield normalized corpus docs; MuSiQue duplicate IDs are merged in order."""
    if corpus_key != "musique":
        count = 0
        for record in iter_json_records(corpus_path):
            if max_samples is not None and count >= max_samples:
                break
            yield _normalise_corpus_record(record)
            count += 1
        return

    merged: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for record in iter_json_records(corpus_path):
        normalized = _normalise_corpus_record(record)
        document_id = normalized["id"]
        if document_id not in merged:
            merged[document_id] = normalized
        else:
            merged[document_id]["text"] += "\n\n" + normalized["text"]
            merged[document_id]["metadata"].update(normalized["metadata"])
    for index, document in enumerate(merged.values()):
        if max_samples is not None and index >= max_samples:
            break
        yield document


def corpus_document_to_unified(document: dict[str, Any], dataset_name: str) -> dict[str, Any]:
    """Convert one normalized corpus record to Heta's UnifiedDoc schema."""
    document_id = document["id"]
    meta = {
        **document.get("metadata", {}),
        "source": document_id,
        "source_id": document_id,
        "dataset": dataset_name,
        "file_type": "benchmark_corpus",
        "total_pages": 1,
    }
    return {
        "meta": meta,
        "json_content": {
            "page_0": [{"id": "merge_text_0", "type": "merge_text", "text": document["text"]}],
        },
    }
