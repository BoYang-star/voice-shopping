import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.graph.builder import graph

cases = [
    "我想买双跑鞋，水泥路，膝盖不好，预算2000",   # → 推荐
    "想买点东西",                                  # → 澄清(信息不够)
    "你是真人还是AI",                              # → 闲聊
    "帮我查物流",                                  # → 越权拒绝
]
for text in cases:
    r = graph.invoke({"utterance": text})
    print(f"用户: {text}")
    print(f"  意图: {r['intent']}")
    for p in r.get("products", []):
        print(f"    - ¥{p['price']}  {p['name']}")
    print(f"  回复: {r.get('reply')}\n")