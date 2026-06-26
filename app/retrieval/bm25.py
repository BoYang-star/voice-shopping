"""BM25 内存检索（③ 混合检索的 lexical 路）。真 BM25（词频×逆文档频率+长度归一化），
不依赖 PG 扩展，中文用 jieba 分词。

  - 启动后**首次检索时**从 PG 拉 ON_SALE 商品语料（name+brand+品类+卖点+描述）→ jieba 切词
    → 建 `BM25Okapi` 索引**缓存在进程内**（每个作用域只建一次；之后纯内存、不连库）。
  - **租户隔离**：内存索引**按 scope 分桶**（``_INDEX_CACHE[scope_key]``）。绝不能用一个全局
    索引混装所有商家——那样 BM25 会拿商家 B 的文档给商家 A 的查询打分，是跨租户泄漏。
    建索引时就 ``WHERE merchant_id IN (...)``，从语料层面把别家商品挡在外面。
  - 适用中小库（几万~十万文档）；再大该上 ES/OpenSearch 或 PG BM25 扩展（面试可讲的规模边界）。
  - 重依赖（rank_bm25/jieba/psycopg）在函数内懒加载，无这些包也能导入本模块。
"""
import logging

log = logging.getLogger(__name__)

# 按租户作用域分桶的索引缓存：{scope_key: (BM25Okapi, docs)}。堵跨租户泄漏。
_INDEX_CACHE: dict = {}


def _ensure_index(scope=None):
    """懒加载：首次调用时从 PG 建**该作用域**的 BM25 索引并缓存。"""
    from app.auth.scope import SessionScope
    scope = scope or SessionScope()
    key = scope.cache_key()
    if key in _INDEX_CACHE:
        return _INDEX_CACHE[key]

    import jieba
    from rank_bm25 import BM25Okapi
    from app.db.pool import get_conn

    # ★ 语料层就按商家过滤：别家商品根本不进索引（平台级则不过滤）
    sclause, sparams = scope.sql_filter()
    where = "status = 'ON_SALE'"
    if sclause:
        where += f" AND {sclause}"

    with get_conn(scope) as conn:                            # scope → RLS 兜底（语料层就只拉本商家）
        rows = conn.execute(
            "SELECT id, name, brand, category_l2, selling_points, description, price, attributes "
            f"FROM product WHERE {where}", sparams
        ).fetchall()

    docs, corpus = [], []
    for r in rows:
        docs.append({
            "id": r[0], "name": r[1], "brand": r[2], "category": r[3],
            "price": float(r[6]) if r[6] is not None else None,
            "attributes": r[7] or {},
        })
        text = " ".join(str(x) for x in (r[1], r[2], r[3], r[4], r[5]) if x)
        corpus.append([t for t in jieba.lcut(text) if t.strip()])

    bm25 = BM25Okapi(corpus) if corpus else None
    _INDEX_CACHE[key] = (bm25, docs)
    log.info("[bm25] 索引构建完成 scope=%s，%d 篇文档", key, len(docs))
    return _INDEX_CACHE[key]


def _match_slots(doc, slots, exclude_ids) -> bool:
    """元数据过滤（与向量路一致）。category 用软匹配（运动手表↔手表、通勤跑鞋↔跑鞋）。"""
    if exclude_ids and doc["id"] in exclude_ids:
        return False
    if not slots:
        return True
    cat = slots.get("category")
    if cat:
        dc = doc["category"] or ""
        if not (dc == cat or dc in cat or cat in dc):   # 软匹配，子串双向
            return False
    price = doc["price"]
    if slots.get("budget") is not None and price is not None and price > slots["budget"]:
        return False
    if slots.get("price_min") is not None and price is not None and price < slots["price_min"]:
        return False
    if slots.get("brand") and doc["brand"] != slots["brand"]:
        return False
    if slots.get("gender"):
        g = (doc["attributes"] or {}).get("gender")
        if g not in (slots["gender"], "unisex"):
            return False
    return True


def search_bm25(query, slots=None, top_k=20, exclude_ids=None, scope=None) -> list:
    """BM25 检索：jieba 切 query → 本作用域语料打分 → 元数据过滤 → top_k。"""
    import jieba
    bm25, docs = _ensure_index(scope)
    if bm25 is None:                       # 该作用域下无在售商品
        return []

    q_tokens = [t for t in jieba.lcut(query or "") if t.strip()]
    if not q_tokens:
        return []

    scores = bm25.get_scores(q_tokens)
    cand = [(s, d) for s, d in zip(scores, docs)
            if s > 0 and _match_slots(d, slots, exclude_ids)]
    cand.sort(key=lambda x: x[0], reverse=True)

    items = []
    for s, d in cand[:top_k]:
        items.append({
            "id": d["id"], "name": d["name"], "price": d["price"],
            "brand": d["brand"], "category": d["category"], "attributes": d["attributes"],
            "match_score": round(float(s), 4),   # RRF 只用排名，分值仅供观察
            "degraded": False, "retrieval": "bm25",
        })
    return items
