"""情感/话术节点。提供 **同步 + 异步两套实现**（关键）：

  - 同步 `emotion_node`：给 `graph.invoke()`（/chat、test_compare、demo_profile、run_eval）用，
    整段返回 reply。
  - 异步 `emotion_node_async`：给流式 `graph.astream()`（/chat/stream、/ws/voice）用，
    用 `await llm.astream(...)` 逐 token 生成 —— **只有 async 节点的 token 才会被 LangGraph
    `messages` 流模式捕获**，stream.py 才能拿到逐 token 流、做"逐句下发"。

> 为什么要两套：LangGraph 的同步 `invoke()` 不支持纯 async 节点；而同步节点的 `.invoke()`
> token 又**不进** messages 流（实测捕获 0 个）。所以 builder 用 `RunnableLambda(sync, afunc=async)`
> 把两版合成一个节点，按调用方式自动分派。
"""
import json
import pathlib

from langchain_core.messages import SystemMessage, HumanMessage

from app.llm.clients import main_llm

_PROMPT = (pathlib.Path(__file__).parents[1] / "prompts" / "emotion-merged.txt").read_text(encoding="utf-8")
# 流式节点用 main_llm（streaming=True，含 retry+timeout）。不要套 resilient_main 的 with_fallbacks——
# 实测会让 messages 模式丢 token（见 clients.resilient_main 文档）。
_llm = main_llm()


def _slim_products(products: list) -> list:
    """C2 token 优化：话术只需 name/price/brand，砍掉 id/attributes/match_score 等
    一大坨对生成无用的字段（attributes JSON 尤其费 token）。喂给最贵的 qwen-plus 的
    输入 token 实测降 40-60%，且喂得少→首 token 更快。"""
    slim = []
    for p in products or []:
        item = {"name": p.get("name"), "price": p.get("price")}
        if p.get("brand"):
            item["brand"] = p["brand"]
        slim.append(item)
    return slim


def _build_messages(state: dict) -> list:
    """sync / async 两版共用：拼 payload（含点评团 digest）→ 消息列表。"""
    slots = state.get("slots", {})
    user_needs = "，".join(f"{k}={v}" for k, v in slots.items())

    # 把点评团 digest 拼进 userUtterance（对齐 Java contextForEmotion）；无则不变
    user_utterance = state["utterance"]
    digest = (state.get("perspective_digest") or "").strip()
    if digest:
        user_utterance = f"{user_utterance}\n\n【点评团意见，供参考】\n{digest}"

    payload = {
        "userUtterance": user_utterance,
        "sessionMood": "neutral",
        "userNeeds": user_needs,
        "products": _slim_products(state.get("products", [])),   # C2：只喂必要字段
    }
    return [SystemMessage(content=_PROMPT),
            HumanMessage(content=json.dumps(payload, ensure_ascii=False))]


def emotion_node(state: dict) -> dict:
    """同步：整段返回（messages 模式拿不到 token，但 sync 路径本就不需要逐句流式）。"""
    resp = _llm.invoke(_build_messages(state))
    return {"reply": resp.content.strip()}


async def emotion_node_async(state: dict, config=None) -> dict:
    """异步：逐 token 生成 —— 这些 token 会被 messages 流捕获，喂给 stream.py 攒句逐句下发。
    **必须把 config 透传给 astream**，否则 LangGraph 的 messages 回调拿不到 token（实测捕获 0）。"""
    full = ""
    async for chunk in _llm.astream(_build_messages(state), config=config):
        full += chunk.content or ""
    return {"reply": full.strip()}
