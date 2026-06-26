# [已弃用 / DEPRECATED] A1-3 起，图里的 recommend 节点改用 app/agents/recommend_agent.py
# 的有界工具调用版本。本文件保留作"workflow→agent"前后对照，不再被 builder 引用。
from app.retrieval.vector_search import search
from app.retrieval.reranker import rerank


def recommend_node(state):
    utterance = state["utterance"]
    slots = dict(state.get("slots", {}))          # 复制一份,不改state里的原值
    prev_products = state.get("products") or []   # 上轮推荐(checkpointer持久化,自动带过来)

    # ★对比模式:有priceDirection + 有上轮推荐 → 以"上轮实际价格"为锚(对应 handleCompare)
    pd = slots.get("priceDirection")
    exclude_ids = []
    if pd and prev_products:
        prices = [p["price"] for p in prev_products if p.get("price") is not None]
        if prices:
            if pd == "cheaper":
                slots["budget"] = int(max(prices) * 0.8)      # 新上限=上轮最高价×0.8
            elif pd == "expensive":
                slots["price_min"] = int(min(prices) * 1.2)   # 新下限=上轮最低价×1.2
        exclude_ids = [p["id"] for p in prev_products]        # 排除上轮已推过的

    query = utterance + ("" if not slots.get("scenario") else " " + slots["scenario"])
    items = search(query, slots, top_k=20, exclude_ids=exclude_ids)
    if not items:
        return {"products": [], "reply": "这个条件下合适的不多，要不要放宽点条件再看看？"}

    top3 = rerank(items, slots)[:3]
    return {"products": top3}