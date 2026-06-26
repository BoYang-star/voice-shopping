RULES = {
    "跑鞋": ["category", "scenario", "budget"],
    "T恤": ["category", "gender", "budget"],
    "手表": ["category", "budget"],
    "口红": ["category", "budget"],
    "default": ["category", "budget"],
}
_ASK = {"category": "你想买什么品类", "scenario": "平时在什么场景用", "budget": "预算大概多少",
        "gender": "是男款还是女款", "brand": "有偏好的品牌吗"}


def missing_slots(category, slots):
    """这个品类的必填项里,哪些还没填(对应 ClarifyRuleService.missingSlots)"""
    required = RULES.get(category, RULES["default"])
    return [r for r in required if not (slots or {}).get(r)]


def clarify_node(state):
    slots = state.get("slots", {})
    missing = missing_slots(slots.get("category"), slots)
    if not missing:
        return {"reply": "好，我这就帮你挑。"}
    questions = "，".join(_ASK.get(m, m) for m in missing[:2])
    return {"reply": f"想帮你挑得更准，{questions}？"}