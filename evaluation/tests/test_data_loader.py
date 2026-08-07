from __future__ import annotations

import json

from evaluation.config import DATASET_REGISTRY, DatasetSpec
from evaluation.data_loader import (
    corpus_document_to_unified,
    iter_corpus_documents,
    iter_json_records,
    load_qa_samples,
)


def test_json_and_jsonl_are_both_supported(tmp_path):
    records = [{"id": "a", "text": "A"}, {"id": "b", "text": "B"}]
    array_path = tmp_path / "array.json"
    jsonl_path = tmp_path / "lines.json"
    array_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    jsonl_path.write_text("\n".join(json.dumps(item) for item in records) + "\n", encoding="utf-8")

    assert list(iter_json_records(array_path)) == records
    assert list(iter_json_records(jsonl_path)) == records


def test_musique_duplicate_sources_merge_in_input_order(tmp_path):
    path = tmp_path / "musique.json"
    rows = [
        {"id": "Title", "text": "first", "metadata": {"lang": "en"}},
        {"id": "Other", "text": "Other: middle"},
        {"id": "Title", "text": "second"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    documents = list(iter_corpus_documents(path, "musique"))
    assert [doc["id"] for doc in documents] == ["Title", "Other"]
    assert documents[0]["text"] == "Title: first\n\nTitle: second"
    assert documents[0]["metadata"]["source_id"] == "Title"


def test_qa_internal_ids_do_not_collapse_duplicate_original_ids(tmp_path):
    qa_path = tmp_path / "qa.json"
    qa_path.write_text(
        json.dumps([
            {"_id": "same", "question": "q1", "answer": "a1"},
            {"_id": "same", "question": "q2", "answer": "a2"},
            {"question": "q3", "answer": "a3"},
        ]),
        encoding="utf-8",
    )
    spec = DatasetSpec("hotpotqa", qa_path, "corpus", tmp_path / "c", "kb")

    samples = load_qa_samples(spec)
    assert [item["id"] for item in samples] == ["hotpotqa:0", "hotpotqa:1", "hotpotqa:2"]
    assert samples[0]["original_id"] == samples[1]["original_id"] == "same"
    assert samples[2]["original_id"].startswith("generated-")


def test_unified_doc_keeps_source_id_and_adds_missing_title(tmp_path):
    path = tmp_path / "corpus.jsonl"
    path.write_text(json.dumps({"id": "Alpha", "text": "body"}) + "\n", encoding="utf-8")
    document = next(iter_corpus_documents(path, "other"))
    unified = corpus_document_to_unified(document, "corpus")

    assert unified["meta"]["source"] == "Alpha"
    assert unified["meta"]["source_id"] == "Alpha"
    assert unified["json_content"]["page_0"][-1]["text"] == "Alpha: body"


def test_nq_and_popqa_share_one_physical_index():
    nq = DATASET_REGISTRY["nq"]
    popqa = DATASET_REGISTRY["popqa"]
    assert nq.corpus_key == popqa.corpus_key == "2021wiki"
    assert nq.kb_id == popqa.kb_id
    assert nq.corpus_path == popqa.corpus_path

