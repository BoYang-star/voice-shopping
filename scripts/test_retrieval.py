import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.retrieval.vector_search import search
from app.retrieval.reranker import rerank

slots = {"budget": 1000}                       # 先只按预算过滤(和你Java那个smoke test一致)
items = search("缓震好的跑鞋", slots, top_k=10)
ranked = rerank(items, slots)

print(f"召回 {len(items)} 件,重排后 Top3:")
for it in ranked[:3]:
    print(f"  ¥{it['price']:>7}  {it['name']}  (match={it['match_score']})")