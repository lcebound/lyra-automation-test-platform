"""BM25 + real multilingual dense retrieval; scores are ranking signals, not probabilities."""

from __future__ import annotations

import hashlib
import json
import math
import os
import warnings
import atexit
import threading
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_VECTOR_LOCK = threading.RLock()
_MODEL_LOCK = threading.RLock()


def settings() -> dict:
    config = json.loads((ROOT / "LyraTestAgent/config/retrieval.json").read_text(encoding="utf-8"))
    for env, key in (
        ("LYRA_RAG_MODE", "mode"),
        ("LYRA_RAG_VECTOR_PATH", "vector_path"),
        ("LYRA_RAG_MODEL", "embedding_model"),
        ("LYRA_RAG_RERANKER", "reranker_model"),
        ("LYRA_RAG_QDRANT_URL", "qdrant_url"),
    ):
        if os.getenv(env):
            config[key] = os.environ[env]
    return config


def corpus_id(texts: list[str], config: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            ["token-chunks-v3", config["embedding_model"], config["embedding_max_tokens"],
             config.get("chunk_overlap_tokens", 64), texts], ensure_ascii=False
        ).encode()
    ).hexdigest()[:24]


def local_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


@lru_cache(maxsize=2)
def _client(path: str):
    from qdrant_client import QdrantClient

    client = (
        QdrantClient(url=path[4:], api_key=os.getenv("LYRA_RAG_QDRANT_API_KEY"), timeout=30)
        if path.startswith("url:")
        else QdrantClient(path=path, force_disable_check_same_thread=True)
    )
    atexit.register(client.close)
    return client


def vector_client(config: dict):
    target = "url:" + config["qdrant_url"] if config.get("qdrant_url") else str(local_path(config["vector_path"]))
    with _VECTOR_LOCK:
        return _client(target)


@lru_cache(maxsize=2)
def _encoder(model: str, cache: str, threads: int, max_tokens: int):
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=model, cache_dir=cache, threads=threads)
    model.model.tokenizer.enable_truncation(max_length=max_tokens)
    return model


def encoder(config: dict):
    with _MODEL_LOCK:
        return _encoder(
            config["embedding_model"],
            str(local_path(config["model_cache"])),
            config["threads"],
            config["embedding_max_tokens"],
        )


def embedding_chunks(texts: list[str], config: dict) -> tuple[list[str], list[int]]:
    """Cover every token, preserve original text spans, and map children to owners.

    Clone the tokenizer so changing truncation/padding cannot race inference.
    Token offsets preserve code spelling; decoding WordPiece IDs would not.
    """
    from tokenizers import Tokenizer

    model = encoder(config)
    tokenizer = getattr(getattr(model, "model", None), "tokenizer", None)
    if tokenizer is None:
        # Custom encoders used by embedding integrations may own chunking.
        return list(texts), list(range(len(texts)))
    tokenizer = Tokenizer.from_str(tokenizer.to_str())
    tokenizer.no_truncation()
    tokenizer.no_padding()
    budget = int(config["embedding_max_tokens"]) - tokenizer.num_special_tokens_to_add(False)
    if budget < 16:
        raise ValueError("embedding_max_tokens must leave at least 16 content tokens")
    overlap = min(max(0, int(config.get("chunk_overlap_tokens", 64))), budget // 4)
    chunks, parents = [], []
    for position, text_value in enumerate(texts):
        encoded = tokenizer.encode(text_value, add_special_tokens=False)
        offsets = encoded.offsets
        if len(offsets) <= budget:
            chunks.append(text_value)
            parents.append(position)
            continue
        # Include a small owner/title prefix in every subsequent child.
        prefix_end = offsets[min(32, budget // 8) - 1][1]
        prefix = text_value[:prefix_end] + "\n"
        prefix_tokens = len(tokenizer.encode(prefix, add_special_tokens=False).ids)
        window = budget - prefix_tokens - 8
        start = 0
        while start < len(offsets):
            end = min(start + window, len(offsets))
            span = text_value[offsets[start][0]:offsets[end - 1][1]]
            chunk = (prefix if start else "") + span
            # A sliced token may retokenize differently at its new boundary.
            while len(tokenizer.encode(chunk, add_special_tokens=False).ids) > budget and end > start + 1:
                end -= 1
                span = text_value[offsets[start][0]:offsets[end - 1][1]]
                chunk = (prefix if start else "") + span
            chunks.append(chunk)
            parents.append(position)
            if end == len(offsets):
                break
            start = max(start + 1, end - overlap)
    return chunks, parents


def previous_vectors(client, kind: str, config: dict) -> dict[str, list[float]]:
    """Reuse only vectors whose corpus proves the same model and encoding configuration."""
    path = local_path(config["vector_path"]) / f"{kind}.manifest.json"
    if not path.exists():
        return {}
    previous = json.loads(path.read_text(encoding="utf-8"))
    if previous.get("model") != config["embedding_model"] or not client.collection_exists(previous["collection"]):
        return {}
    points, offset = [], None
    while True:
        batch, offset = client.scroll(
            previous["collection"], limit=256, offset=offset, with_vectors=True, with_payload=True
        )
        points.extend(batch)
        if offset is None:
            break
    points.sort(key=lambda point: int(point.payload["position"]))
    texts = [point.payload["text"] for point in points]
    if corpus_id(texts, config) != previous.get("chunk_fingerprint", previous["fingerprint"]):
        return {}
    return {text: point.vector for text, point in zip(texts, points)}


def build_vectors(texts: list[str], kind: str, config: dict | None = None) -> dict:
    """Publish an immutable, fingerprinted collection only after all points were written."""
    from qdrant_client import models

    config = config or settings()
    if not texts:
        raise ValueError("Cannot index an empty corpus")
    fingerprint = corpus_id(texts, config)
    name = f"lyra_{kind}_{fingerprint}"
    client = vector_client(config)
    reused = client.collection_exists(name) and client.count(name).count == len(texts)
    embedded_count = 0
    manifest_path = local_path(config["vector_path"]) / f"{kind}.manifest.json"
    if client.collection_exists(name) and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("fingerprint") == fingerprint and client.count(name).count == manifest.get("count"):
            return {**manifest, "reused": True, "embedded_count": 0}
    chunks, parents = embedding_chunks(texts, config)
    reused = client.collection_exists(name) and client.count(name).count == len(chunks)
    if not reused:
        cached = previous_vectors(client, kind, config)
        missing = list(dict.fromkeys(text for text in chunks if text not in cached))
        if missing:
            for text, vector in zip(missing, encoder(config).passage_embed(missing, batch_size=8)):
                cached[text] = vector.tolist()
                embedded_count += 1
                if embedded_count % 64 == 0 or embedded_count == len(missing):
                    print(
                        f"Embedding {kind}: {embedded_count}/{len(missing)} changed documents",
                        file=sys.stderr,
                        flush=True,
                    )
        vectors = [cached[text] for text in chunks]
        if client.collection_exists(name):
            client.delete_collection(name)
        client.create_collection(
            name, vectors_config=models.VectorParams(size=len(vectors[0]), distance=models.Distance.COSINE)
        )
        for start in range(0, len(chunks), 64):
            client.upsert(
                name,
                points=[
                    models.PointStruct(id=i, vector=vectors[i], payload={
                        "position": i, "document_position": parents[i], "text": chunks[i],
                    })
                    for i in range(start, min(start + 64, len(chunks)))
                ],
                wait=True,
            )
    path = local_path(config["vector_path"]) / f"{kind}.manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    dimensions = client.get_collection(name).config.params.vectors.size
    manifest = {
        "collection": name,
        "count": len(chunks),
        "document_count": len(texts),
        "chunk_fingerprint": corpus_id(chunks, config),
        "fingerprint": fingerprint,
        "model": config["embedding_model"],
        "dimensions": dimensions,
        "reused": reused,
        "embedded_count": embedded_count,
    }
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return manifest


def rank_documents_with_index(query: str, texts: list[str], *, kind: str) -> list[tuple[int, dict]]:
    """Index changing, scoped corpora and query the same snapshot atomically.

    Static source/test indexes keep their explicit offline build contract.
    Product-rule subsets can change with each version/mode or request document.
    """
    config = settings()
    if not texts or not query.strip() or config["mode"] == "bm25":
        return rank_documents(query, texts, kind=kind, mode=config["mode"])
    with _VECTOR_LOCK:
        try:
            build_vectors(texts, kind, config)
        except (ImportError, RuntimeError, OSError, ValueError) as exc:
            if config["mode"] != "auto":
                raise
            reason = f"Cannot prepare {kind} vector index: {exc}"
            warnings.warn(reason, RuntimeWarning, stacklevel=2)
            rows = rank_documents(query, texts, kind=kind, mode="bm25")
            for _, metadata in rows:
                metadata["fallback_reason"] = reason
            return rows
        return rank_documents(query, texts, kind=kind, mode=config["mode"])


def dense_scores(query: str, texts: list[str], kind: str, config: dict) -> dict[int, float]:
    path = local_path(config["vector_path"])
    manifest_path = path / f"{kind}.manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"Missing {kind} vector index. Run python -m LyraTestAgent.tools.build_retrieval_index")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["fingerprint"] != corpus_id(texts, config):
        raise RuntimeError(f"Stale {kind} vector index (corpus/model changed); rebuild it")
    vector = list(encoder(config).query_embed(query))[0].tolist()
    # Expand the child pool until enough distinct parents survive. A long type
    # must not consume every candidate slot with neighboring child chunks.
    pool_limit = min(manifest["count"], config["candidate_limit"] * 3)
    with _VECTOR_LOCK:
        while True:
            points = vector_client(config).query_points(
                manifest["collection"], query=vector, limit=pool_limit, with_payload=True,
            ).points
            owners = {int(p.payload.get("document_position", p.payload["position"])) for p in points}
            if len(owners) >= config["candidate_limit"] or pool_limit >= manifest["count"]:
                break
            pool_limit = min(manifest["count"], pool_limit * 2)
    threshold = (
        config.get("source_dense_min_score", config["dense_min_score"])
        if kind == "sources"
        else config["dense_min_score"]
    )
    scores: dict[int, float] = {}
    for point in points:
        if point.score >= threshold:
            owner = int(point.payload.get("document_position", point.payload["position"]))
            scores[owner] = max(scores.get(owner, -1.0), float(point.score))
    return dict(sorted(scores.items(), key=lambda item: -item[1])[:config["candidate_limit"]])


def reciprocal_rank_fusion(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, position in enumerate(dict.fromkeys(ranking), 1):
            scores[position] = scores.get(position, 0.0) + 1.0 / (k + rank)
    return scores


@lru_cache(maxsize=8)
def lexical_index(texts: tuple[str, ...]):
    """Cache an inverted BM25 index by document content, so edits invalidate it."""
    from LyraTestAgent.tools.test_retriever import _token_list

    documents = [_token_list(text) for text in texts]
    average = sum(map(len, documents)) / len(documents)
    frequency = Counter(token for document in documents for token in set(document))
    postings: dict[str, dict[int, float]] = {}
    for i, document in enumerate(documents):
        for token, count in Counter(document).items():
            idf = math.log(1 + (len(documents) - frequency[token] + 0.5) / (frequency[token] + 0.5))
            postings.setdefault(token, {})[i] = (
                idf * count * 2.5 / (count + 1.5 * (0.25 + 0.75 * len(document) / max(1, average)))
            )
    return postings, [set(document) for document in documents]


@lru_cache(maxsize=1)
def _reranker(model: str, cache: str, threads: int, max_tokens: int = 512):
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    model = TextCrossEncoder(model_name=model, cache_dir=cache, threads=threads)
    model.model.tokenizer.enable_truncation(max_length=max_tokens)
    return model


def rank_documents(query: str, texts: list[str], *, kind: str, mode: str | None = None) -> list[tuple[int, dict]]:
    from LyraTestAgent.tools.domain_terms import expand_query
    from LyraTestAgent.tools.test_retriever import _token_list

    config = settings()
    mode = mode or config["mode"]
    if mode not in {"auto", "bm25", "dense", "hybrid", "hybrid_rerank"}:
        raise ValueError(f"Unknown retrieval mode: {mode}")
    if not query.strip() or not texts:
        return []
    query_tokens = _token_list(expand_query(query))
    postings, tokens = lexical_index(tuple(texts))
    lexical: dict[int, float] = {}
    for token in set(query_tokens):
        for i, score in postings.get(token, {}).items():
            lexical[i] = lexical.get(i, 0.0) + score
    lexical_rank = sorted(lexical, key=lambda i: (-lexical[i], i))[: config["candidate_limit"]]
    if len(set(query_tokens)) >= 4:
        # A lone generic overlap (e.g. "replication") is not sufficient evidence.
        anchors = {
            "jump",
            "crouch",
            "ammo",
            "inventory",
            "weapon",
            "health",
            "damage",
            "pickup",
            "reload",
            "camera",
            "quickbar",
            "gameplaytag",
            "falling",
            "死亡",
            "复活",
            "弹药",
            "弹匣",
            "标签",
        }
        lexical_rank = [
            i
            for i in lexical_rank
            if len(set(query_tokens) & tokens[i]) >= 2 or bool(set(query_tokens) & tokens[i] & anchors)
        ]
        lexical = {i: lexical[i] for i in lexical_rank}
    dense: dict[int, float] = {}
    fallback = ""
    active_mode = mode
    if mode != "bm25":
        try:
            dense = dense_scores(query, texts, kind, config)
            active_mode = (
                ("hybrid_rerank" if config.get("auto_rerank") and kind == "tests" else "hybrid")
                if mode == "auto"
                else mode
            )
        except (ImportError, RuntimeError, OSError, ValueError) as exc:
            if mode != "auto":
                raise
            fallback = str(exc)
            warnings.warn(f"RAG lexical fallback: {fallback}", RuntimeWarning, stacklevel=2)
            active_mode = "bm25"
    dense_rank = sorted(dense, key=lambda i: (-dense[i], i))
    rankings = (
        [lexical_rank]
        if active_mode == "bm25"
        else [dense_rank]
        if active_mode == "dense"
        else [lexical_rank, dense_rank]
    )
    fused = reciprocal_rank_fusion(rankings, config["rrf_k"])
    positions = sorted(fused, key=lambda i: (-fused[i], i))
    if not positions:
        return []
    reranked: dict[int, float] = {}
    if active_mode == "hybrid_rerank":
        if not config["reranker_model"]:
            raise ValueError("hybrid_rerank requires a multilingual reranker_model in retrieval.json")
        positions = positions[: config["reranker_candidates"]]
        try:
            with _MODEL_LOCK:
                model = _reranker(
                    config["reranker_model"],
                    str(local_path(config["model_cache"])),
                    config["threads"],
                    config["reranker_max_tokens"],
                )
            values = model.rerank(query, [texts[i] for i in positions], batch_size=4)
            reranked = dict(zip(positions, map(float, values)))
            positions.sort(key=lambda i: -reranked[i])
        except (ImportError, RuntimeError, OSError, ValueError) as exc:
            if mode != "auto":
                raise
            active_mode, fallback = "hybrid", f"Reranker unavailable: {exc}"
            warnings.warn(f"RAG reranker fallback: {fallback}", RuntimeWarning, stacklevel=2)
            positions = sorted(fused, key=lambda i: (-fused[i], i))
    result = []
    for i in positions:
        if reranked and reranked[i] < config["reranker_min_score"]:
            continue
        # Threshold uses absolute match strength; RRF alone cannot reject OOD queries.
        lexical_strength = lexical.get(i, 0.0) / (lexical.get(i, 0.0) + 5.0)
        dense_strength = max(0.0, (dense.get(i, 0.0) - config["dense_min_score"]) / (1.0 - config["dense_min_score"]))
        strength = (
            dense_strength
            if active_mode == "dense"
            else lexical_strength
            if active_mode == "bm25"
            else max(lexical_strength, dense_strength)
        )
        rank_score = fused[i] * (config["rrf_k"] + 1) / len(rankings)
        score = 0.55 * strength + 0.25 * rank_score
        if reranked:
            # Cross encoders trained on prose can underrate C++ evidence. Preserve
            # independent lexical/dense support instead of making logits a hard oracle.
            score = (
                0.25 * lexical_strength
                + 0.25 * dense_strength
                + 0.30 / (1 + math.exp(-max(-30, min(30, reranked[i] + 4.0))))
            )
        # Reference quality bonuses may reorder supported evidence, but must not
        # turn weak semantic similarity into a relevant reference by themselves.
        if score < config["minimum_evidence_score"]:
            continue
        result.append(
            (
                i,
                {
                    "mode": active_mode,
                    "requested_mode": mode,
                    "fallback_reason": fallback,
                    "score": round(score, 6),
                    "bm25": round(lexical.get(i, 0.0), 6),
                    "dense_cosine": round(dense.get(i, 0.0), 6),
                    "rrf": fused[i],
                    "reranker_score": reranked.get(i),
                    "matched_terms": sorted(set(query_tokens) & set(tokens[i]))[:20],
                },
            )
        )
    return result
