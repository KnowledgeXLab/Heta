"""Command-line orchestration for the four-stage HetaDB benchmark."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path


if __package__ in {None, ""}:
    repository_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repository_root))
    sys.path.insert(0, str(repository_root / "src"))

from evaluation.adapters.hetadb_adapter import HetaDBAdapter
from evaluation.config import (
    DEFAULT_DATASETS,
    DEFAULT_RESULTS_DIR,
    get_dataset_spec,
    query_results_dir,
    unique_corpus_specs,
)
from evaluation.stage1_index import load_index_manifest, run_stage1
from evaluation.stage2_retrieval import run_stage2
from evaluation.stage3_answering import run_stage3
from evaluation.stage4_evaluate import run_stage4


logger = logging.getLogger("evaluation")


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return parsed


def _parse_stages(raw: str) -> list[int]:
    if raw.strip().lower() == "all":
        return [1, 2, 3, 4]
    parts = [part for part in re.split(r"[+,]", raw) if part]
    try:
        stages = [int(part) for part in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("stages must use 1, 2, 3, 4 joined by '+'") from exc
    if not stages or any(stage not in {1, 2, 3, 4} for stage in stages):
        raise argparse.ArgumentTypeError("stages must be a subset of 1+2+3+4")
    return list(dict.fromkeys(stages))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run HetaDB's five-dataset benchmark")
    parser.add_argument("--dataset", action="append", default=[], help="one dataset; repeatable")
    parser.add_argument("--datasets", nargs="+", default=[], help="one or more datasets")
    parser.add_argument("--stages", type=_parse_stages, default=[1, 2, 3, 4])
    parser.add_argument("--query-mode", choices=("naive", "rerank"), default="naive")
    parser.add_argument("--max-kg-samples", type=_positive_int)
    parser.add_argument("--max-qa-samples", type=_positive_int)
    parser.add_argument("--top-k", type=_positive_int)
    parser.add_argument("--max-results", type=_positive_int, default=20)
    parser.add_argument("--max-concurrent-queries", type=_positive_int, default=4)
    parser.add_argument("--force-rebuild", action="store_true")
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    return parser


def run(args: argparse.Namespace) -> int:
    requested = args.dataset + args.datasets
    dataset_names = list(dict.fromkeys(name.lower() for name in (requested or DEFAULT_DATASETS)))
    try:
        specs = [get_dataset_spec(name) for name in dataset_names]
    except ValueError as exc:
        logger.error("%s", exc)
        return 2

    results_dir = args.results_dir.resolve()
    adapter = HetaDBAdapter()
    failures: list[str] = []
    failed_corpora: set[str] = set()
    index_manifests: dict[str, dict] = {}

    top_k = args.top_k
    if top_k is None and any(stage in args.stages for stage in (2, 3)):
        try:
            top_k = adapter.default_top_k()
        except Exception as exc:
            logger.error("Cannot read HetaDB query defaults: %s", exc)
            return 1

    if 1 in args.stages:
        for spec in unique_corpus_specs(dataset_names):
            try:
                logger.info("stage 1 | corpus=%s", spec.corpus_key)
                index_manifests[spec.corpus_key] = run_stage1(
                    spec,
                    adapter,
                    results_dir,
                    max_kg_samples=args.max_kg_samples,
                    force_rebuild=args.force_rebuild,
                )
            except Exception as exc:
                failed_corpora.add(spec.corpus_key)
                failures.append(f"stage 1/{spec.corpus_key}: {type(exc).__name__}: {exc}")
                logger.exception("stage 1 failed | corpus=%s", spec.corpus_key)

    for spec in specs:
        if spec.corpus_key in failed_corpora:
            logger.error("skipping dependent stages | dataset=%s", spec.name)
            continue
        try:
            index_manifest = index_manifests.get(spec.corpus_key) or load_index_manifest(
                spec, results_dir,
            )
        except Exception as exc:
            if any(stage in args.stages for stage in (2, 3, 4)):
                failures.append(f"index manifest/{spec.name}: {type(exc).__name__}: {exc}")
                logger.error("cannot load index manifest | dataset=%s | %s", spec.name, exc)
            continue

        dataset_top_k = top_k
        if dataset_top_k is None and 4 in args.stages:
            saved_run_manifest = (
                query_results_dir(results_dir, spec.name, args.query_mode) / "run_manifest.json"
            )
            try:
                with saved_run_manifest.open("r", encoding="utf-8") as stream:
                    dataset_top_k = int(json.load(stream)["parameters"]["top_k"])
            except Exception as exc:
                failures.append(
                    f"run manifest/{spec.name}: {type(exc).__name__}: {exc}"
                )
                logger.error("cannot read saved top-k | dataset=%s | %s", spec.name, exc)
                continue

        dataset_failed = False
        if 2 in args.stages:
            try:
                if not adapter.physical_index_exists(spec):
                    raise RuntimeError(
                        f"Physical evaluation index is missing for {spec.corpus_key}"
                    )
                physical_fingerprint = adapter.physical_index_fingerprint(spec)
                if physical_fingerprint != index_manifest.get("fingerprint"):
                    raise RuntimeError(
                        f"Physical index fingerprint mismatch for {spec.corpus_key}; "
                        "rerun stage 1"
                    )
                logger.info("stage 2 | dataset=%s mode=%s", spec.name, args.query_mode)
                run_stage2(
                    spec,
                    adapter,
                    results_dir,
                    index_manifest,
                    query_mode=args.query_mode,
                    max_qa_samples=args.max_qa_samples,
                    top_k=dataset_top_k,
                    max_results=args.max_results,
                    max_concurrent_queries=args.max_concurrent_queries,
                    resume=not args.no_resume,
                )
            except Exception as exc:
                dataset_failed = True
                failures.append(f"stage 2/{spec.name}: {type(exc).__name__}: {exc}")
                logger.exception("stage 2 failed | dataset=%s", spec.name)

        if 3 in args.stages and not dataset_failed:
            try:
                logger.info("stage 3 | dataset=%s mode=%s", spec.name, args.query_mode)
                run_stage3(
                    spec,
                    adapter,
                    results_dir,
                    index_manifest,
                    query_mode=args.query_mode,
                    max_qa_samples=args.max_qa_samples,
                    top_k=dataset_top_k,
                    max_results=args.max_results,
                    max_concurrent_queries=args.max_concurrent_queries,
                    resume=not args.no_resume,
                )
            except Exception as exc:
                dataset_failed = True
                failures.append(f"stage 3/{spec.name}: {type(exc).__name__}: {exc}")
                logger.exception("stage 3 failed | dataset=%s", spec.name)

        if 4 in args.stages and not dataset_failed:
            try:
                logger.info("stage 4 | dataset=%s mode=%s", spec.name, args.query_mode)
                metrics = run_stage4(
                    spec,
                    results_dir,
                    query_mode=args.query_mode,
                    index_manifest=index_manifest,
                    max_qa_samples=args.max_qa_samples,
                    top_k=dataset_top_k,
                    max_results=args.max_results,
                )
                logger.info(
                    "complete | dataset=%s samples=%d avg_f1=%.4f",
                    spec.name,
                    metrics["sample_count"],
                    metrics["avg_f1"],
                )
            except Exception as exc:
                failures.append(f"stage 4/{spec.name}: {type(exc).__name__}: {exc}")
                logger.exception("stage 4 failed | dataset=%s", spec.name)

    if failures:
        logger.error("benchmark finished with %d failure(s):", len(failures))
        for failure in failures:
            logger.error("  %s", failure)
        return 1
    logger.info("benchmark completed successfully | results=%s", results_dir)
    return 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    raise SystemExit(run(build_parser().parse_args()))


if __name__ == "__main__":
    main()
