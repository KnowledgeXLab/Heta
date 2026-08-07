"""Fixed dataset registry and path helpers for the HetaDB benchmark."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_DATASETS = (
    "2wikimultihopqa",
    "hotpotqa",
    "musique",
    "nq",
    "popqa",
)


@dataclass(frozen=True)
class DatasetSpec:
    """Static mapping from one QA dataset to its physical corpus index."""

    name: str
    qa_path: Path
    corpus_key: str
    corpus_path: Path
    kb_id: str
    kb_dataset: str = "corpus"


def _spec(name: str, corpus_key: str, corpus_file: str) -> DatasetSpec:
    return DatasetSpec(
        name=name,
        qa_path=REPO_ROOT / "datasets" / f"{name}.json",
        corpus_key=corpus_key,
        corpus_path=REPO_ROOT / "datasets" / "kg_input" / corpus_file,
        kb_id=f"heta_eval_{corpus_key}",
    )


DATASET_REGISTRY: dict[str, DatasetSpec] = {
    "2wikimultihopqa": _spec(
        "2wikimultihopqa", "2wikimultihopqa", "2wikimultihopqa_corpus_kg_input.json",
    ),
    "hotpotqa": _spec("hotpotqa", "hotpotqa", "hotpotqa_corpus_kg_input.json"),
    "musique": _spec("musique", "musique", "musique_corpus_kg_input.json"),
    "nq": _spec("nq", "2021wiki", "2021wiki_corpus_kg_input.jsonl"),
    "popqa": _spec("popqa", "2021wiki", "2021wiki_corpus_kg_input.jsonl"),
}


def get_dataset_spec(name: str) -> DatasetSpec:
    key = name.strip().lower()
    try:
        return DATASET_REGISTRY[key]
    except KeyError as exc:
        supported = ", ".join(DEFAULT_DATASETS)
        raise ValueError(f"Unknown dataset '{name}'. Supported datasets: {supported}") from exc


def unique_corpus_specs(dataset_names: list[str] | tuple[str, ...]) -> list[DatasetSpec]:
    """Return one representative spec per corpus, preserving requested order."""
    result: list[DatasetSpec] = []
    seen: set[str] = set()
    for name in dataset_names:
        spec = get_dataset_spec(name)
        if spec.corpus_key not in seen:
            result.append(spec)
            seen.add(spec.corpus_key)
    return result


def query_results_dir(results_dir: Path, dataset: str, query_mode: str) -> Path:
    return Path(results_dir) / "query" / dataset / query_mode


def index_manifest_path(results_dir: Path, corpus_key: str) -> Path:
    return Path(results_dir) / "index" / corpus_key / "manifest.json"

