"""一轮对话的"传输无关"事件流。

把 LangGraph 的 token/状态流，编排成按发生顺序产出的事件 dict。
HTTP（/chat/stream）和 WebSocket（P4）都复用它，只是发送/序列化方式不同。

事件类型（对齐 Java StreamChunk）：
  {"type": "recommendation", "items": [...]}   商品卡，最先出（对应 PRODUCTS）
  {"type": "caption", "text": "..."}            一句字幕（对应 TEXT）
  audio 事件留到 P3/P4 接 TTS 时再加（对应 AUDIO）

对齐 Java OrchestratorService.streamHandle：
  - 推荐意图：emotion 节点 token 流 → 攒句 → 逐句 caption
  - 非推荐意图（澄清/闲聊/拒绝）：没有 emotion token，读最终 reply 整段攒句下发
  - 商品卡先于任何文字
"""
from typing import AsyncIterator

from app.graph.builder import graph
from app.voice.aggregator import SentenceAggregator


async def stream_turn(session_id: str, utterance: str, user_id=None, scope=None,
                      thread_id=None) -> AsyncIterator[dict]:
    # thread_id 默认=会话id；商家隔离时由调用方传 "m:5:会话id"，避免跨商家同 session 串号
    config = {"configurable": {"thread_id": thread_id or session_id}}   # checkpointer 据此续上下文
    agg = SentenceAggregator()
    streamed_any = False   # 这一轮是否走了 emotion token 流（决定是否需要 reply 兜底）

    # scope（租户作用域）随每轮入参注入 state，全链路据此过滤 merchant_id（None=平台级，向后兼容）
    init = {"utterance": utterance, "user_id": user_id}
    if scope is not None:
        init["scope"] = scope

    # 同时取两种流：updates（每个节点跑完的状态增量）+ messages（节点内 LLM 的 token）
    async for mode, chunk in graph.astream(
        init, config, stream_mode=["updates", "messages"]
    ):
        if mode == "updates":
            # chunk = {节点名: 该节点写回的状态增量}
            # —— P2.3 商品卡先出：recommend 节点一跑完就拿到 products，此时 emotion 还没开始
            rec = chunk.get("recommend")
            if rec and rec.get("products"):
                yield {"type": "recommendation", "items": rec["products"]}

        elif mode == "messages":
            # chunk = (消息块, metadata)
            msg, meta = chunk
            # —— P2.1 只要 emotion 节点的 token 进 TTS 通道；intent/chitchat 的 token 忽略
            if meta.get("langgraph_node") != "emotion":
                continue
            token = msg.content or ""
            if not token:
                continue
            for sentence in agg.push(token):     # 攒句（P1 的攒句器）
                streamed_any = True
                yield {"type": "caption", "text": sentence}

    # —— P2.2 收尾①：emotion 流的最后残句（常没标点）
    tail = agg.flush()
    if tail:
        streamed_any = True
        yield {"type": "caption", "text": tail}

    # —— P2.2 收尾②：非推荐分支没有 emotion token，读 state.reply 整段攒句
    #     （对齐 Java：intent != PRODUCT_RECOMMENDATION 时也要把整段回复念出来）
    if not streamed_any:
        state = graph.get_state(config).values
        reply = (state.get("reply") or "").strip()
        if reply:
            fallback = SentenceAggregator()
            for sentence in fallback.push(reply):
                yield {"type": "caption", "text": sentence}
            last = fallback.flush()
            if last:
                yield {"type": "caption", "text": last}
