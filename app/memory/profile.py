"""用户长期画像（B1）。对标 Java `UserProfileService`（读）+ `LongTermMemoryWriter`（回流，B1-4 补）。

两级记忆：
  - 短期：``checkpoint.py`` 的 checkpointer，按 ``thread_id``（会话内多轮上下文）。
  - 长期：本模块的用户画像，按 ``user_id``，跨会话，存 PG ``user_profile_dynamic``。

读画像带**进程内缓存**（对齐 Java ``@Cacheable``）；任何读失败都**降级为空画像**，
绝不阻断推荐主流程。``get_conn`` 懒加载，未装 psycopg 时也能导入本模块。
"""
import logging

log = logging.getLogger(__name__)

# 进程内缓存：user_id -> profile dict（对齐 Java @Cacheable("userProfileSnapshot")）
_cache: dict = {}

_EMPTY_PROFILE = {
    "category_affinity": {},     # {"跑鞋":0.82,...}
    "brand_affinity": {},        # {"Nike":0.75,...}
    "recent_purchased": [],      # [productId,...]
    "price_sensitivity": None,   # 0~1
    "avg_order_amount": None,    # 平均客单价
}


def _ensure_schema(conn) -> None:
    """兜底建表（共享 PG 里通常已有；本地新库时自建）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_profile_dynamic (
            user_id           BIGINT       PRIMARY KEY,
            category_affinity JSONB        NOT NULL DEFAULT '{}',
            brand_affinity    JSONB        NOT NULL DEFAULT '{}',
            recent_purchased  BIGINT[]     NOT NULL DEFAULT '{}',
            price_sensitivity NUMERIC(3,2),
            avg_order_amount  NUMERIC(10,2),
            updated_at        TIMESTAMP    NOT NULL DEFAULT NOW()
        )
    """)


def load_profile(user_id) -> dict:
    """读用户动态画像；命中缓存直接返回；读不到/出错都返回空画像（不报错）。"""
    if user_id is None:
        return dict(_EMPTY_PROFILE)
    if user_id in _cache:
        return _cache[user_id]

    try:
        from app.db.pool import get_conn          # 懒加载，避免无 psycopg 时导入失败
        with get_conn() as conn:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT category_affinity, brand_affinity, recent_purchased, "
                "price_sensitivity, avg_order_amount "
                "FROM user_profile_dynamic WHERE user_id = %s",
                [user_id],
            ).fetchone()

        if row:
            profile = {
                "category_affinity": row[0] or {},
                "brand_affinity": row[1] or {},
                "recent_purchased": list(row[2] or []),
                "price_sensitivity": float(row[3]) if row[3] is not None else None,
                "avg_order_amount": float(row[4]) if row[4] is not None else None,
            }
        else:
            profile = dict(_EMPTY_PROFILE)

        _cache[user_id] = profile
        log.info("[profile] 读画像 user_id=%s affinity=%s", user_id, profile["category_affinity"])
        return profile
    except Exception as e:
        log.warning("[profile] 读画像失败，用空画像兜底 user_id=%s: %s", user_id, e)
        return dict(_EMPTY_PROFILE)


def invalidate(user_id) -> None:
    """画像被回流更新后，清缓存让下次重读。"""
    _cache.pop(user_id, None)


def flush_profile(user_id, state: dict) -> None:
    """会话结束回流（对标 Java LongTermMemoryWriter.flushOnSessionEnd）。
    本会话的品类累加亲和；若用户多次说"便宜/贵"则上调价格敏感。UPSERT 回 PG。
    独立于图执行，失败只打日志、绝不影响主流程。``state`` 由调用方（WS 断开时）
    用 ``graph.get_state(...).values`` 取得。
    """
    if user_id is None:
        return
    try:
        from app.db.pool import get_conn
        from psycopg.types.json import Json

        category = (state.get("slots") or {}).get("category")
        history = state.get("history") or []
        price_hits = sum(1 for h in history
                         if isinstance(h, str) and ("便宜" in h or "贵" in h))

        with get_conn() as conn:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT category_affinity, price_sensitivity "
                "FROM user_profile_dynamic WHERE user_id = %s", [user_id],
            ).fetchone()
            cat_aff = (row[0] if row else None) or {}
            price_sens = float(row[1]) if row and row[1] is not None else None

            if category:                                    # 品类亲和累加 +0.05（上限1）
                cat_aff[category] = round(min(1.0, cat_aff.get(category, 0.0) + 0.05), 2)
            if price_hits >= 2:                             # 多次提价 → 价格敏感 +0.1（上限1）
                base = 0.5 if price_sens is None else price_sens
                price_sens = round(min(1.0, base + 0.1), 2)

            conn.execute("""
                INSERT INTO user_profile_dynamic (user_id, category_affinity, price_sensitivity, updated_at)
                VALUES (%s, %s, %s, NOW())
                ON CONFLICT (user_id) DO UPDATE
                SET category_affinity = EXCLUDED.category_affinity,
                    price_sensitivity = EXCLUDED.price_sensitivity,
                    updated_at = NOW()
            """, [user_id, Json(cat_aff), price_sens])
            conn.commit()

        invalidate(user_id)
        log.info("[profile] 回流 user_id=%s category=%s price_hits=%d", user_id, category, price_hits)
    except Exception as e:
        log.warning("[profile] 回流失败 user_id=%s: %s", user_id, e)


def load_profile_node(state: dict) -> dict:
    """图入口节点（B1）：按 user_id 把长期画像读进 state，供后续重排用。
    user_id 缺省 → 空画像；读库失败 → 空画像。绝不阻断主流程。"""
    return {"profile": load_profile(state.get("user_id"))}
