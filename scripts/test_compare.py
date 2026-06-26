"""A1-4 端到端验证：compare（价格对比）分支。需要 .env 的 key + 连得上 PG。

跑法（项目根）：
    $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_compare.py

它走完整图（intent 分类 → 路由 → recommend_agent → emotion），用同一个 session
连发两句，验证有界工具调用的 compare 路径真的生效：
  第1轮：明确需求 → 应走 search_products
  第2轮："有没有便宜点的" → 应被判 PRODUCT_COMPARE → 走 compare_with_last
          且新结果价格全部低于第1轮最高价、不与第1轮重复。

观察服务端/本脚本 stdout 的 [recommend_agent] 日志，能看到两轮分别调了哪个工具。
"""
from app.graph.builder import graph

SESSION = "a14-compare-test"
CONFIG = {"configurable": {"thread_id": SESSION}}


def _show(tag, products):
    print(f"\n--- {tag} ---")
    for p in products:
        print(f"  id={p.get('id')}  ¥{p.get('price')}  {p.get('name')}")


def main():
    # 第 1 轮：明确购物需求。
    #  - 必须带场景：跑鞋澄清规则要求 scenario，否则 intent 被降级成 CLARIFY_NEEDED。
    #  - 预算给到 2000：让第1轮命中偏贵的款，第2轮"便宜点"才确实存在更便宜的可选
    #    （库里跑鞋价格 599~1999，预算800时只剩 599/699 两款，无更便宜空间）。
    utter1 = "我想买双在水泥路上跑步的跑鞋，预算2000"
    r1 = graph.invoke({"utterance": utter1}, CONFIG)
    p1 = r1.get("products", [])
    print(f"第1轮意图判定 = {r1.get('intent')}（期望 PRODUCT_RECOMMENDATION）")
    _show(f"第1轮 {utter1}", p1)
    if not p1:
        print(f"\n[SKIP] 第1轮没出商品。意图={r1.get('intent')}、回复={r1.get('reply')!r}。"
              "\n  若意图是 CLARIFY_NEEDED → 槽位没凑齐被澄清；若是 RECOMMENDATION → PG 跑鞋数据为空。")
        return

    # 第 2 轮：在已有推荐上要更便宜的（同一 session）
    r2 = graph.invoke({"utterance": "有没有便宜点的"}, CONFIG)
    p2 = r2.get("products", [])
    _show("第2轮 有没有便宜点的", p2)
    print(f"\n第2轮意图判定 = {r2.get('intent')}（期望 PRODUCT_COMPARE）")
    if not p2:
        print(f"[INFO] 第2轮无更便宜的，回复={r2.get('reply')!r}。"
              "\n  （若第1轮已是全场最低价，这是正确行为；想验证成功对比，提高第1轮预算。）")
        return

    # 断言
    ids1 = {p["id"] for p in p1}
    max1 = max(p["price"] for p in p1 if p.get("price") is not None)

    cheaper_ok = all(p["price"] < max1 for p in p2 if p.get("price") is not None)
    no_overlap = all(p["id"] not in ids1 for p in p2)

    print("\n=== 断言 ===")
    print(f"[{'PASS' if cheaper_ok else 'FAIL'}] 第2轮价格全部 < 第1轮最高价({max1})")
    print(f"[{'PASS' if no_overlap else 'FAIL'}] 第2轮不与第1轮重复")
    print(f"[{'PASS' if r2.get('intent') == 'PRODUCT_COMPARE' else 'WARN'}] 第2轮意图 = PRODUCT_COMPARE")


if __name__ == "__main__":
    main()
