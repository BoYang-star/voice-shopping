"""诊断：emotion 节点的 token 到底是【陆续到达】还是【节点结束一次性吐】。需 key + PG。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/diag_stream.py

读法：
  - 若 emotion token 的时间戳【一个个递增、铺开在几秒里】→ 模型层在流式，问题在下游；
  - 若 emotion token 全部【挤在 "emotion done" 前后同一刻】→ 同步节点把 token 缓冲到结束才吐
    （= 当前现象的根因），需把 emotion 改成 async 才能真逐 token 出。
"""
import asyncio
import time

from app.graph.builder import graph


async def go():
    cfg = {"configurable": {"thread_id": "diag-stream"}}
    t0 = time.perf_counter()
    n = 0

    async for mode, chunk in graph.astream(
        {"utterance": "推荐一双跑鞋，水泥路，预算1500", "user_id": None},
        cfg, stream_mode=["updates", "messages"],
    ):
        ms = (time.perf_counter() - t0) * 1000
        if mode == "messages":
            msg, meta = chunk
            content = getattr(msg, "content", "") or ""
            if content:                       # 不过滤节点名：先看到底有没有 token、来自哪个节点
                n += 1
                node = meta.get("langgraph_node")
                print(f"+{ms:7.0f}ms  [msg] node={node!r} token={content[:20]!r}")
        elif mode == "updates":
            for node in chunk:
                print(f"+{ms:7.0f}ms  [节点完成] {node}")

    print(f"\n共捕获 {n} 个 token（任意节点）。")


if __name__ == "__main__":
    asyncio.run(go())
