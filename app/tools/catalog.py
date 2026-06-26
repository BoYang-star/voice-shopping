"""导购工具集：暴露给 LLM 的 @tool（A1 有界工具调用用）。

设计原则（面试可讲）：
  - LLM 只负责"决定调哪个工具 + 填用户意图相关的参数"（category/budget/direction…）。
  - "上一轮推荐过哪些商品"这类**不能让模型幻觉**的数据，用 ``InjectedToolArg`` 由
    节点在执行时注入，模型在 schema 里根本看不到它，自然不会乱填。
  - 真正的检索逻辑复用 ``app.retrieval`` 层，工具只是薄壳，不重写召回/重排。

对齐 Java：
  - search_products      ←→ RecommendCandidatesService.fetchCandidates + ProfileReranker
  - compare_with_last    ←→ OrchestratorService.handleCompare 的价格锚点逻辑
"""
from typing import Annotated, Optional

from langchain_core.tools import tool, InjectedToolArg


def run_search(*, category: Optional[str] = None, budget: Optional[int] = None,
               scenario: Optional[str] = None, brand: Optional[str] = None,
               gender: Optional[str] = None, price_min: Optional[int] = None,
               exclude_ids: Optional[list] = None, query_text: Optional[str] = None,
               profile: Optional[dict] = None, scope: Optional[dict] = None,
               top_k: int = 20) -> list[dict]:
    """统一检索执行：组装 slots → 向量召回 → 画像重排 → Top3。

    工具体和节点的**降级路径**都走这一个函数，保证行为一致、只有一处检索逻辑。
    profile 为用户长期画像（B1），透传给 rerank 做画像加权；为 None 时等于不加权。
    scope 为会话级租户作用域（商家隔离）：透传给 search 在 SQL 出口过滤 merchant_id；
    None=平台级（向后兼容，现有 eval/测试零改动）。

    检索层（依赖 psycopg/pgvector）在函数内部懒加载：仅"绑定工具让模型决策"时
    无需连库，也让模块导入更轻。
    """
    from app.retrieval.vector_search import search
    from app.retrieval.reranker import rerank
    from app.auth.scope import SessionScope
    from app.config import settings

    # fail-closed：缺作用域（None=没被携带，是 bug）就报错，不静默看全库。
    # 显式「平台级」作用域（SessionScope/平台 dict）不在此列——只拦"作用域丢失"。
    if settings.scope_strict and scope is None:
        raise PermissionError("scope_strict: 检索必须携带作用域（scope 丢失，拒绝无租户检索）")

    slots = {
        "category": category, "budget": budget, "scenario": scenario,
        "brand": brand, "gender": gender, "price_min": price_min,
    }
    slots = {k: v for k, v in slots.items() if v is not None}

    # 向量查询文本：优先用调用方给的原话；否则用槽位值拼一个语义查询
    query = query_text or " ".join(str(v) for v in (category, scenario, brand) if v) \
        or (category or "")

    scope_obj = SessionScope.from_dict(scope) if not isinstance(scope, SessionScope) else scope
    items = search(query, slots, top_k=top_k, exclude_ids=exclude_ids, scope=scope_obj)
    if not items:
        return []
    return rerank(items, slots, profile)[:3]


@tool
def search_products(
    category: str,
    budget: Optional[int] = None,
    scenario: Optional[str] = None,
    brand: Optional[str] = None,
    gender: Optional[str] = None,
    profile: Annotated[Optional[dict], InjectedToolArg] = None,
    scope: Annotated[Optional[dict], InjectedToolArg] = None,
) -> list[dict]:
    """按用户需求检索商品，返回最匹配的前 3 款。
    适用于用户明确表达购物需求时（如"买跑鞋预算500"、"换个 Nike 的"、"看看商务手表"）。

    Args:
        category: 商品品类，中文（如"跑鞋""手表""T恤"）。必填。
        budget: 预算上限，单位元。可选。
        scenario: 使用场景（如"水泥路跑步""商务场合"）。可选。
        brand: 品牌（如"Nike""Asics"）。可选。
        gender: 性别限定（"male"/"female"/"unisex"）。可选。
        profile: 用户长期画像（由系统注入，模型无需也无法提供）。
        scope: 会话级租户作用域（由系统注入，模型看不到也无法篡改 → 强隔离）。
    """
    return run_search(category=category, budget=budget, scenario=scenario,
                      brand=brand, gender=gender, profile=profile, scope=scope)


@tool
def compare_with_last(
    direction: str,
    prev_products: Annotated[Optional[list], InjectedToolArg] = None,
    profile: Annotated[Optional[dict], InjectedToolArg] = None,
    scope: Annotated[Optional[dict], InjectedToolArg] = None,
) -> list[dict]:
    """在上一轮推荐的基础上，找更便宜或更贵的同类商品。
    适用于用户在已有推荐上做价格对比时（如"有没有便宜点的""贵一点的""再省点"）。

    以**上一轮实际价格**为锚（而非用户给的 budget 上限）：
    cheaper → 新上限 = 上轮最高价 × 0.8；expensive → 新下限 = 上轮最低价 × 1.2。
    并排除上轮已推过的商品，避免重复。

    Args:
        direction: 价格方向，"cheaper"（更便宜）或 "expensive"（更贵）。
        prev_products: 上一轮推荐商品列表（由系统注入，模型无需也无法提供）。
        profile: 用户长期画像（由系统注入）。
        scope: 会话级租户作用域（由系统注入，模型看不到也无法篡改 → 强隔离）。
    """
    prev = prev_products or []
    prices = [p["price"] for p in prev if p.get("price") is not None]

    budget = None
    price_min = None
    if prices:
        if direction == "cheaper":
            budget = int(max(prices) * 0.8)        # 比上轮任何一款都便宜
        elif direction == "expensive":
            price_min = int(min(prices) * 1.2)     # 比上轮任何一款都贵

    exclude_ids = [p["id"] for p in prev if p.get("id") is not None]
    # 沿用上轮品类，保证比的是同类商品
    category = prev[0].get("category") if prev else None

    return run_search(category=category, budget=budget, price_min=price_min,
                      exclude_ids=exclude_ids, profile=profile, scope=scope)
