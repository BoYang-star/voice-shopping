"""端到端验证 P2 文本流式管线。
前置：先在另一个终端启动服务  ->  uvicorn app.main:app --reload
然后运行：python scripts/test_stream.py
（需要 .env 配好 DashScope key + PG，会真实调用 LLM 和向量库）
"""
import sys
import os
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time

import httpx

URL = "http://localhost:8000/chat/stream"

CASES = [
    "推荐一双跑鞋，水泥路，预算1500",   # 推荐 → 商品卡 + 逐句字幕
    "想买点东西",                        # 澄清 → 走 reply 兜底
    "你是真人还是AI",                    # 闲聊 → 走 reply 兜底
    "帮我查物流",                        # 越权 → 走 reply 兜底
]


def run(session_id, utterance):
    print(f"\n===== 用户：{utterance} =====")
    data = {"session_id": session_id, "utterance": utterance}
    with httpx.stream("POST", URL, json=data, timeout=60, trust_env=False) as r:
        print("状态码:", r.status_code)
        start = time.perf_counter()       # 计时起点：用每行到达的相对耗时判断是否“边生成边出”
        for line in r.iter_lines():
            if not line.strip():
                continue
            ms = int((time.perf_counter() - start) * 1000)   # 从请求开始到这行到达的毫秒数
            evt = json.loads(line)
            t = evt.get("type")
            if t == "recommendation":
                print(f"  +{ms:>5}ms [商品卡]")
                for p in evt.get("items", []):
                    print(f"            - ¥{p.get('price')}  {p.get('name')}")
            elif t == "caption":
                print(f"  +{ms:>5}ms [字幕] {evt['text']}")
            elif t == "error":
                print(f"  +{ms:>5}ms [错误] {evt['detail']}")
            else:
                print(f"  +{ms:>5}ms [未知事件]", evt)


if __name__ == "__main__":
    for i, text in enumerate(CASES):
        run(f"p2-test-{i}", text)
    print("\n--- 结束 ---")
