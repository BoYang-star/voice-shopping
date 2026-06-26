"""检索降级链 + 混合融合 单测（③ 后更新为三级降级）。

Part 1（逻辑，mock 各路，不需 DB）：
  - dense + BM25 都在 → RRF 融合（retrieval=hybrid）；
  - dense 挂 → BM25 接管；
  - dense + BM25 挂 → trgm 兜底；
  - 三路全挂 → 空，不抛异常。
Part 2（真实 trgm，需 PG）。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_degrade.py
"""
import app.retrieval.vector_search as vs
import app.retrieval.bm25 as bm


def _boom(*a, **k):
    raise RuntimeError("dependency down")


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    results = []
    ov, obm, otr = vs._search_vector, bm.search_bm25, vs._search_trgm

    # 0) dense + BM25 都在 → RRF 融合
    vs._search_vector = lambda *a, **k: [{"id": "A"}, {"id": "B"}]
    bm.search_bm25 = lambda *a, **k: [{"id": "B"}, {"id": "C"}]
    out = vs.search("跑鞋", {"category": "跑鞋"})
    results.append(case("dense+BM25 都在 → RRF 融合(hybrid)",
                        out and out[0].get("retrieval") == "hybrid"
                        and {it["id"] for it in out} == {"A", "B", "C"}))

    # 1) dense 挂 → BM25 接管
    vs._search_vector = _boom
    bm.search_bm25 = lambda *a, **k: [{"id": 1, "retrieval": "bm25"}]
    out = vs.search("跑鞋", {"category": "跑鞋"})
    results.append(case("dense 挂 → BM25 接管", out and out[0].get("retrieval") == "bm25"))

    # 2) dense + BM25 挂 → trgm 兜底
    bm.search_bm25 = _boom
    vs._search_trgm = lambda *a, **k: [{"id": 2, "degraded": True}]
    out = vs.search("跑鞋", {"category": "跑鞋"})
    results.append(case("dense+BM25 挂 → trgm 兜底", out and out[0].get("degraded") is True))

    # 3) 三路全挂 → 空、不抛
    vs._search_trgm = _boom
    out = vs.search("跑鞋", {"category": "跑鞋"})
    results.append(case("三路全挂 → 返回空、不抛异常", out == []))

    vs._search_vector, bm.search_bm25, vs._search_trgm = ov, obm, otr   # 还原

    # Part 2：真实 trgm（需 PG）
    try:
        items = vs._search_trgm("跑鞋", {"category": "跑鞋"}, top_k=3)
        print("\n真实 trgm 兜底检索（category=跑鞋）Top3：")
        for p in items:
            print(f"  ¥{p['price']}  {p['name']}  degraded={p['degraded']}")
        results.append(case("trgm 真库能出商品", len(items) > 0))
    except Exception as e:
        print(f"\n[SKIP] Part 2 需要 PG：{type(e).__name__}: {e}")

    print(f"\n=== 汇总：{sum(results)}/{len(results)} 通过 ===")


if __name__ == "__main__":
    main()
