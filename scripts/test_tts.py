"""TTS 层离线单测（桩，不连网络）。
运行： python scripts/test_tts.py
P3.2 接真 cosyvoice 后，本文件会再加一个"合成 → 存盘 → 可播放"的真实用例。
"""
import sys
import os
import asyncio
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(message)s")  # 让 [Cost] 命中日志可见

from app.voice import tts

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}")


async def collect(text):
    return b"".join([f async for f in tts.synthesize(text)])


async def main():
    # 用计数器包住后端，数它被真正调用了几次（命中缓存就不该再调）
    calls = {"n": 0}
    orig_backend = tts._synthesize_backend

    async def counting_backend(text):
        calls["n"] += 1
        async for f in orig_backend(text):
            yield f

    tts._synthesize_backend = counting_backend

    # ① 未缓存 → 走桩后端，拿到字节
    out1 = await collect("好")
    check("未缓存-拿到桩字节", out1.startswith(b"<audio:") and len(out1) > 0)
    check("未缓存-后端被调用1次", calls["n"] == 1)

    # ② 第二次同文本 → 命中缓存（read-through 回填），后端不再被调
    out2 = await collect("好")
    check("第二次-命中缓存内容一致", out2 == out1)
    check("第二次-后端未被再调用", calls["n"] == 1)

    # ③ prewarm 预热 → 预热短语直接在缓存里
    await tts.prewarm(["好的，稍等。"])
    check("prewarm-短语已入缓存", "好的，稍等。" in tts._cache)
    before = calls["n"]
    out3 = await collect("好的，稍等。")
    check("prewarm-命中不走后端", calls["n"] == before and len(out3) > 0)

    # ④ 空文本 → 不产生任何帧
    out4 = await collect("")
    check("空文本-无音频帧", out4 == b"")

    print(f"\n结果：{_passed} passed, {_failed} failed")
    return 1 if _failed else 0


async def real_main():
    """真合成（联网，消耗 DashScope 额度）：合成一句 → 存成可播放的 WAV。"""
    import wave
    from app.config import settings

    settings.tts_backend = "dashscope"          # 切到真后端
    text = "好，鸡哥给你挑了三款，你看看更喜欢哪一款？"
    out = os.path.join(os.path.dirname(__file__), "out_tts_test.wav")

    pcm = bytearray()
    async for frame in tts.synthesize(text):
        pcm += frame

    # PCM 16k/mono/16bit 加 WAV 头 → 双击即可播放
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)        # 16bit = 2 字节
        w.setframerate(16000)
        w.writeframes(bytes(pcm))

    print(f"[真合成] 文本: {text}")
    print(f"[真合成] PCM 字节数: {len(pcm)}  ->  已写入 {out}")
    print("用系统播放器打开该 WAV 验证音色（longwan 温柔女声）。")
    return 0 if pcm else 1


if __name__ == "__main__":
    if "--real" in sys.argv:
        sys.exit(asyncio.run(real_main()))      # python scripts/test_tts.py --real
    sys.exit(asyncio.run(main()))               # 默认：离线桩测试
