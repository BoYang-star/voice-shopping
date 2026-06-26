"""有界工具调用节点（A1-2，A1-4 修订）。对标 Java `RecommendAgentBuilder`
(AgentScope ReActAgent) + `OrchestratorService.handleRecommendation/handleCompare`。

设计（面试可讲）：
  - **单步工具调用**，不是开放式 ReAct 循环：模型只决策一次（选一个工具+给参数），
    节点执行，拿到商品即结束。
  - 为什么是"单步"而不是"最多两轮"？A1-4 两轮对话测试暴露过一个 bug：当 compare
    第一轮返回空（没有更便宜的）时，多轮循环会让模型**退而调一个无约束的 search**，
    把"更便宜+不重复上轮"的硬保证绕过去、又把原商品捞回来。于是收紧成单步——
    **约束只能由代码守，不交给模型多轮自由发挥**。
  - **模型只决定"调哪个工具+用户相关参数"**；``compare_with_last`` 需要的"上一轮商品"
    由节点从 state 注入（``InjectedToolArg``），模型看不到、不会幻觉。
  - **永远有兜底**：模型没调工具 / 工具返回空 → 降级走确定性 ``run_search``
    （compare 场景也走价格锚点），保证产出结果或一句"放宽条件"的话术。
  - 节点名仍为 ``recommend``、输出键仍为 ``products`` → ``stream.py`` 的"商品卡先出"零改动。
"""
import logging

from langchain_core.messages import SystemMessage, HumanMessage

from app.config import settings
from app.llm.clients import light_llm
from app.tools.catalog import search_products, compare_with_last, run_search

log = logging.getLogger(__name__)

# 工具决策用轻量模型即可（A1-1 已验证 qwen-turbo function-calling 5/5）
_AGENT = light_llm().bind_tools([search_products, compare_with_last])

_SYS = (
    "你是电商语音导购的推荐执行模块。根据用户需求和已知槽位，调用合适的工具完成商品检索：\n"
    "- 用户明确表达购物需求（要买某品类）→ 调 search_products，参数尽量从已知槽位补全。\n"
    "- 用户在已有推荐上做价格对比（便宜点/贵点/再省点）→ 调 compare_with_last，给出 direction。\n"
    "只调用一次工具，不要用文字回答，也不要编造商品。"
)

# search_products 的合法参数（用于过滤模型偶尔混入的非 schema 字段）
_SEARCH_KEYS = ("category", "budget", "scenario", "brand", "gender")


def _format_context(state: dict) -> str:
    slots = state.get("slots", {}) or {}
    slots_text = "，".join(f"{k}={v}" for k, v in slots.items() if v is not None) or "（暂无）"
    return (
        f"当前意图：{state.get('intent')}\n"
        f"已知槽位：{slots_text}\n"
        f"用户这句话：{state.get('utterance')}"
    )


def _execute_tool_call(call: dict, state: dict) -> list:
    """执行一个 tool_call，返回商品列表。compare 的上轮商品 + 用户画像在这里注入，日志打执行实参。"""
    name = call["name"]
    args = dict(call.get("args") or {})
    profile = state.get("profile")              # 长期画像，注入工具做画像加权（B1）
    scope = state.get("scope")                  # 租户作用域，注入工具做商家隔离（A）

    if name == "compare_with_last":
        prev = state.get("products") or []
        clean = {"direction": args.get("direction"),    # 只留合法字段，剥掉模型幻觉
                 "prev_products": prev, "profile": profile, "scope": scope}
        print(f"[recommend_agent] tool=compare_with_last "
              f"direction={clean['direction']} prev_n={len(prev)}")
        return compare_with_last.invoke(clean)

    if name == "search_products":
        clean = {k: args[k] for k in _SEARCH_KEYS if args.get(k) is not None}
        clean["profile"] = profile
        clean["scope"] = scope
        print(f"[recommend_agent] tool=search_products args="
              f"{ {k: v for k, v in clean.items() if k not in ('profile', 'scope')} }")
        return search_products.invoke(clean)

    log.warning("[recommend_agent] 未知工具 %s，忽略", name)
    return []


# 价格方向关键词（compare 快路：不靠模型也能判"便宜/贵"）
_CHEAPER = ("便宜", "省", "划算", "实惠", "低一点", "低点", "便点", "再便宜", "再省")
_EXPENSIVE = ("贵", "高端", "高档", "好一点", "好点", "高一点", "再好", "升级")


def _detect_direction(utterance: str, slots: dict) -> str | None:
    """对比方向：优先用槽位里的 priceDirection，否则从话术关键词判。判不出返回 None。"""
    d = (slots or {}).get("priceDirection")
    if d in ("cheaper", "expensive"):
        return d
    u = utterance or ""
    if any(w in u for w in _CHEAPER):
        return "cheaper"
    if any(w in u for w in _EXPENSIVE):
        return "expensive"
    return None


def _fallback_search(state: dict) -> list:
    """确定性检索（C1 快路 + LLM 路的降级兜底共用）。compare 走价格锚点逻辑。"""
    slots = state.get("slots", {}) or {}
    prev = state.get("products") or []
    profile = state.get("profile")
    scope = state.get("scope")
    if state.get("intent") == "PRODUCT_COMPARE" and prev:
        direction = _detect_direction(state.get("utterance"), slots)
        if direction:
            return compare_with_last.invoke(
                {"direction": direction, "prev_products": prev, "profile": profile, "scope": scope})
    return run_search(
        category=slots.get("category"), budget=slots.get("budget"),
        scenario=slots.get("scenario"), brand=slots.get("brand"),
        gender=slots.get("gender"), query_text=state.get("utterance"),
        profile=profile, scope=scope,
    )


def recommend_agent_node(state: dict) -> dict:
    if settings.recommend_fastpath:
        # C1 快路：意图已分出推荐/对比 → 直接确定性检索，跳过"工具决策"那次 LLM 调用
        products = _fallback_search(state)
        print(f"[recommend_agent] 快路(跳过工具决策LLM)，命中 {len(products)} 款")
    else:
        # agent 路：模型自主决策一次，只认它的第一个工具调用；空则降级确定性
        messages = [SystemMessage(content=_SYS), HumanMessage(content=_format_context(state))]
        resp = _AGENT.invoke(messages)
        calls = resp.tool_calls or []
        products = _execute_tool_call(calls[0], state) if calls else []
        if not calls:
            log.info("[recommend_agent] 模型未调用工具，转降级")
        if not products:
            products = _fallback_search(state)
            print(f"[recommend_agent] 降级确定性检索，命中 {len(products)} 款")

    if not products:                # 真没有合适的
        return {"products": [], "reply": "这个条件下合适的不多，要不要放宽点条件再看看？"}
    return {"products": products}
