from __future__ import annotations

import argparse
import json
from pathlib import Path

from LyraTestAgent.tools.hybrid_search import build_vectors, settings, _reranker, local_path
from LyraTestAgent.tools.test_retriever import build_test_documents
from LyraTestAgent.tools.symbol_lookup import source_documents


def main():
    parser = argparse.ArgumentParser(description="Build local persistent Qdrant indexes from current JSONL evidence")
    parser.add_argument("--indexes", type=Path, default=Path("LyraTestAgent/indexes"))
    args = parser.parse_args()
    tests = build_test_documents(args.indexes / "platform_test_cases.jsonl", args.indexes / "cqtest_methods.jsonl")
    sources = source_documents(args.indexes / "lyra_symbols.jsonl")
    for kind, texts in (("tests", [text for _, text, _, _ in tests]), ("sources", [text for _, text in sources])):
        print(json.dumps(build_vectors(texts, kind, settings()), ensure_ascii=False), flush=True)
    config = settings()
    if config.get("auto_rerank"):
        _reranker(
            config["reranker_model"],
            str(local_path(config["model_cache"])),
            config["threads"],
            config["reranker_max_tokens"],
        )
        print(json.dumps({"reranker": config["reranker_model"], "status": "ready"}), flush=True)


if __name__ == "__main__":
    main()
