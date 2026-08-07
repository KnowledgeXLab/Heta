"""Thin adapter over HetaDB's production indexing, retrieval, and answer code."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evaluation.checkpoint import atomic_write_json
from evaluation.config import DatasetSpec
from evaluation.data_loader import corpus_document_to_unified, iter_corpus_documents


SHORT_ANSWER_INSTRUCTION = (
    "Return only the shortest answer span that answers the question. "
    "Do not add an explanation, preamble, or references."
)
EVALUATION_KB_KIND = "hetadb_offline_evaluation"


class HetaDBAdapter:
    """Use the same Python core used by HetaDB's online API."""

    def __init__(self) -> None:
        self._workspace_root: Path | None = None

    @property
    def workspace_root(self) -> Path:
        if self._workspace_root is None:
            from hetadb.core.file_processor import ConfigManager

            self._workspace_root = ConfigManager().get_workspace_root()
        return self._workspace_root

    def default_top_k(self) -> int:
        from hetadb.utils.load_config import get_query_defaults

        return int(get_query_defaults()["top_k"])

    def index_config_snapshot(self) -> dict[str, Any]:
        """Return model names and index settings that affect physical artifacts."""
        from hetadb.core.file_processor import ConfigManager

        manager = ConfigManager()
        llm = manager.get_llm_config()
        embedding = manager.get_embedding_config()
        chunk = manager.get_chunk_rechunk_settings()
        graph = manager.get_graph_config()
        dedup = manager.get_graph_dedup_config()
        prompts = manager.get_prompt_config()
        prompt_payload = json.dumps(
            asdict(prompts), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        return {
            "build_model": llm.model,
            "embedding_model": embedding.model,
            "embedding_dim": embedding.dim,
            "chunk_size": chunk.chunk_size,
            "chunk_overlap": chunk.overlap,
            "chunk_merge_top_k": chunk.top_k,
            "chunk_merge_nprobe": chunk.nprobe,
            "chunk_merge_threshold": chunk.merge_threshold,
            "chunk_merge_max_rounds": chunk.max_rounds,
            "chunk_merge_candidate_count": chunk.num_topk_param,
            "graph_batch_size": graph.batch_size,
            "graph_persist_raw": graph.persist_raw_graph,
            "dedup_max_rounds": dedup.max_rounds,
            "node_dedup_top_k": dedup.node_top_k,
            "node_similarity_threshold": dedup.node_sim_threshold,
            "node_temperature": dedup.node_temperature,
            "relation_dedup_top_k": dedup.rel_top_k,
            "relation_similarity_threshold": dedup.rel_sim_threshold,
            "relation_temperature": dedup.rel_temperature,
            "kg_prompt_sha256": hashlib.sha256(prompt_payload.encode("utf-8")).hexdigest(),
        }

    def physical_index_exists(self, spec: DatasetSpec) -> bool:
        kb_path = self.workspace_root / "kb" / spec.kb_id
        kb_meta = kb_path / "_meta.json"
        try:
            metadata = json.loads(kb_meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return (
            metadata.get("kind") == EVALUATION_KB_KIND
            and metadata.get("corpus_key") == spec.corpus_key
            and (kb_path / spec.kb_dataset / "_meta.json").exists()
        )

    def physical_index_fingerprint(self, spec: DatasetSpec) -> str | None:
        kb_meta = self.workspace_root / "kb" / spec.kb_id / "_meta.json"
        try:
            metadata = json.loads(kb_meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if (
            metadata.get("kind") != EVALUATION_KB_KIND
            or metadata.get("corpus_key") != spec.corpus_key
        ):
            return None
        value = metadata.get("index_fingerprint")
        return str(value) if value else None

    def record_index_fingerprint(self, spec: DatasetSpec, fingerprint: str) -> None:
        kb_path = self._ensure_evaluation_kb(spec)
        kb_meta = kb_path / "_meta.json"
        metadata = json.loads(kb_meta.read_text(encoding="utf-8"))
        metadata["index_fingerprint"] = fingerprint
        atomic_write_json(kb_meta, metadata)

    def _ensure_evaluation_kb(self, spec: DatasetSpec) -> Path:
        """Create an owned KB root, refusing to overwrite an unmarked user KB."""
        kb_path = self.workspace_root / "kb" / spec.kb_id
        kb_meta = kb_path / "_meta.json"
        if kb_path.exists():
            try:
                metadata = json.loads(kb_meta.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    f"Refusing to use unmarked existing KB directory: {kb_path}"
                ) from exc
            if (
                metadata.get("kind") != EVALUATION_KB_KIND
                or metadata.get("corpus_key") != spec.corpus_key
            ):
                raise RuntimeError(
                    f"Refusing to overwrite non-evaluation KB '{spec.kb_id}'"
                )
            return kb_path

        kb_path.mkdir(parents=True)
        atomic_write_json(
            kb_meta,
            {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "kind": EVALUATION_KB_KIND,
                "corpus_key": spec.corpus_key,
            },
        )
        return kb_path

    @staticmethod
    def _parse_stage(spec: DatasetSpec, max_samples: int | None):
        def parse(paths, _config):
            from hetadb.core.stages.parse import ParseStageResult

            paths.text_json_out.mkdir(parents=True, exist_ok=True)
            output = paths.text_json_out / "corpus.jsonl"
            count = 0
            with output.open("w", encoding="utf-8") as stream:
                for document in iter_corpus_documents(
                    spec.corpus_path, spec.corpus_key, max_samples=max_samples,
                ):
                    unified = corpus_document_to_unified(document, paths.dataset_name)
                    stream.write(json.dumps(unified, ensure_ascii=False) + "\n")
                    count += 1
            return ParseStageResult(has_text=count > 0, has_tables=False, has_images=False)

        return parse

    def build_index(
        self,
        spec: DatasetSpec,
        max_samples: int | None = None,
    ) -> None:
        """Build one isolated evaluation KB using an injected corpus parser."""
        self._ensure_evaluation_kb(spec)

        from common.tasks import TaskStatus, create_task, get_task
        from hetadb.core.file_processor import run_file_processing

        task = create_task(
            "evaluation_index",
            metadata={"kb_name": spec.kb_id, "dataset": spec.kb_dataset, "mode": 0},
        )
        run_file_processing(
            task.task_id,
            self.workspace_root,
            spec.kb_id,
            spec.kb_dataset,
            mode=0,
            parse_stage_runner=self._parse_stage(spec, max_samples),
        )
        completed = get_task(task.task_id)
        if completed is None or completed.status != TaskStatus.COMPLETED:
            detail = completed.error or completed.message if completed else "task disappeared"
            raise RuntimeError(f"HetaDB index build failed for {spec.corpus_key}: {detail}")

    async def retrieve(
        self,
        question: str,
        spec: DatasetSpec,
        query_mode: str,
        top_k: int,
        max_results: int,
        request_id: str,
    ) -> dict[str, Any]:
        from hetadb.core.chat_processor import retrieve_knowledge

        return await retrieve_knowledge(
            query=question,
            top_k=top_k,
            kb_id=spec.kb_id,
            kb_name="",
            user_id="evaluation",
            max_results=max_results,
            request_id=request_id,
            query_mode=query_mode,
        )

    async def answer(
        self,
        question: str,
        content_texts: list[str],
        request_id: str,
        concise: bool = True,
    ) -> str:
        from hetadb.core.retrieval.kb_querier import generate_answer_from_content

        return await generate_answer_from_content(
            query=question,
            content_texts=content_texts,
            request_id=request_id,
            answer_instruction=SHORT_ANSWER_INSTRUCTION if concise else None,
        )
