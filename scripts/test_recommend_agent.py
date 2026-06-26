"""A1-2 离线单测：mock LLM + mock 工具，验证有界工具调用节点的控制流。
不连 PG、不联网，只测节点逻辑（步数封顶 / 注入上轮商品 / 降级兜底）。

跑法：  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_recommend_agent.py
"""
import app.agents.recommend_agent as ra


# ---- 假对象 ----
class FakeResp:
    def __init__(self, tool_calls):
        self.tool_calls = tool_calls
        self.content = ""


class FakeAgent:
    """按脚本逐轮返回 tool_calls，并记录被调用了几次（验证'有界'）。"""
    def __init__(self, scripted):
        self.scripted = scripted
        self.calls = 0

    def invoke(self, messages):
        tc = self.scripted[self.calls] if self.calls < len(self.scripted) else []
        self.calls += 1
        return FakeResp(tc)


class FakeTool:
    def __init__(self, ret, recorder):
        self.ret, self.recorder = ret, recorder

    def invoke(self, args):
        self.recorder.append(args)
        return self.ret


def _patch(monkey: dict):
    """临时替换 recommend_agent 模块里的依赖，返回还原函数。"""
    saved = {k: getattr(ra, k) for k in monkey}
    for k, v in monkey.items():
        setattr(ra, k, v)
    return lambda: [setattr(ra, k, v) for k, v in saved.items()]


P = lambda i, price: {"id": i, "name": f"商品{i}", "price": price, "category": "跑鞋"}


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    results = []

    # 1) search_products 命中 → 用工具结果，且只调一次 LLM（有界停止）
    rec = []
    agent = FakeAgent([[{"name": "search_products",
                         "args": {"category": "跑鞋", "budget": 500}, "id": "1"}]])
    undo = _patch({"_AGENT": agent,
                   "search_products": FakeTool([P(1, 479), P(2, 450)], rec)})
    out = ra.recommend_agent_node({"intent": "PRODUCT_RECOMMENDATION",
                                   "slots": {"category": "跑鞋", "budget": 500},
                                   "utterance": "买跑鞋预算500"})
    undo()
    results.append(case("search 命中 → 返回工具结果",
                        out["products"] == [P(1, 479), P(2, 450)]))
    results.append(case("有界：拿到商品后只调 1 次 LLM", agent.calls == 1))

    # 2) compare_with_last → 上轮商品被注入（模型没给 prev_products）
    rec = []
    agent = FakeAgent([[{"name": "compare_with_last",
                         "args": {"direction": "cheaper"}, "id": "1"}]])
    prev = [P(1, 500), P(2, 600)]
    undo = _patch({"_AGENT": agent,
                   "compare_with_last": FakeTool([P(3, 380)], rec)})
    out = ra.recommend_agent_node({"intent": "PRODUCT_COMPARE",
                                   "slots": {"category": "跑鞋", "priceDirection": "cheaper"},
                                   "utterance": "有没有便宜点的",
                                   "products": prev})
    undo()
    results.append(case("compare：节点注入了上轮商品",
                        rec and rec[0].get("prev_products") == prev))
    results.append(case("compare：返回工具结果", out["products"] == [P(3, 380)]))

    # 3) 模型不调工具 → 降级确定性检索
    agent = FakeAgent([[]])     # 第一轮就没有 tool_call
    undo = _patch({"_AGENT": agent,
                   "_fallback_search": lambda s: [P(9, 300)]})
    out = ra.recommend_agent_node({"intent": "PRODUCT_RECOMMENDATION",
                                   "slots": {"category": "跑鞋"}, "utterance": "随便看看跑鞋"})
    undo()
    results.append(case("无工具调用 → 走降级兜底", out["products"] == [P(9, 300)]))

    # 4) 降级也没结果 → 给"放宽条件"话术
    agent = FakeAgent([[]])
    undo = _patch({"_AGENT": agent, "_fallback_search": lambda s: []})
    out = ra.recommend_agent_node({"intent": "PRODUCT_RECOMMENDATION",
                                   "slots": {"category": "跑鞋"}, "utterance": "买跑鞋"})
    undo()
    results.append(case("空结果 → 返回放宽条件话术",
                        out["products"] == [] and "放宽" in (out.get("reply") or "")))

    print(f"\n=== 汇总：{sum(results)}/{len(results)} 通过 ===")


if __name__ == "__main__":
    main()
