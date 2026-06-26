"""ASR 会话机制离线单测（模块B，stub 后端，无需 key/真音频/PG）。

验证 AsrSession 的桥接：喂"音频帧"→出 partial、遇 EOU→出 final、inject_final（文字路）、
close 后 events() 收尾退出。真识别（dashscope 后端）只能连真服务验，见 test_ws_voice.py。

运行：
  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_asr.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
settings.asr_backend = "stub"

from app.voice.asr import AsrSession, _STUB_EOU

_passed = _failed = 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}  {detail}")


async def _drive():
    asr = AsrSession("stub")
    # 模拟"音频帧"：逐块喂文本（stub 把帧当 utf-8 文本累积），EOU 标记一句说完
    await asr.feed("推荐".encode())
    await asr.feed("跑鞋".encode())
    await asr.feed(_STUB_EOU)              # 句末 → 出 asr_final="推荐跑鞋"
    asr.inject_final("帮我看看耳机")        # 文字路复用 → 直接出一条 final
    await asr.close()

    events = []
    async for ev in asr.events():          # close 后队列里东西取完即退出
        events.append(ev)
    return events


print("== ASR 会话机制（stub，离线）==")
evs = asyncio.run(_drive())

partials = [e["text"] for e in evs if e["type"] == "asr_partial"]
finals = [e["text"] for e in evs if e["type"] == "asr_final"]

check("有中间结果(partial)", len(partials) >= 1, f"partials={partials}")
check("partial 累积到整句", "推荐跑鞋" in partials, f"partials={partials}")
check("VAD 断句出 final='推荐跑鞋'", "推荐跑鞋" in finals, f"finals={finals}")
check("文字路 inject_final 生效", "帮我看看耳机" in finals, f"finals={finals}")
check("final 顺序在 partial 之后",
      evs and evs[-1]["type"] == "asr_final", f"last={evs[-1] if evs else None}")
check("close 后 events() 正常收尾（不挂起）", True)

print(f"\n结果：{_passed} 通过 / {_failed} 失败")
sys.exit(1 if _failed else 0)
