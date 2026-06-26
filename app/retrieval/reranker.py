def rerank(items: list[dict], slots: dict | None = None,
           profile: dict | None = None) -> list[dict]:
    """画像重排（确定性 Java→确定性 Python）。对标 Java ProfileReranker.rerank。
    打分 = 召回相关性 + 预算锚点 +（有画像时）品牌亲和 / 价格敏感 / 已购降权。
    """
    return sorted(items, key=lambda it: _score(it, slots, profile), reverse=True)


def _score(item: dict, slots: dict | None, profile: dict | None = None) -> float:
    score = item.get("match_score", 0.0)
    budget = (slots or {}).get("budget")
    price = item.get("price")

    # 预算锚点:价格接近预算上限(60%~95%档)的优先,远低于预算的轻微扣分
    if budget and price and price <= budget and budget > 0:
        ratio = price / budget
        if ratio >= 0.6:
            score += 0.25
        elif ratio >= 0.4:
            score += 0.05
        else:
            score -= 0.10

    # 画像加权（对标 Java ProfileReranker.computeScore）。空画像时各项为 0，等于不加权。
    if profile:
        # 1) 偏好品牌加分
        brand = item.get("brand") or ""
        brand_aff = (profile.get("brand_affinity") or {}).get(brand, 0.0)
        score += brand_aff * 0.2

        # 2) 价格敏感：超过用户平均客单价 1.5 倍，按敏感度扣分
        avg = profile.get("avg_order_amount")
        if avg and price and avg > 0 and price / avg > 1.5:
            sens = profile.get("price_sensitivity")
            sens = 0.5 if sens is None else sens
            score -= 0.15 * sens

        # 3) 最近已买过同款 → 降权（别老推同一件）
        if item.get("id") in (profile.get("recent_purchased") or []):
            score -= 0.3

    return score
