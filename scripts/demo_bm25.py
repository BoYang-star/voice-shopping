"""③ BM25 内存检索 demo：看 BM25 对【精确词/型号/品牌】的召回（dense 最弱的地方）。
需要 key 不必，需 PG（首次建索引拉语料）。先 pip install rank_bm25 jieba。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/demo_bm25.py
"""
from app.retrieval.bm25 import search_bm25

CASES = [
    ("Vaporfly", {"category": "跑鞋"}),       # 精确型号 → 应直接命中超轻竞速 Vaporfly 3
    ("Gel Kayano", {"category": "跑鞋"}),      # 型号 → Asics Gel-Kayano 30
    ("缓震 跑鞋", {"category": "跑鞋"}),       # 卖点词
    ("越野", {"category": "跑鞋"}),            # 场景词 → 越野 Speedgoat 5
]


def main():
    for query, slots in CASES:
        print(f"\nBM25 query={query!r} slots={slots}")
        items = search_bm25(query, slots, top_k=3)
        if not items:
            print("   （无命中）")
        for it in items:
            print(f"   bm25={it['match_score']:<7} {it['name']}")
    print("\nBM25 对型号/品牌/卖点这类精确词的召回，正是 dense 向量最弱、最需要补的地方。")


if __name__ == "__main__":
    main()
