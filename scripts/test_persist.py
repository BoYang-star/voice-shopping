"""验证短期记忆已持久化（跨进程/重启不丢）。需 PG + langgraph-checkpoint-postgres。

两步（**分两次进程跑**，模拟"重启"）：
  1) 写一轮：   python scripts/test_persist.py
  2) 另起进程读：python scripts/test_persist.py --check
若第 2 步（全新进程）能读到第 1 步的 history/products，就证明 checkpoint 真持久化在 PG、重启不丢。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."
"""
import sys

from app.graph.builder import graph

CFG = {"configurable": {"thread_id": "persist-test"}}


def main():
    if "--check" in sys.argv:
        st = graph.get_state(CFG).values
        hist = st.get("history", [])
        prods = st.get("products", [])
        print(f"[读] 新进程读到 history {len(hist)} 条、products {len(prods)} 款")
        if hist:
            print("    最近一轮摘要：", hist[-1])
            print("\n✅ 跨进程读到了 → 短期记忆已持久化在 PG，重启不丢。")
        else:
            print("\n❌ 没读到 → 还是没持久化（检查 checkpointer/表）。")
    else:
        r = graph.invoke(
            {"utterance": "我想买双在水泥路上跑步的跑鞋，预算2000", "user_id": 1}, CFG)
        print(f"[写] 已写入一轮：intent={r.get('intent')}、products={len(r.get('products', []))} 款")
        print("现在【另起一个进程】跑：python scripts/test_persist.py --check")


if __name__ == "__main__":
    main()
