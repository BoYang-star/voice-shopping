"""订单节点：成交闭环的状态机（对标 Java OrchestratorService.handleOrderConfirm）。

  - 无 pending：解析"想买哪一款" → 预览 → 问"确认下单吗"，把 pending 写进 state。
  - 有 pending：解读 确认/取消 → 真下单(写库) / 取消 / 追问。
  - 下单成功 = 会话有效结束 → 触发画像回流（接 B1，对齐 Java）。

pending 单存在 state.pending_order（checkpointer 按 thread 持久化）。session_id 取自 config 的 thread_id。
"""
import logging

from app.order_service import resolve_reference, preview, create_order, is_yes, is_no
from app.memory.profile import flush_profile

log = logging.getLogger(__name__)


def order_node(state: dict, config=None) -> dict:
    utterance = state.get("utterance", "")
    pending = state.get("pending_order")
    user_id = state.get("user_id")
    session_id = (config or {}).get("configurable", {}).get("thread_id", "unknown")

    # ===== 已有待确认单：解读 确认 / 取消 =====
    if pending:
        if is_no(utterance):
            return {"reply": "好的，没给你下单。想再聊点别的，还是换款看看？", "pending_order": None}
        if is_yes(utterance):
            try:
                order_no = create_order(pending)
            except Exception as e:
                log.warning("[order] 下单失败：%s", e)
                return {"reply": "抱歉，这单没下成（可能库存刚没了），要不换一款？", "pending_order": None}
            flush_profile(user_id, state)   # 成交 = 会话有效结束 → 画像回流（接 B1）
            return {"reply": f"下单成功，订单尾号 {order_no[:6]}，1-2 天送达。还想看点别的吗？",
                    "pending_order": None}
        # 既不像确认也不像取消
        return {"reply": f"那你是确认要「{pending['name']}」，还是先不下了？", "pending_order": pending}

    # ===== 新建：解析想买哪一款 → 预览 =====
    products = state.get("products") or []
    product = resolve_reference(utterance, products)
    if not product:
        return {"reply": "你想要刚才推荐的哪一款呀？可以说第一款、第二款，或者商品名。"}

    po = preview(product, user_id, session_id, scope=state.get("scope"))
    if po is None:
        return {"reply": "这款好像查不到了，要不换一款看看？"}
    if po.get("out_of_stock"):
        return {"reply": f"不巧，{po['name']} 暂时没库存了，换一款？"}

    return {"reply": f"好，帮你准备下单：{po['name']}，单价 ¥{po['unit_price']}，"
                     f"共 {po['total_amount']} 元。确认下单吗？",
            "pending_order": po}
