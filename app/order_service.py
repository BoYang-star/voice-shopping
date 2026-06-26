"""订单服务（成交闭环）。对标 Java `OrderReferenceResolver` + `OrderService` + `PendingOrderStore`。

  - 指代消解：从"第二款 / 最后一款 / Nike 那双"抽出想下单的商品。
  - 预览：查商品 merchant_id/sku_code/库存，组 pending（**放 LangGraph state**，替代 Java 的 Redis）。
  - 确认：真写 `order_record` + 扣库存（一个事务），返回订单号。
"""
import logging
import re
import uuid

log = logging.getLogger(__name__)

_ORDINAL = re.compile(r"第?([一二三四五1-5])款?")
_ORD_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4,
            "1": 0, "2": 1, "3": 2, "4": 3, "5": 4}

# 注意：先判 NO 再判 YES（"不要"含"要"，避免误判）；YES 不放裸"要/买"
_YES = ("确认", "可以", "就这", "就它", "就要", "对", "好", "嗯", "行", "没问题", "下单", "要的")
_NO = ("不要", "不用", "不下", "算了", "取消", "再想想", "等下", "先不")


def is_no(s: str) -> bool:
    return bool(s) and any(w in s for w in _NO)


def is_yes(s: str) -> bool:
    return bool(s) and any(w in s for w in _YES)


def resolve_reference(utterance: str, products: list) -> dict | None:
    """从用户话里定位想下单的商品（对标 OrderReferenceResolver.resolve）。解析不出返回 None。"""
    if not products:
        return None
    m = _ORDINAL.search(utterance or "")
    if m:
        idx = _ORD_MAP.get(m.group(1), -1)
        if 0 <= idx < len(products):
            return products[idx]
    if "第一" in utterance or "开头" in utterance:
        return products[0]
    if "最后" in utterance:
        return products[-1]
    if "中间" in utterance:
        return products[len(products) // 2]
    # 品牌/商品名模糊匹配
    for p in products:
        if p.get("brand") and p["brand"] in utterance:
            return p
        for tok in (p.get("name") or "").split():
            if len(tok) >= 2 and tok in utterance:
                return p
    return None


def preview(product: dict, user_id, session_id: str, qty: int = 1, scope=None) -> dict | None:
    """查库存信息组 pending 预览单（需 PG）。库存不足返回带 out_of_stock 标记。

    **纵深防御**：即便指代消解阶段已用本商家商品列表，这里再用 ``scope`` 在 SQL 出口
    校验一次 ``merchant_id IN (...)``——跨租户商品直接查不到 → 返回 None → 自然拒绝下单。
    """
    from app.db.pool import get_conn
    from app.auth.scope import SessionScope
    from app.config import settings

    # fail-closed：缺作用域就拒绝下单预览（防作用域丢失时跨租户下单）。
    if settings.scope_strict and scope is None:
        raise PermissionError("scope_strict: 下单预览必须携带作用域（scope 丢失，拒绝）")
    scope = scope if isinstance(scope, SessionScope) else SessionScope.from_dict(scope)

    sql = "SELECT merchant_id, sku_code, name, price, stock FROM product WHERE id = %s"
    params = [product["id"]]
    sclause, sparams = scope.sql_filter()
    if sclause:
        sql += f" AND {sclause}"
        params.extend(sparams)
    with get_conn(scope) as conn:                            # scope → RLS 兜底
        row = conn.execute(sql, params).fetchone()
    if not row:
        return None
    merchant_id, sku_code, name, price, stock = row
    if stock is not None and stock < qty:
        return {"out_of_stock": True, "name": name}
    price = float(price)
    return {
        "product_id": product["id"], "name": name, "sku_code": sku_code,
        "merchant_id": merchant_id, "user_id": user_id, "session_id": session_id,
        "quantity": qty, "unit_price": price, "total_amount": round(price * qty, 2),
    }


def create_order(pending: dict) -> str:
    """真写单 + 扣库存（一个事务）。返回订单号。对标 OrderService.confirm。

    **纵深防御**：pending 的 merchant_id 来自 scope 校验过的 preview；这里再用它重建单商家 scope，
    既让扣库存 UPDATE 带上 ``merchant_id`` 谓词（应用层），又触发 RLS（数据库层）——双保险。
    """
    from app.db.pool import get_conn
    from app.auth.scope import SessionScope
    scope = SessionScope.for_merchant(pending["merchant_id"])
    order_no = uuid.uuid4().hex
    with get_conn(scope) as conn:
        # 带库存保护的扣减：库存不够则 rowcount=0；并钉死 merchant_id 防跨商家扣别家库存
        cur = conn.execute(
            "UPDATE product SET stock = stock - %s "
            "WHERE id = %s AND merchant_id = %s AND stock >= %s",
            [pending["quantity"], pending["product_id"], pending["merchant_id"],
             pending["quantity"]],
        )
        if cur.rowcount == 0:
            conn.rollback()
            raise RuntimeError("库存不足")
        conn.execute(
            """INSERT INTO order_record
               (order_no, user_id, merchant_id, session_id, product_id, sku_code,
                quantity, unit_price, total_amount, status, agent_attribution)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'PAID',true)""",
            [order_no, pending["user_id"], pending["merchant_id"], pending["session_id"],
             pending["product_id"], pending["sku_code"], pending["quantity"],
             pending["unit_price"], pending["total_amount"]],
        )
        conn.commit()
    log.info("[order] 下单成功 order_no=%s product=%s", order_no, pending["product_id"])
    return order_no
