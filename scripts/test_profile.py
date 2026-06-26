"""B1-2 离线单测：画像感知重排。不连库、不联网。
验证 rerank 在有画像时按 品牌亲和 / 价格敏感 / 已购降权 改变排序。

跑法：  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_profile.py
"""
from app.retrieval.reranker import rerank


def ids(items):
    return [it["id"] for it in items]


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    results = []

    # 基础候选：按 match_score 排应是 2 > 1 > 3（不给 budget，避开预算锚点干扰）
    base = [
        {"id": 1, "brand": "Nike", "price": 600, "match_score": 0.90},
        {"id": 2, "brand": "Adidas", "price": 600, "match_score": 0.92},
        {"id": 3, "brand": "Nike", "price": 600, "match_score": 0.85},
    ]

    # 1) 无画像 → 纯相关性序
    results.append(case("无画像 → [2,1,3]", ids(rerank(base, {})) == [2, 1, 3]))

    # 2) 偏好 Nike（+0.2）→ id1=1.10, id3=1.05, id2=0.92 → [1,3,2]
    p_brand = {"brand_affinity": {"Nike": 1.0}}
    results.append(case("偏好 Nike → [1,3,2]", ids(rerank(base, {}, p_brand)) == [1, 3, 2]))

    # 3) 已购过 id2（-0.3）→ id2=0.62 → [1,3,2]
    p_bought = {"recent_purchased": [2]}
    results.append(case("已购 id2 降权 → [1,3,2]", ids(rerank(base, {}, p_bought)) == [1, 3, 2]))

    # 4) 价格敏感：均价 300，id 价 600（2倍>1.5），敏感度 1.0 → 全部 -0.15，序不变但分降
    p_sens = {"avg_order_amount": 300, "price_sensitivity": 1.0}
    scored = rerank(base, {}, p_sens)
    results.append(case("价格敏感 → 序仍 [2,1,3]（同比扣分）", ids(scored) == [2, 1, 3]))

    # 5) 空画像 dict（load_profile 兜底返回的那种）→ 不报错、等于不加权
    empty = {"category_affinity": {}, "brand_affinity": {}, "recent_purchased": [],
             "price_sensitivity": None, "avg_order_amount": None}
    results.append(case("空画像 → 等于不加权 [2,1,3]", ids(rerank(base, {}, empty)) == [2, 1, 3]))

    print(f"\n=== 汇总：{sum(results)}/{len(results)} 通过 ===")


if __name__ == "__main__":
    main()
