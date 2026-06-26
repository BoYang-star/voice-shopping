import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.graph.builder import graph

config = {"configurable": {"thread_id": "demo-1"}}   # ← 同一个thread_id=同一次会话

turns = [
    "我想买双跑鞋",                    # 第1轮:信息不够 → 追问
    "水泥路，膝盖不好，预算2000",       # 第2轮:它该记得是"跑鞋" → 直接推荐
    "有没有便宜点的",                  # 第3轮:对比(记得上轮在聊跑鞋)
]
for t in turns:
    r = graph.invoke({"utterance": t}, config)        # 注意:传了config(带thread_id)
    print(f"用户: {t}")
    print(f"  意图: {r['intent']}  槽位: {r.get('slots')}")
    for p in r.get("products", [])[:3]:
        print(f"    - ¥{p['price']} {p['name']}")
    print(f"  回复: {r.get('reply')}\n")