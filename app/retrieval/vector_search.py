"""商品检索（Phase C / C2 降级链 + 检索质量优化 ①②）。

正常走 pgvector 向量召回；向量路径出问题时降级 pg_trgm 关键词检索。

检索质量优化：
  ① 类目归一化：`category_l2` 不再精确等值（"运动手表" 在库里是 "手表"，精确过滤会零结果）。
     先归一化——已知类目直接用；变体含已知类目子串则映射；未知类目则**不硬过滤**、交给向量语义。
  ② 真实余弦分：把 `embedding <=> qvec AS dist` 选出来，`match_score = 1 - dist`（真相似度），
     替掉原来"按排名算的假分"——让 reranker 的 budget/画像加权是叠在真实相似度上。
"""
import logging

log = logging.getLogger(__name__)
# 重依赖（numpy/pgvector/psycopg/embed）在函数内懒加载：纯逻辑（如 _rrf_fuse）无需连库即可导入

_KNOWN_CATS: dict = {}   # 按租户作用域分桶的 category_l2 集合（懒加载缓存）：{scope_key: set}


def _known_cats(conn, scope=None) -> set:
    """库里真实存在的 category_l2。**按作用域分桶**：商家 A 的归一化不该看到商家 B 的类目，
    否则既泄漏类目信息，又可能把 category 归一化成本商家根本没有的类目。"""
    from app.auth.scope import SessionScope
    scope = scope or SessionScope()
    key = scope.cache_key()
    if key not in _KNOWN_CATS:
        sclause, sparams = scope.sql_filter()
        where = "category_l2 IS NOT NULL"
        if sclause:
            where += f" AND {sclause}"
        rows = conn.execute(
            f"SELECT DISTINCT category_l2 FROM product WHERE {where}", sparams
        ).fetchall()
        _KNOWN_CATS[key] = {r[0] for r in rows}
    return _KNOWN_CATS[key]


def _normalize_slots(slots, conn, scope=None):
    """① 类目归一化：把抽到的 category 对齐到库里真实类目；对不齐就去掉硬过滤（交给向量）。"""
    if not slots or not slots.get("category"):
        return slots
    cat = slots["category"]
    known = _known_cats(conn, scope)
    if cat in known:
        return slots
    for k in known:                      # "运动手表" 含 "手表" → 手表；"通勤跑鞋" 含 "跑鞋" → 跑鞋
        if k in cat:
            return {**slots, "category": k}
    # 未知类目（如 "运动鞋"）→ 去掉 category 硬过滤，靠向量语义召回同类
    log.info("[retrieval] 类目 %r 不在库内，改软召回（去 category 硬过滤）", cat)
    return {k: v for k, v in slots.items() if k != "category"}


def _build_filter(slots, exclude_ids=None, scope=None, require_embedding=True):
    where = ["status = 'ON_SALE'"]
    if require_embedding:
        where.append("embedding IS NOT NULL")
    params = []
    # ★ 租户隔离：每条检索 SQL 出口都拼上 merchant_id IN (...)（平台级则为空，等于不限）
    if scope is not None:
        sclause, sparams = scope.sql_filter()
        if sclause:
            where.append(sclause)
            params.extend(sparams)
    if slots:
        if slots.get("category"):
            where.append("category_l2 = %s"); params.append(slots["category"])
        if slots.get("budget") is not None:
            where.append("price <= %s"); params.append(slots["budget"])
        if slots.get("price_min") is not None:
            where.append("price >= %s"); params.append(slots["price_min"])
        if slots.get("brand"):
            where.append("brand = %s"); params.append(slots["brand"])
        if slots.get("gender"):
            where.append("attributes->>'gender' IN (%s, 'unisex')"); params.append(slots["gender"])
    if exclude_ids:
        placeholders = ",".join(["%s"] * len(exclude_ids))
        where.append(f"id NOT IN ({placeholders})")
        params.extend(exclude_ids)
    return " AND ".join(where), params


def _rows_to_items(rows, degraded=False, has_dist=False):
    items = []
    for i, r in enumerate(rows):
        # ② 有 dist（向量路径）→ 真余弦相似度；否则（trgm 降级路径）→ 排名分兜底
        score = round(1.0 - float(r[6]), 4) if has_dist else round(1.0 - i * 0.03, 4)
        items.append({
            "id": r[0], "name": r[1],
            "price": float(r[2]) if r[2] is not None else None,
            "brand": r[3], "category": r[4], "attributes": r[5] or {},
            "match_score": score,
            "degraded": degraded,
        })
    return items


def _search_vector(query, slots=None, top_k=20, exclude_ids=None, scope=None):
    """主路径：embedding → pgvector 余弦近邻（返回真实 dist）。"""
    import numpy as np
    from pgvector.psycopg import register_vector
    from app.db.pool import get_conn
    from app.retrieval.embedding import embed

    qvec = np.array(embed(query))
    with get_conn(scope) as conn:                            # scope → SET LOCAL app.merchant_id（RLS 兜底）
        register_vector(conn)
        slots = _normalize_slots(slots, conn, scope)        # ① 类目归一化（按作用域）
        clause, params = _build_filter(slots, exclude_ids, scope)
        sql = f"""
            SELECT id, name, price, brand, category_l2, attributes,
                   embedding <=> %s AS dist
            FROM product WHERE {clause}
            ORDER BY dist LIMIT %s
        """
        rows = conn.execute(sql, [qvec, *params, top_k]).fetchall()
    return _rows_to_items(rows, degraded=False, has_dist=True)


def _search_trgm(query, slots=None, top_k=20, exclude_ids=None, scope=None):
    """lexical 路径：不依赖 embedding，用 pg_trgm 按商品名相似度检索（关键词/型号级）。"""
    from app.db.pool import get_conn
    with get_conn(scope) as conn:                            # scope → RLS 兜底（降级路也不放过隔离）
        slots = _normalize_slots(slots, conn, scope)        # 降级路径也做类目归一化
        clause, params = _build_filter(slots, exclude_ids, scope)
        sql = f"""
            SELECT id, name, price, brand, category_l2, attributes
            FROM product WHERE {clause}
            ORDER BY similarity(name, %s) DESC LIMIT %s
        """
        rows = conn.execute(sql, [*params, query, top_k]).fetchall()
    return _rows_to_items(rows, degraded=True, has_dist=False)


def _rrf_fuse(channels, top_k, k=60):
    """RRF 融合（Reciprocal Rank Fusion）：score(d) = Σ_路 1/(k + rank)。
    rank 用各路返回列表里的位置（0 起），与各路打分的量纲无关——这正是 RRF 的好处。
    两路都靠前的商品得分最高。融合分归一化到 [0,1] 作 match_score，喂给后续画像重排。
    """
    scores, items = {}, {}
    for ch in channels:
        for rank, it in enumerate(ch):
            cid = it["id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank + 1)
            items.setdefault(cid, it)          # 同 id 保留先出现的（dense 优先）
    if not scores:
        return []
    ranked = sorted(scores, key=lambda c: scores[c], reverse=True)
    top = scores[ranked[0]]
    out = []
    for cid in ranked[:top_k]:
        it = dict(items[cid])
        it["match_score"] = round(scores[cid] / top, 4)   # 归一化到 [0,1]
        it["retrieval"] = "hybrid"
        out.append(it)
    return out


def search(query, slots=None, top_k=20, exclude_ids=None, scope=None):
    """对外检索入口：**dense(向量) + lexical(BM25) 双路 RRF 融合**。
    降级链：dense 挂 → BM25 单路 → trgm 单路 → 空；BM25 挂 → 纯 dense（绝不抛给上层）。
    ``scope``：会话级租户作用域，每条路都据此过滤 merchant_id（None=平台级，向后兼容）。"""
    from app.retrieval.bm25 import search_bm25

    try:
        dense = _search_vector(query, slots, top_k, exclude_ids, scope)
    except Exception as e:
        log.warning("[retrieval] dense 路失败，降级 BM25 / trgm：%s", e)
        try:
            return search_bm25(query, slots, top_k, exclude_ids, scope)
        except Exception:
            try:
                return _search_trgm(query, slots, top_k, exclude_ids, scope)
            except Exception as e2:
                log.error("[retrieval] 所有路都失败，返回空结果：%s", e2)
                return []

    try:
        lexical = search_bm25(query, slots, top_k, exclude_ids, scope)   # lexical 路 = 真 BM25
    except Exception as e:
        log.warning("[retrieval] BM25 路失败，用纯 dense：%s", e)
        return dense

    return _rrf_fuse([dense, lexical], top_k)
