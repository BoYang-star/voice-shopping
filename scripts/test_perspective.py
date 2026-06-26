"""A2 离线单测：多智能体点评团节点。mock LLM，不连 PG、不联网。
验证：开关关闭/无商品/异常都安全降级；开启时三人顺序发言、后者能看到前者。

跑法：  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_perspective.py
"""
import app.agents.perspective as pv
from app.config import settings


class FakeMsg:
    def __init__(self, content):
        self.content = content


class FakeLLM:
    """记录每次被喂进来的"其他角色已发言"上下文，便于验证顺序讨论。"""
    def __init__(self):
        self.seen_priors = []
        self.n = 0

    def invoke(self, messages):
        human = messages[-1].content
        # 抽出"其他角色已发言"段，验证后者能看到前者
        self.seen_priors.append(human)
        self.n += 1
        return FakeMsg(f"观点{self.n}")


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


PRODUCTS = [{"id": 9, "name": "Vaporfly 3", "price": 1999, "brand": "Nike"},
            {"id": 5, "name": "Clifton 9", "price": 1180, "brand": "HOKA"}]


def main():
    results = []

    # 1) 开关关闭 → 空 digest，且根本不调 LLM
    settings.perspective_enabled = False
    fake = FakeLLM(); pv._llm = fake
    out = pv.perspective_node({"products": PRODUCTS, "utterance": "买跑鞋"})
    results.append(case("关闭 → 空 digest", out["perspective_digest"] == ""))
    results.append(case("关闭 → 不调用 LLM", fake.n == 0))

    # 2) 开启但无商品 → 空 digest
    settings.perspective_enabled = True
    fake = FakeLLM(); pv._llm = fake
    out = pv.perspective_node({"products": [], "utterance": "买跑鞋"})
    results.append(case("无商品 → 空 digest", out["perspective_digest"] == "" and fake.n == 0))

    # 3) 开启 + 有商品 → 三人顺序发言，digest 含三人，后者看到前者
    fake = FakeLLM(); pv._llm = fake
    out = pv.perspective_node({"products": PRODUCTS, "utterance": "买跑鞋"})
    digest = out["perspective_digest"]
    results.append(case("三人都发言", fake.n == 3))
    results.append(case("digest 含三个角色名",
                        all(r in digest for r in ("价格顾问", "专业跑者", "入门买家"))))
    # 第一个角色看到的 prior 是"第一个发言"，第三个角色的 prior 里应出现前两人的观点
    results.append(case("顺序讨论：第1人无前序", "第一个发言" in fake.seen_priors[0]))
    results.append(case("顺序讨论：第3人能看到前两人观点",
                        "观点1" in fake.seen_priors[2] and "观点2" in fake.seen_priors[2]))

    # 4) LLM 抛异常 → 降级空 digest，不炸
    class BoomLLM:
        def invoke(self, m): raise RuntimeError("boom")
    pv._llm = BoomLLM()
    out = pv.perspective_node({"products": PRODUCTS, "utterance": "买跑鞋"})
    results.append(case("异常 → 降级空 digest", out["perspective_digest"] == ""))

    settings.perspective_enabled = False   # 还原
    print(f"\n=== 汇总：{sum(results)}/{len(results)} 通过 ===")


if __name__ == "__main__":
    main()
