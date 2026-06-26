"""攒句器离线单测：不连网络/数据库/LLM，纯逻辑。
运行： python scripts/test_aggregator.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.voice.aggregator import SentenceAggregator

_passed = 0
_failed = 0


def check(name, got, expected):
    global _passed, _failed
    if got == expected:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}\n         期望: {expected!r}\n         实际: {got!r}")


def collect(tokens, soft_max=60):
    """把一串 token 喂进攒句器，收集 push 出来的句子 + flush 的残句。"""
    agg = SentenceAggregator(soft_max=soft_max)
    out = []
    for t in tokens:
        out.extend(agg.push(t))
    tail = agg.flush()
    return out, tail


# 1) 一句话被拆成很多小 token 流进来（最常见：LLM 逐字吐）
sents, tail = collect(["好", "，", "鸡", "哥", "挑", "了", "几", "款", "。"])
check("逐字流-含逗号断句", sents, ["好，", "鸡哥挑了几款。"])
check("逐字流-无残句", tail, None)

# 2) 一个 token 里就带了多个句末标点 → 应切成多句
sents, tail = collect(["第一款不错，第二款也行。"])
check("单token多标点-切成多句", sents, ["第一款不错，", "第二款也行。"])
check("单token多标点-无残句", tail, None)

# 3) 结尾没有标点 → push 阶段不吐，靠 flush 收尾（对齐 Java 的 tail 处理）
sents, tail = collect(["再", "聊", "聊"])
check("无标点结尾-push为空", sents, [])
check("无标点结尾-flush残句", tail, "再聊聊")

# 4) 空 token 要被忽略（ASR/LLM 偶发空片段）
sents, tail = collect(["", "你好", "", "。"])
check("空token被忽略", sents, ["你好。"])
check("空token-无残句", tail, None)

# 5) 长度保险：超长且无标点 → 强制断句（Java 没有，这是我们加的保险）
sents, tail = collect(["一二三四五六七"], soft_max=5)
check("软上限-强制断句", sents, ["一二三四五"])
check("软上限-剩余进flush", tail, "六七")

# 6) ascii 的 ! ? 也能断（鲁棒项）；注意 ascii 句号 . 故意不收，避免 "479.00" 被切断
sents, tail = collect(["ok?", "yes!"])
check("ascii问号叹号断句", sents, ["ok?", "yes!"])
check("ascii标点-无残句", tail, None)
sents, tail = collect(["价格", "479.00", "元"])
check("数字小数点不被切断", sents, [])
check("数字小数点-全进flush", tail, "价格479.00元")

print(f"\n结果：{_passed} passed, {_failed} failed")
sys.exit(1 if _failed else 0)
