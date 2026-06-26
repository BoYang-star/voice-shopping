from langgraph.graph import StateGraph, START, END
from langchain_core.runnables import RunnableLambda
from app.graph.state import GraphState
from app.graph.router import route_by_intent, route_entry
from app.memory.checkpoint import checkpointer
from app.memory.profile import load_profile_node          # B1：长期画像入口
from app.nodes.intent import intent_node
from app.nodes.clarify import clarify_node
from app.agents.recommend_agent import recommend_agent_node   # A1-3：换成有界工具调用节点
from app.agents.perspective import perspective_node           # A2：多智能体点评团
from app.nodes.emotion import emotion_node, emotion_node_async
from app.nodes.order import order_node                       # 成交闭环
from app.nodes.simple import chitchat_node, reject_node
from app.nodes.finalize import finalize_node

def build_graph():
    g = StateGraph(GraphState)

    # 1. 注册所有节点(给每个起个名字)
    g.add_node("load_profile", load_profile_node)   # B1：入口先读长期画像
    g.add_node("intent", intent_node)
    g.add_node("clarify", clarify_node)
    g.add_node("recommend", recommend_agent_node)   # 节点名不变 → stream.py 零改动
    g.add_node("perspective", perspective_node)     # A2：点评团（默认关，配置开）
    # emotion 双实现：sync(invoke 用) + async(astream 用，逐 token 流式才生效)
    g.add_node("emotion", RunnableLambda(emotion_node, afunc=emotion_node_async))
    g.add_node("order", order_node)                 # 成交闭环：预览→确认/取消
    g.add_node("chitchat", chitchat_node)
    g.add_node("reject", reject_node)
    g.add_node("finalize", finalize_node)          # ← 新增

    # 2. 入口 → 读画像 → 短路判断
    #    有待确认订单 → 直达 order（解读"确认/取消"，跳过意图分类，对齐 Java phase 短路）
    #    否则 → 正常意图分类
    g.add_edge(START, "load_profile")
    g.add_conditional_edges("load_profile", route_entry, {
        "order": "order",
        "intent": "intent",
    })

    # 3. ★条件路由:intent之后,用route_by_intent决定去哪个节点(这就是switch!)
    g.add_conditional_edges("intent", route_by_intent, {
        "recommend": "recommend",   # router返回"recommend" → 跳recommend节点
        "clarify": "clarify",
        "order": "order",
        "chitchat": "chitchat",
        "reject": "reject",
    })

    # 4. 各分支的后续连线
    # 推荐/对比 → 点评团 → 情感（点评团关闭时直接透传空 digest，等于没插）
    g.add_edge("recommend", "perspective")
    g.add_edge("perspective", "emotion")
    # ↓ 各分支不再直接到END,改成先经过 finalize(记历史)再END
    g.add_edge("emotion", "finalize")
    g.add_edge("clarify", "finalize")
    g.add_edge("order", "finalize")
    g.add_edge("chitchat", "finalize")
    g.add_edge("reject", "finalize")
    g.add_edge("finalize", END)


    return g.compile(checkpointer=checkpointer)   # ← 必须有 checkpointer=checkpointer


graph = build_graph()