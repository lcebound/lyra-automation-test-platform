from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from LyraTestAgent.tools.hybrid_search import (
    build_vectors,
    corpus_id,
    dense_scores,
    rank_documents,
    rank_documents_with_index,
    reciprocal_rank_fusion,
    settings,
    vector_client,
    embedding_chunks,
)
from LyraTestAgent.tools.symbol_lookup import search_lyra_source
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests, _entry_semantics
from LyraTestAgent.tools.context_builder import build_testspec_context


def test_unrecognized_paraphrase_does_not_claim_complete_implementation_coverage():
    context = build_testspec_context(user_request="人物先腾空，再回到地面", similar_tests=[], related_sources=[])
    assert not context["intent_hints"]["retrieval_coverage"]["complete"]


def test_empty_method_annotation_is_not_overridden_by_skip_state_prose():
    assert _entry_semantics({"summary": "不能跳过死亡状态"}, {"semantic_terms": []}) == set()


def test_runtime_metadata_never_creates_source_relevance(tmp_path):
    index = tmp_path / "symbols.jsonl"
    index.write_text(
        json.dumps(
            {
                "symbol": "ULyraAbilitySet",
                "type": "UCLASS",
                "module": "LyraGame",
                "header": "Source/LyraGame/AbilitySet.h",
            }
        ),
        encoding="utf-8",
    )
    assert search_lyra_source("验证天气系统的昼夜月相", index, retrieval_mode="bm25") == []


def test_strict_dense_requires_real_index_and_auto_reports_fallback(tmp_path):
    config = {**settings(), "vector_path": str(tmp_path / "missing")}
    with patch("LyraTestAgent.tools.hybrid_search.settings", return_value=config):
        with pytest.raises(RuntimeError, match="Missing"):
            rank_documents("jump", ["jump leaves ground"], kind="tests", mode="dense")
        with pytest.warns(RuntimeWarning, match="lexical fallback"):
            results = rank_documents("jump", ["jump leaves ground"], kind="tests", mode="auto")
    assert results[0][1]["mode"] == "bm25"
    assert "Missing" in results[0][1]["fallback_reason"]


def test_rrf_combines_ranks_and_does_not_double_count_duplicate_ids():
    values = reciprocal_rank_fusion([[2, 2, 1], [1, 2]], 60)
    assert values[1] == values[2] == 1 / 61 + 1 / 62


def test_dynamic_rule_corpora_build_and_query_the_same_snapshot_across_threads(tmp_path):
    np = pytest.importorskip("numpy")
    pytest.importorskip("qdrant_client")

    class Encoder:
        def passage_embed(self, texts, **kwargs):
            return iter(np.array([1., 0.]) if "jump" in value else np.array([0., 1.]) for value in texts)

        def query_embed(self, query):
            return iter([np.array([1., 0.])])

    config = {**settings(), "mode": "hybrid", "auto_rerank": False,
              "embedding_model": "test-dynamic", "vector_path": str(tmp_path),
              "qdrant_url": "", "dense_min_score": .5}
    with (
        patch("LyraTestAgent.tools.hybrid_search.settings", return_value=config),
        patch("LyraTestAgent.tools.hybrid_search.encoder", return_value=Encoder()),
    ):
        corpora = [["jump after spawn", "fire"], ["jump after respawn", "reload"]] * 2
        with ThreadPoolExecutor(2) as pool:
            rows = list(pool.map(lambda texts: rank_documents_with_index("jump", texts, kind="game_rules"), corpora))
        assert all(values[0][0] == 0 and values[0][1]["mode"] == "hybrid" for values in rows)
        assert all(not meta.get("fallback_reason") for values in rows for _, meta in values)
    vector_client(config).close()


def test_dynamic_rule_index_failure_reports_fallback_and_strict_mode_refuses():
    config = {**settings(), "mode": "auto"}
    with (
        patch("LyraTestAgent.tools.hybrid_search.settings", return_value=config),
        patch("LyraTestAgent.tools.hybrid_search.build_vectors", side_effect=OSError("index unavailable")),
    ):
        with pytest.warns(RuntimeWarning, match="Cannot prepare"):
            rows = rank_documents_with_index("jump", ["jump leaves ground"], kind="game_rules")
        assert rows[0][1]["mode"] == "bm25"
        assert "index unavailable" in rows[0][1]["fallback_reason"]
        config["mode"] = "dense"
        with pytest.raises(OSError, match="index unavailable"):
            rank_documents_with_index("jump", ["jump leaves ground"], kind="game_rules")


def test_auto_keeps_hybrid_evidence_if_reranker_fails_but_strict_mode_raises():
    config = {**settings(), "auto_rerank": True}
    with (
        patch("LyraTestAgent.tools.hybrid_search.settings", return_value=config),
        patch("LyraTestAgent.tools.hybrid_search.dense_scores", return_value={0: 0.9}),
        patch("LyraTestAgent.tools.hybrid_search._reranker", side_effect=ImportError("missing reranker")),
    ):
        with pytest.warns(RuntimeWarning, match="reranker fallback"):
            rows = rank_documents("jump", ["jump leaves ground"], kind="tests", mode="auto")
        assert rows[0][1]["mode"] == "hybrid"
        assert rows[0][1]["dense_cosine"] == 0.9
        assert "missing reranker" in rows[0][1]["fallback_reason"]
        with pytest.raises(ImportError):
            rank_documents("jump", ["jump leaves ground"], kind="tests", mode="hybrid_rerank")


def test_multiple_platform_cases_do_not_duplicate_method_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("LYRA_RAG_MODE", "bm25")
    cases, methods = tmp_path / "cases.jsonl", tmp_path / "methods.jsonl"
    cases.write_text(
        "\n".join(
            json.dumps({"name": "jump", "implementation": {"run_filter": "Jump", "file": "Test.cpp"}}) for _ in range(3)
        ),
        encoding="utf-8",
    )
    methods.write_text(
        json.dumps({"id": "Test.cpp::Jump", "run_filter": "Jump", "name": "Jump", "semantic_terms": ["jump"]}),
        encoding="utf-8",
    )
    assert len(retrieve_similar_tests("jump", cases, method_index_path=methods)) == 1


def test_real_qdrant_persistence_stale_detection_and_worker_threads(tmp_path):
    # Real database with a tiny deterministic encoder tests plumbing, not semantic quality.
    np = pytest.importorskip("numpy")
    pytest.importorskip("qdrant_client")

    class Encoder:
        def passage_embed(self, texts, **kwargs):
            return iter([np.array([1.0, 0.0]), np.array([0.0, 1.0])])

        def query_embed(self, query):
            return iter([np.array([1.0, 0.0])])

    config = {
        **settings(),
        "embedding_model": "test-encoder",
        "vector_path": str(tmp_path),
        "dense_min_score": 0.5,
        "qdrant_url": "",
    }
    with patch("LyraTestAgent.tools.hybrid_search.encoder", return_value=Encoder()):
        first = build_vectors(["jump", "fire"], "tests", config)
        assert not first["reused"]
        assert build_vectors(["jump", "fire"], "tests", config)["reused"]
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda _: dense_scores("leap", ["jump", "fire"], "tests", config), range(4)))
        assert all(set(row) == {0} for row in result)
        with pytest.raises(RuntimeError, match="Stale"):
            dense_scores("leap", ["jump edited", "fire"], "tests", config)
        assert first["fingerprint"] != corpus_id(["jump", "fire"], {**config, "embedding_model": "other"})
        # Changing one document should reuse the other persisted vector.
        changed = build_vectors(["jump edited", "fire"], "tests", config)
        assert changed["embedded_count"] == 1
        assert dense_scores("leap", ["jump edited", "fire"], "tests", config).keys() == {0}
    vector_client(config).close()


def test_long_document_tail_is_indexed_and_retrieved_as_its_parent(tmp_path):
    np = pytest.importorskip("numpy")
    pytest.importorskip("qdrant_client")
    from tokenizers import Tokenizer, models, pre_tokenizers

    words = [f"word{i}" for i in range(160)] + ["tailneedle", "other"]
    tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0, **{word: i + 1 for i, word in enumerate(words)}}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()

    class Encoder:
        model = SimpleNamespace(tokenizer=tokenizer)

        def passage_embed(self, texts, **kwargs):
            return iter(np.array([1., 0.]) if "tailneedle" in text else np.array([0., 1.]) for text in texts)

        def query_embed(self, query):
            return iter([np.array([1., 0.])])

    config = {**settings(), "embedding_model": "test-tokenizer", "vector_path": str(tmp_path),
              "embedding_max_tokens": 40, "chunk_overlap_tokens": 4, "qdrant_url": "", "dense_min_score": .5}
    documents = [" ".join(words[:-1]), "other"]
    with patch("LyraTestAgent.tools.hybrid_search.encoder", return_value=Encoder()):
        chunks, parents = embedding_chunks(documents, config)
        assert len(chunks) > len(documents)
        assert all(len(tokenizer.encode(chunk).ids) <= 40 for chunk in chunks)
        assert all(any(word in chunk.split() for chunk, parent in zip(chunks, parents) if parent == 0) for word in words[:-1])
        built = build_vectors(documents, "tests", config)
        assert built["document_count"] == 2
        assert built["count"] == len(chunks)
        assert set(dense_scores("tailneedle", documents, "tests", config)) == {0}
        assert build_vectors(documents, "tests", config)["reused"]
    vector_client(config).close()
