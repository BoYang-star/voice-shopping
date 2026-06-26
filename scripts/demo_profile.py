"""B1-4 端到端 demo：两级记忆的长期画像闭环。需要 .env 的 key + 连得上 PG。

Part A —— 画像如何改变排序：同一句话，空画像 vs user=1 画像，并排看 Top3 差异。
Part B —— 会话结束回流：user=1 聊一段（买手表 + 多次说"便宜"），flush_profile 后
          打印画像前后变化（品类亲和 +0.05、价格敏感 +0.1）。

跑法：  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/demo_profile.py
注：Part B 会写库（user=1 的手表亲和/价格敏感累加）；多跑几次会逼近上限，属正常。
"""
from app.graph.builder import graph
from app.memory.profile import load_profile, flush_profile, invalidate


def _top(products):
    return [f"¥{p['price']:<7} {p.get('brand','')}  {p['name']}" for p in products]


def main():
    # ===================== Part A：画像改变排序 =====================
    utter = "我想买双在水泥路上跑步的跑鞋，预算2000"
    print("【Part A】同一句话：空画像 vs user=1 画像")
    print("用户：", utter, "\n")

    rA = graph.invoke({"utterance": utter, "user_id": None},
                      {"configurable": {"thread_id": "demoA0"}})
    print("空画像 Top3：")
    for s in _top(rA.get("products", [])):
        print("   ", s)

    invalidate(1)
    rB = graph.invoke({"utterance": utter, "user_id": 1},
                      {"configurable": {"thread_id": "demoA1"}})
    print("\nuser=1 画像 Top3（已购 Nike 被降权、偏好品牌微调）：")
    for s in _top(rB.get("products", [])):
        print("   ", s)

    # ===================== Part B：会话结束画像回流 =====================
    print("\n\n【Part B】会话结束画像回流（user=1：买手表 + 多次说便宜）")
    cfg = {"configurable": {"thread_id": "demoB"}}
    for u in ["我想买块手表，预算3000", "有没有便宜点的", "还有更便宜的吗"]:
        graph.invoke({"utterance": u, "user_id": 1}, cfg)
        print("   对话：", u)

    invalidate(1)
    before = load_profile(1)
    print(f"\n回流前：手表亲和={before['category_affinity'].get('手表')}  "
          f"价格敏感={before['price_sensitivity']}")

    state = graph.get_state(cfg).values
    flush_profile(1, state)

    invalidate(1)
    after = load_profile(1)
    print(f"回流后：手表亲和={after['category_affinity'].get('手表')}  "
          f"价格敏感={after['price_sensitivity']}")
    print("\n（手表亲和 +0.05、价格敏感 +0.1 即为回流生效。这就是长期记忆的写回闭环。）")


if __name__ == "__main__":
    main()
