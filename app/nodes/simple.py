from langchain_core.messages import SystemMessage, HumanMessage
from app.llm.clients import light_llm

_chat_llm = light_llm()


def chitchat_node(state):
    """闲聊:简短回应+引回导购"""
    resp = _chat_llm.invoke([
        SystemMessage(content="你是电商语音导购。用户在闲聊,友好简短回一句(20字内),再自然把话题引回'想买什么'。"),
        HumanMessage(content=state["utterance"]),
    ])
    return {"reply": resp.content.strip()}


def reject_node(state):
    """越权/下单:固定模板(对应 handleOutOfScope)"""
    if state.get("intent") == "ORDER_CONFIRM":
        return {"reply": "下单功能在完整版里支持，演示版先帮你挑商品哈，还想看什么？"}
    return {"reply": "我现在只负责帮你挑商品，这个问题可以找客服处理哈。我们继续聊想买什么？"}