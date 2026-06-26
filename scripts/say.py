"""把一句话用 cosyvoice 合成成 16k/单声道/16bit 的 WAV，给 test_ws_voice.py 当"语音输入"。
这样能造一段**真·购物需求**音频，跑完整的"语音说需求 → 识别 → 商品卡 → 逐句导购"闭环。

前置：.env 有可用 dashscope_api_key（本脚本强制走真合成，与 tts_backend 配置无关）。

用法：
  python scripts/say.py "推荐一双跑鞋，预算500" scripts/query.wav
  python scripts/say.py                       # 默认句子 + 默认输出 scripts/query.wav
然后：
  python scripts/test_ws_voice.py --wav scripts/query.wav --merchant 1
"""
import asyncio
import os
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
settings.tts_backend = "dashscope"          # 强制真合成（否则桩字节没法识别）

from app.voice import tts


async def main(text: str, out: str) -> None:
    buf = bytearray()
    async for frame in tts.synthesize(text):
        buf += frame
    if not buf:
        raise SystemExit("合成结果为空：检查 dashscope_api_key / 网络")
    with wave.open(out, "wb") as w:          # 加 WAV 头：PCM 16k/mono/16bit
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(buf))
    print(f"已合成 {len(buf)} bytes -> {out}\n下一步：python scripts/test_ws_voice.py --wav {out} --merchant 1")


if __name__ == "__main__":
    text = sys.argv[1] if len(sys.argv) > 1 else "推荐一双跑鞋，预算500"
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "query.wav")
    asyncio.run(main(text, out))
