"""A1-1 排雷脚本：验证 DashScope 兼容模式下 bind_tools 能否正确触发 tool_call。

这是 Phase A 唯一的技术不确定点——qwen 走 OpenAI 兼容模式的 function-calling
是否稳定。这里**只验证模型的"决策"**（调哪个工具、给什么参数），不执行检索，
所以**只需要 .env 里的 dashscope key，不需要连 PG**。

跑法：
    python scripts/test_tools.py            # 验证工具决策（需要 key，联网）
    python scripts/test_tools.py --light    # 用轻量模型(qwen-turbo)验证（默认）
    python scripts/test_tools.py --main     # 用主模型(qwen-plus)验证，对比稳定性

判定：每条用例打印模型选了哪个工具 + 参数；末尾给 PASS/FAIL 汇总。
"""
import sys

from langchain_core.messages import HumanMessage, SystemMessage

from app.llm.clients import light_llm, main_llm
from app.tools.catalog import search_products, compare_with_last

# 给一个最小系统提示，模拟节点里会有的指令（让模型知道"该用工具"）
_SYS = (
    "你是电商导购的推荐执行模块。根据用户这句话，调用合适的工具完成商品检索。"
    "明确购物需求用 search_products；在已有推荐上做价格对比（便宜点/贵点）用 compare_with_last。"
    "只调用工具，不要直接用文字回答。"
)

# (用户输入, 期望调用的工具名)
CASES = [
    ("我想买双跑鞋，预算500左右", "search_products"),
    ("看看有没有商务手表，3000以内", "search_products"),
    ("换个 Nike 的跑鞋", "search_products"),
    ("有没有便宜点的", "compare_with_last"),
    ("这几款里贵一点的还有吗", "compare_with_last"),
]


def main():
    use_main = "--main" in sys.argv
    llm = (main_llm() if use_main else light_llm()).bind_tools(
        [search_products, compare_with_last]
    )
    model_name = "qwen-plus(main)" if use_main else "qwen-turbo(light)"
    print(f"=== bind_tools 排雷：{model_name} ===\n")

    passed = 0
    for utterance, expected in CASES:
        try:
            resp = llm.invoke([SystemMessage(content=_SYS),
                               HumanMessage(content=utterance)])
            calls = resp.tool_calls or []
            if not calls:
                print(f"[FAIL] {utterance!r}\n   未触发任何 tool_call，文字回复={resp.content!r}\n")
                continue
            got = calls[0]["name"]
            args = calls[0]["args"]
            ok = got == expected
            passed += ok
            print(f"[{'PASS' if ok else 'WARN'}] {utterance!r}\n"
                  f"   期望={expected} 实际={got} 参数={args}\n")
        except Exception as e:
            print(f"[ERROR] {utterance!r}\n   {type(e).__name__}: {e}\n")

    print(f"=== 汇总：{passed}/{len(CASES)} 命中期望工具 ===")
    print("注：WARN 表示触发了工具但选得不是期望那个——也说明 function-calling 本身是通的。")
    print("只要不是大面积 FAIL/ERROR，bind_tools 就可用，可继续 A1-2。")


if __name__ == "__main__":
    main()
