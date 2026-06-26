from app.nodes.clarify import missing_slots


def route_entry(state) -> str:
    """入口短路（对标 Java 的 phase 短路）：有待确认订单时，下一句直达订单节点
    解读"确认/取消"，跳过意图分类。"""
    return "order" if state.get("pending_order") else "intent"


def route_by_intent(state) -> str:
    intent = state.get("intent")
    if intent in ("PRODUCT_RECOMMENDATION", "PRODUCT_COMPARE"):
        return "recommend"
    if intent == "CLARIFY_NEEDED":
        return "clarify"
    if intent == "ORDER_CONFIRM":
        return "order"
    if intent == "CHITCHAT":
        return "chitchat"
    return "reject"
