"""成交闭环端到端 demo：推荐 → 选第二款 → 确认 → 真写 order_record。需 key + PG。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/demo_order.py

验证点：第3轮"确认"后回复带订单尾号，且 DB 的 order_record 真多了一条 PAID 订单。
"""
from app.graph.builder import graph
from app.db.pool import get_conn

SESSION = "order-demo"
CFG = {"configurable": {"thread_id": SESSION}}


def main():
    r1 = graph.invoke({"utterance": "我想买双在水泥路上跑步的跑鞋，预算2000", "user_id": 1}, CFG)
    print("第1轮 推荐：")
    for p in r1.get("products", []):
        print(f"   id={p['id']}  ¥{p['price']}  {p['name']}")

    r2 = graph.invoke({"utterance": "就第二款吧", "user_id": 1}, CFG)
    print(f"\n第2轮『就第二款吧』 意图={r2.get('intent')}")
    print("   回复：", r2.get("reply"))
    print("   pending：", r2.get("pending_order"))

    r3 = graph.invoke({"utterance": "确认下单", "user_id": 1}, CFG)
    print("\n第3轮『确认下单』（应短路直达 order，跳过意图）")
    print("   回复：", r3.get("reply"))
    print("   pending（应已清空）：", r3.get("pending_order"))

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT order_no, product_id, total_amount, status, created_at "
            "FROM order_record WHERE session_id = %s ORDER BY created_at DESC LIMIT 3",
            [SESSION],
        ).fetchall()
    print("\nDB order_record 里的最新订单：")
    for row in rows:
        print(f"   order_no={row[0][:8]}…  product={row[1]}  ¥{row[2]}  status={row[3]}")
    print("\n看到一条 status=PAID 的订单 = 成交闭环跑通。")


if __name__ == "__main__":
    main()
