"""Reproducible retrieval ablations. Never equates a retrieval hit with a runnable test."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import platform
from pathlib import Path

from LyraTestAgent.tools.hybrid_search import settings, local_path
from LyraTestAgent.tools.symbol_lookup import search_lyra_source
from LyraTestAgent.tools.test_retriever import retrieve_similar_tests, build_test_documents


def metrics(rows: list[dict]) -> dict:
    positive = [r for r in rows if r["relevant_methods"]]
    negative = [r for r in rows if not r["relevant_methods"]]
    times = sorted(r["latency_ms"] for r in rows)
    source_annotated = [r for r in rows if r.get("relevant_symbols")]
    return {
        "queries": len(rows),
        "positive_queries": len(positive),
        "negative_queries": len(negative),
        "hit_at_1": sum(r["rank"] == 1 for r in positive) / max(1, len(positive)),
        "hit_at_5": sum(r["rank"] is not None for r in positive) / max(1, len(positive)),
        "mrr_at_5": sum(1 / r["rank"] for r in positive if r["rank"]) / max(1, len(positive)),
        "source_owner_hit_at_5": sum(bool(set(r["sources"]) & set(r["relevant_symbols"])) for r in source_annotated)
        / max(1, len(source_annotated)),
        "negative_abstention_rate": sum(not r["retrieved"] and not r["sources"] for r in negative) / len(negative)
        if negative
        else None,
        "p50_ms": times[len(times) // 2] if times else 0,
        "p95_ms": times[min(len(times) - 1, int(len(times) * 0.95))] if times else 0,
    }


def render_report(report: dict, grounding: dict | None = None) -> str:
    pct = lambda value: f"{100 * value:.1f}%" if value is not None else "—"
    counts = report.get("corpus_counts", {})
    corpus_description = (
        f"当前语料：{counts.get('platform_test_cases', '未知')} 条平台用例、{counts.get('cqtest_methods', '未知')} 条原始方法记录，"
        f"其中 {counts.get('usable_test_documents', '未知')} 个可用方法文档；{counts.get('lyra_symbols', '未知')} 个源码符号。"
    )
    lines = [
        "# 混合检索 RAG 开发回归结果",
        "",
        "这是手工标注开发集上的首选参考命中评估，所有查询均参与过开发回归。不是盲测、完整有效参考召回率，也不是生成或游戏运行成功率。",
        "",
        corpus_description
        + "历史诊断为 513 个源码符号。历史对比包含入库、文档和排序改进，不能将全部收益归因于向量模型。",
        "",
        "## 相同 20 条历史诊断查询",
        "",
        "| 路径 | Hit@1 | Hit@5 | MRR@5 |",
        "|---|---:|---:|---:|",
        "| 历史实现 | 20.0% | 50.0% | 0.3125 |",
    ]
    for mode, result in report["results"].items():
        summary = result["by_split"].get("diagnostic")
        if summary:
            lines.append(
                f"| {mode} | {pct(summary['hit_at_1'])} | {pct(summary['hit_at_5'])} | {summary['mrr_at_5']:.4f} |"
            )
    lines += [
        "",
        "## 全部 36 条正例与 6 条无关查询",
        "",
        "| 路径 | 方法 Hit@1 | 方法 Hit@5 | MRR@5 | 源码 owner Hit@5 | 无关查询拒绝率 | P50 秒 | P95 秒 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode, result in report["results"].items():
        summary = result["summary"]
        lines.append(
            f"| {mode} | {pct(summary['hit_at_1'])} | {pct(summary['hit_at_5'])} | {summary['mrr_at_5']:.4f} | {pct(summary['source_owner_hit_at_5'])} | {pct(summary['negative_abstention_rate'])} | {summary['p50_ms']/1000:.3f} | {summary['p95_ms']/1000:.3f} |"
        )
    lines += [
        "",
        "BM25 路径包含领域词扩展和共享的参考筛选。auto 是实际默认配置：方法混合召回与 BGE 重排，源码 hybrid。无关查询须同时不返回方法和源码才算拒绝。源码 owner 标注是相关类型集合，未穷举所有有效 API。",
        "",
        f"计时包含测试与源码查询，以及首条模型初始化；不同模式共用进程。运行环境：{report.get('runtime', {}).get('cpu', '未记录')}，ONNX 线程配置 {report['settings']['threads']}。不能把这些数值作为生产并发或大规模 HNSW 性能结论。",
    ]
    default = report["results"].get("auto")
    if default:
        rows = default["queries"]
        lines += ["", "## 默认路径的细项", ""]
        for variant, title, old in [(0, "常见表达", "7/10"), (1, "改写表达", "3/10")]:
            group = [row for row in rows if row.get("variant") == variant]
            lines.append(
                f"- {title} Hit@5：历史 {old}，当前 {sum(row['rank'] is not None for row in group)}/{len(group)}。"
            )
        challenge = [row for row in rows if row["split"] == "challenge"]
        lines.append(f"- 额外正例 Hit@5：{sum(row['rank'] is not None for row in challenge)}/{len(challenge)}。")
        failures = [row for row in rows if row["relevant_methods"] and row["rank"] is None]
        lines += ["", "未命中的指定首选方法：", ""]
        lines += [
            f"- `{row['id']}`：{row['query']}；首选 `{', '.join(row['relevant_methods'])}`。" for row in failures
        ] or ["- 无。"]
        negative_failures = [
            row for row in rows if not row["relevant_methods"] and (row["retrieved"] or row["sources"])
        ]
        if negative_failures:
            lines += ["", "仍有误召回的负例：", ""] + [
                f"- `{row['id']}`：{row['query']}。" for row in negative_failures
            ]
    lines += ["", "## 验证边界", ""]
    if grounding:
        g = grounding["summary"]
        lines.append(
            f"离线规划检查：兼容旧口径通过 {g['passed']}/{g['case_count']}；严格可执行规划 {g['strict_executable_count']}/{g['case_count']}。draft 不计为严格通过。逐需求 Arrange / Act / Assert 绑定和 blocker 见 grounding.json。"
        )
    lines += [
        "",
        "本轮没有调用生成模型完成新测试，也没有执行 Unreal 编译、Automation discovery 或游戏运行。检索命中仍须经过 ImplementationSpec、API/行为校验与独立执行验证。源码 owner 命中和严格绑定仍存在缺口，不能宣称任意自然语言都可稳定生成并运行。",
        "",
        "阈值与特征权重在开发集上调整，尚无独立盲测或统计置信区间。原始逐条得分、语料 SHA-256、配置及模型 snapshot revision 见同目录 evaluation.json。",
        "",
        "## 复现",
        "",
        "```powershell",
        ".\\backend\\.venv\\Scripts\\python.exe -m LyraTestAgent.tools.build_retrieval_index",
        ".\\backend\\.venv\\Scripts\\python.exe -m LyraTestAgent.tools.retrieval_eval",
        ".\\backend\\.venv\\Scripts\\python.exe -m LyraTestAgent.tools.grounding_evaluator --output artifacts/retrieval-upgrade-20261019/grounding.json",
        "```",
        "",
    ]
    return "\n".join(lines)


def evaluate(cases: list[dict], indexes: Path, modes: list[str]) -> dict:
    results = {}
    for mode in modes:
        rows = []
        for case in cases:
            start = time.perf_counter()
            tests = retrieve_similar_tests(
                case["query"],
                indexes / "platform_test_cases.jsonl",
                method_index_path=indexes / "cqtest_methods.jsonl",
                retrieval_mode=mode,
            )
            sources = search_lyra_source(case["query"], indexes / "lyra_symbols.jsonl", limit=5, retrieval_mode=mode)
            retrieved = list(
                dict.fromkeys(
                    str((test.get("implementation") or {}).get("run_filter") or test.get("run_filter") or "")
                    for test in tests
                )
            )
            relevant = case["relevant_methods"]
            rank = next((i for i, method in enumerate(retrieved, 1) if method in relevant), None)
            rows.append(
                {
                    **case,
                    "rank": rank,
                    "retrieved": retrieved,
                    "sources": [s["symbol"] for s in sources],
                    "latency_ms": round(1000 * (time.perf_counter() - start), 2),
                    "test_evidence": [test["retrieval"] for test in tests],
                    "source_evidence": [source["retrieval"] for source in sources],
                }
            )
        results[mode] = {
            "summary": metrics(rows),
            "by_split": {
                split: metrics([r for r in rows if r["split"] == split]) for split in sorted({r["split"] for r in rows})
            },
            "queries": rows,
        }
        print(
            json.dumps(
                {"mode": mode, "summary": results[mode]["summary"], "by_split": results[mode]["by_split"]},
                ensure_ascii=False,
            ),
            flush=True,
        )
    return {
        "scope": "Hand-authored preferred-reference benchmark; diagnostic used during development; challenge authored before new outputs but not independently annotated. Hit is not complete recall or execution success.",
        "settings": settings(),
        "runtime": {"cpu": platform.processor(), "python": platform.python_version()},
        "corpus_counts": {
            **{
                p.stem: len([line for line in p.read_text(encoding="utf-8").splitlines() if line.strip()])
                for p in indexes.glob("*.jsonl")
            },
            "usable_test_documents": len(
                build_test_documents(indexes / "platform_test_cases.jsonl", indexes / "cqtest_methods.jsonl")
            ),
        },
        "model_snapshots": {
            path.parent.parent.name: path.read_text(encoding="utf-8").strip()
            for path in local_path(settings()["model_cache"]).glob("models--*/refs/main")
        },
        "corpus_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in indexes.glob("*.jsonl")},
        "downstream_build": "not_run",
        "downstream_runtime": "not_run",
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--indexes", type=Path, default=Path("LyraTestAgent/indexes"))
    parser.add_argument(
        "--cases",
        nargs="+",
        type=Path,
        default=[
            Path("LyraTestAgent/evals/retrieval_cases.json"),
            Path("LyraTestAgent/evals/retrieval_challenge.json"),
        ],
    )
    parser.add_argument("--modes", nargs="+", default=["bm25", "dense", "hybrid", "auto"])
    parser.add_argument("--output", type=Path, default=Path("artifacts/retrieval-upgrade-20261019/evaluation.json"))
    args = parser.parse_args()
    for name in ("platform_test_cases.jsonl", "cqtest_methods.jsonl", "lyra_symbols.jsonl"):
        path = args.indexes / name
        if not path.exists() or path.stat().st_size == 0:
            parser.error(f"Missing or empty corpus index: {path}; build the JSONL indexes first")
    cases = [case for path in args.cases for case in json.loads(path.read_text(encoding="utf-8"))["cases"]]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = None
    for mode in args.modes:
        current = evaluate(cases, args.indexes, [mode])
        if report is None:
            report = current
        else:
            report["results"].update(current["results"])
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    args.output.with_suffix(".md").write_text(render_report(report), encoding="utf-8")


if __name__ == "__main__":
    main()
