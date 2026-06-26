"""WebSocket 端到端测试客户端。
前置：先起服务  ->  uvicorn app.main:app --reload
  - 默认 tts_backend=stub：音频帧是“桩字节”，只验证【顺序】，不花 TTS 钱
  - 想听真音色：.env 里设 tts_backend=dashscope 再起服务

用法：
  python scripts/test_ws.py            # 正常一轮：验证 卡片→字幕1→音频1→字幕2→音频2…
  python scripts/test_ws.py --save     # 正常一轮，并把收到的音频帧落盘成 out_ws.wav
  python scripts/test_ws.py --abort    # 中途断开：验证服务端“断开即停”
"""
import sys
import os
import asyncio
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import websockets

URI = "ws://localhost:8000/ws/voice?session_id=ws-test-1"
UTTERANCE = "推荐一双跑鞋，水泥路，预算1500"


async def normal(save=False):
    print(f"\n===== 正常一轮：{UTTERANCE} =====")
    audio = bytearray()
    async with websockets.connect(URI) as ws:
        await ws.send(UTTERANCE)
        async for msg in ws:
            if isinstance(msg, (bytes, bytearray)):
                audio += msg
                print(f"  [音频] {len(msg)} bytes")
            else:
                evt = json.loads(msg)
                t = evt.get("type")
                if t == "recommendation":
                    print("  [商品卡]", [p.get("name") for p in evt.get("items", [])])
                elif t == "caption":
                    print("  [字幕]", evt["text"])
                elif t == "end":
                    print("  [结束]")
                    break
                elif t == "error":
                    print("  [错误]", evt.get("detail"))
                    break

    if save and audio:
        import wave
        out = os.path.join(os.path.dirname(__file__), "out_ws.wav")
        with wave.open(out, "wb") as w:    # PCM 16k/mono/16bit 加 WAV 头
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(bytes(audio))
        print(f"  已落盘 {len(audio)} 字节 -> {out}")
        print("  （仅当 tts_backend=dashscope 时是可播放的真音频；stub 下是占位字节）")


async def abort(read_n=3):
    print(f"\n===== 中途断开测试：读 {read_n} 帧后主动断开 =====")
    ws = await websockets.connect(URI)
    await ws.send(UTTERANCE)
    got = 0
    async for msg in ws:
        kind = "音频" if isinstance(msg, (bytes, bytearray)) else "文本"
        got += 1
        print(f"  收到第 {got} 帧（{kind}）")
        if got >= read_n:
            break
    await ws.close()        # 模拟客户端中途离开
    print("  已主动断开 —— 去看服务端终端是否打印：")
    print('  「[WS] 客户端中途断开，已取消合成并停止发送 …」')


if __name__ == "__main__":
    if "--abort" in sys.argv:
        asyncio.run(abort())
    else:
        asyncio.run(normal(save="--save" in sys.argv))
