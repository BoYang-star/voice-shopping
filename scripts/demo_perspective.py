"""A2 端到端 demo：开启多智能体点评团，跑一轮推荐，打印点评 digest + 最终话术。
需要 .env 的 key + 连得上 PG。运行时强制开启点评团（不用改 .env、不用重启）。

跑法：  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/demo_perspective.py
"""
from app.config import settings
settings.perspective_enabled = True       # ★运行时开启（perspective_node 在调用时读取）

from app.graph.builder import graph        # noqa: E402（必须在设置开关之后导入也行，flag 是调用时读）

SESSION = "a2-perspective-demo"
CONFIG = {"configurable": {"thread_id": SESSION}}


def main():
    utter = "我想买双在水泥路上跑步的跑鞋，预算2000"
    print(f"用户：{utter}\n")
    r = graph.invoke({"utterance": utter}, CONFIG)

    print("=== 点评团 digest（三视角顺序讨论）===")
    print(r.get("perspective_digest") or "（空——点评团没产出，检查是否有商品/是否开启）")

    print("\n=== 推荐商品 ===")
    for p in r.get("products", []):
        print(f"  ¥{p.get('price')}  {p.get('name')}")

    print("\n=== 最终口语话术（已融合点评团意见）===")
    print(r.get("reply"))


if __name__ == "__main__":
    main()
