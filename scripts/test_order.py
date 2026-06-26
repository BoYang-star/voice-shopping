"""成交闭环离线单测：指代消解 + 订单状态机。mock DB，不连库不联网。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_order.py
"""
import app.nodes.order as om
from app.order_service import resolve_reference, is_yes, is_no

CFG = {"configurable": {"thread_id": "order-test"}}
PRODS = [
    {"id": 9, "name": "超轻竞速 Vaporfly 3", "price": 1999, "brand": "Nike"},
    {"id": 8, "name": "越野跑鞋 Speedgoat 5", "price": 1580, "brand": "HOKA"},
    {"id": 3, "name": "Saucony Endorphin Speed 3", "price": 1399, "brand": "Saucony"},
]


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    r = []

    # ---- 指代消解 ----
    r.append(case("第二款 → 第2个", resolve_reference("就第二款吧", PRODS)["id"] == 8))
    r.append(case("最后一款 → 末个", resolve_reference("要最后那双", PRODS)["id"] == 3))
    r.append(case("品牌 Nike → 对应款", resolve_reference("买那个Nike的", PRODS)["id"] == 9))
    r.append(case("解析不出 → None", resolve_reference("随便", PRODS) is None))

    # ---- 确认/取消词判别（不要 含 要，必须先判 NO）----
    r.append(case("'不要了' 判 NO 而非 YES", is_no("不要了") and not (is_yes("不要了") and not is_no("不要了"))))
    r.append(case("'确认下单' 判 YES", is_yes("确认下单")))

    # mock DB 相关
    om.preview = lambda product, uid, sid, qty=1: {
        "product_id": product["id"], "name": product["name"], "sku_code": "SKU",
        "merchant_id": 1, "user_id": uid, "session_id": sid,
        "quantity": 1, "unit_price": product["price"], "total_amount": product["price"]}
    created = {}
    om.create_order = lambda pending: created.setdefault("no", "abcdef123456")
    om.flush_profile = lambda uid, st: created.setdefault("flushed", True)

    # ---- 状态机：无 pending + 选第二款 → 预览 + 写 pending ----
    out = om.order_node({"utterance": "就第二款", "products": PRODS, "user_id": 1}, CFG)
    r.append(case("选款 → 出预览 + 确认问句",
                  "确认下单吗" in out["reply"] and out["pending_order"]["product_id"] == 8))

    pending = out["pending_order"]

    # ---- 有 pending + 确认 → 真下单(mock) + 清 pending + 触发回流 ----
    out = om.order_node({"utterance": "确认", "pending_order": pending, "user_id": 1}, CFG)
    r.append(case("确认 → 下单成功 + 清 pending",
                  "下单成功" in out["reply"] and out["pending_order"] is None))
    r.append(case("确认 → 触发画像回流", created.get("flushed") is True))

    # ---- 有 pending + 取消 → 清 pending ----
    out = om.order_node({"utterance": "算了不要了", "pending_order": pending, "user_id": 1}, CFG)
    r.append(case("取消 → 没下单 + 清 pending",
                  "没给你下单" in out["reply"] and out["pending_order"] is None))

    # ---- 有 pending + 含糊 → 维持 pending、追问 ----
    out = om.order_node({"utterance": "这个怎么样", "pending_order": pending, "user_id": 1}, CFG)
    r.append(case("含糊 → 维持 pending 追问", out["pending_order"] == pending and "确认" in out["reply"]))

    # ---- 无 pending + 解析不出 → 追问哪一款 ----
    out = om.order_node({"utterance": "下单", "products": PRODS, "user_id": 1}, CFG)
    r.append(case("没指明哪款 → 追问", "哪一款" in out["reply"]))

    print(f"\n=== 汇总：{sum(r)}/{len(r)} 通过 ===")


if __name__ == "__main__":
    main()
