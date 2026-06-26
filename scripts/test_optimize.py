"""模块C 优化的离线单测（无需 key/PG）：验证纯逻辑改动不回归。

  - C2：emotion payload 裁剪只留 name/price/brand，且字段确实变少。
  - C3b：意图缓存命中（同一 (utterance, history) 第二次不再调 LLM）。
  - C1：价格方向关键词检测（compare 快路靠它，不调模型也能判"便宜/贵"）。

运行：$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_optimize.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_passed = _failed = 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}  {detail}")


# ---------------- C2：emotion payload 裁剪 ----------------
print("== C2 emotion payload 裁剪 ==")
from app.nodes.emotion import _slim_products

full = [{"id": 1001, "name": "Asics GEL", "price": 479, "brand": "Asics",
         "category": "跑鞋", "attributes": {"cushion": "high", "x": "y"},
         "match_score": 0.93, "degraded": False, "retrieval": "hybrid"}]
slim = _slim_products(full)
check("只留 name/price/brand", set(slim[0].keys()) <= {"name", "price", "brand"},
      f"keys={set(slim[0].keys())}")
check("丢掉 attributes/id/match_score", "attributes" not in slim[0] and "id" not in slim[0])
check("字段数变少", len(slim[0]) < len(full[0]))
check("空列表安全", _slim_products([]) == [] and _slim_products(None) == [])
check("缺 brand 不报错", _slim_products([{"name": "x", "price": 1}])[0] == {"name": "x", "price": 1})

# ---------------- C1：价格方向关键词检测 ----------------
print("\n== C1 价格方向检测 ==")
from app.agents.recommend_agent import _detect_direction

check("'便宜点' → cheaper", _detect_direction("有没有便宜点的", {}) == "cheaper")
check("'再省点' → cheaper", _detect_direction("再省点", {}) == "cheaper")
check("'贵一点' → expensive", _detect_direction("贵一点的有吗", {}) == "expensive")
check("'好一点' → expensive", _detect_direction("想要好一点的", {}) == "expensive")
check("槽位 priceDirection 优先", _detect_direction("随便", {"priceDirection": "cheaper"}) == "cheaper")
check("无方向词 → None", _detect_direction("推荐跑鞋", {}) is None)

# ---------------- C3b：意图缓存 ----------------
print("\n== C3b 意图缓存（mock LLM，不联网）==")
import app.nodes.intent as intent_mod


class _FakeResp:
    content = '{"intent":"PRODUCT_RECOMMENDATION","slots":{"category":"跑鞋","budget":500},"confidence":0.9}'


_calls = {"n": 0}


class _FakeLLM:
    def invoke(self, _messages):
        _calls["n"] += 1
        return _FakeResp()


intent_mod._llm = _FakeLLM()        # 替掉真 LLM
intent_mod._cache.clear()

r1 = intent_mod._classify("推荐跑鞋预算500", "（无历史）")
r2 = intent_mod._classify("推荐跑鞋预算500", "（无历史）")   # 同输入 → 应命中缓存
check("两次结果一致", r1 == r2, f"{r1} vs {r2}")
check("第二次命中缓存（LLM 只调1次）", _calls["n"] == 1, f"调用次数={_calls['n']}")
r3 = intent_mod._classify("换个牌子", "（无历史）")           # 不同输入 → 应再调
check("不同输入触发新调用", _calls["n"] == 2, f"调用次数={_calls['n']}")

print(f"\n结果：{_passed} 通过 / {_failed} 失败")
sys.exit(1 if _failed else 0)
