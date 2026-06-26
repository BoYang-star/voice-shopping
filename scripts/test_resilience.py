"""C3 验证：LLM 重试/超时配置 + 模型降级机制。不联网（仅构造与机制校验）。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_resilience.py
"""
from langchain_core.runnables import RunnableLambda

from app.llm.clients import light_llm, main_llm, resilient_main


def boom(_):
    raise RuntimeError("primary down")


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    results = []

    # 1) 客户端确实带了超时 + 重试（构造层）
    lt, mn = light_llm(), main_llm()
    results.append(case("light: timeout + max_retries 已设",
                        lt.request_timeout == 30 and lt.max_retries == 2))
    results.append(case("main: timeout + max_retries 已设 + streaming",
                        mn.request_timeout == 30 and mn.max_retries == 2 and mn.streaming))

    # 2) 模型降级机制：主 runnable 抛错 → 自动走 fallback（用 RunnableLambda 验证 with_fallbacks 行为）
    chain = RunnableLambda(boom).with_fallbacks([RunnableLambda(lambda x: "fallback-ok")])
    results.append(case("with_fallbacks: 主挂 → 走兜底", chain.invoke("x") == "fallback-ok"))

    # 3) resilient_main 是带 fallback 的 runnable（结构校验，不发请求）
    rm = resilient_main()
    results.append(case("resilient_main 带 fallbacks",
                        hasattr(rm, "fallbacks") and len(rm.fallbacks) == 1))

    print(f"\n=== 汇总：{sum(results)}/{len(results)} 通过 ===")


if __name__ == "__main__":
    main()
