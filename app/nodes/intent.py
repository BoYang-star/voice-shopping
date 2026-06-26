import json
import pathlib
from collections import OrderedDict

from langchain_core.messages import SystemMessage, HumanMessage
from app.llm.clients import light_llm
from app.graph.state import GraphState
from app.nodes.clarify import missing_slots   # ← 新增

_PROMPT = (pathlib.Path(__file__).parents[1] / "prompts" / "intent.txt").read_text(encoding="utf-8")
_llm = light_llm()
_VALID = {"PRODUCT_RECOMMENDATION", "CLARIFY_NEEDED", "PRODUCT_COMPARE",
          "CHITCHAT", "ORDER_CONFIRM", "OUT_OF_SCOPE"}

# C3b 意图缓存（对齐 Java IntentCache）：(utterance, 近3轮) → LLM 解析结果（intent/new_slots/conf）。
# 只缓存「LLM 分类」这步（最贵）；槽位合并 + 矫正每次都重算（依赖 prev_slots，便宜）。
_CACHE_MAX = 256
_cache: "OrderedDict[tuple, tuple]" = OrderedDict()


def _extract_json(text: str) -> str:
    s, e = text.find("{"), text.rfind("}")
    return text[s:e + 1] if s >= 0 and e > s else text


def _classify(utterance: str, history_text: str) -> tuple:
    """LLM 意图分类（可缓存）。返回 (intent, new_slots, confidence)。命中缓存则 0 token。"""
    key = (utterance, history_text)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]

    user_input = f"最近3轮对话摘要:\n{history_text}\n\n当前这一句:\n{utterance}"
    resp = _llm.invoke([SystemMessage(content=_PROMPT), HumanMessage(content=user_input)])
    data = json.loads(_extract_json(resp.content))
    intent = data.get("intent")
    if intent not in _VALID:
        raise ValueError(f"未知意图 {intent}（原文：{resp.content[:120]}）")
    new_slots = {k: v for k, v in (data.get("slots") or {}).items() if v is not None}
    result = (intent, new_slots, float(data.get("confidence", 0.5)))

    _cache[key] = result
    _cache.move_to_end(key)
    if len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return result


def intent_node(state: GraphState) -> dict:
    utterance = state["utterance"]
    prev_slots = state.get("slots", {})

    history = state.get("history", [])
    history_text = "\n".join(history[-3:]) if history else "（无历史）"

    try:
        intent, new_slots, confidence = _classify(utterance, history_text)
        merged = {**prev_slots, **new_slots}

        # 矫正1:信息已足 — CLARIFY 但槽位齐了 → 改 RECOMMENDATION(对应 reviseIntentByContext②)
        if intent == "CLARIFY_NEEDED" and merged.get("category") and \
                (merged.get("budget") or merged.get("scenario") or merged.get("brand")):
            intent = "PRODUCT_RECOMMENDATION"

        # 矫正2:信息不足 — 判了推荐 但必填槽位没齐 → 改 CLARIFY(让标签和行为一致)
        # ⚠️ PRODUCT_COMPARE 不在此列：对比基于上一轮推荐，本轮无需 category/budget 齐全。
        #    （B2 评测发现：原来连 COMPARE 也降级，导致"换个牌子看看/贵一点的"被误判成 CLARIFY，
        #     PRODUCT_COMPARE 准确率仅 1/5。摘掉 COMPARE 后应回升。）
        if intent == "PRODUCT_RECOMMENDATION" and \
                missing_slots(merged.get("category"), merged):
            intent = "CLARIFY_NEEDED"

        return {"intent": intent, "slots": merged, "confidence": confidence}
    except Exception as ex:
        print("[intent] 解析失败,降级 OUT_OF_SCOPE:", ex)
        return {"intent": "OUT_OF_SCOPE", "slots": {}, "confidence": 0.3}