"""真语音输入端到端测试（模块B）。把一个 WAV 的 PCM 帧逐帧发给 /ws/voice，
看 ASR 识别 → 推荐 → 逐句字幕/音频 整条闭环。

前置：
  1) .env 设 asr_backend=dashscope（真识别）。想顺便听真音色再设 tts_backend=dashscope。
  2) 起服务：uvicorn app.main:app --reload
  3) 准备一个 **16k / 单声道 / 16bit** 的 WAV。最省事：先 `python scripts/test_tts.py --real`
     生成 out_tts_test.wav（cosyvoice 念的"推荐跑鞋…"），直接拿它当输入做 TTS→ASR 回环。

用法：
  python scripts/test_ws_voice.py --wav scripts/out_tts_test.wav
  python scripts/test_ws_voice.py --wav xx.wav --merchant 1 --token <登录token>
"""
import argparse
import asyncio
import json
import os
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import websockets


def _load_pcm(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f"需要 16k/单声道/16bit 的 WAV，当前={w.getframerate()}Hz "
                             f"{w.getnchannels()}ch {w.getsampwidth()*8}bit")
        return w.readframes(w.getnframes())


async def run(wav: str, merchant=None, token=None):
    pcm = _load_pcm(wav)
    pcm += b"\x00" * 9600           # 末尾仅补 ~0.3s（把最后一块音频送出）；断句改靠服务端静音超时兜底
    uri = "ws://localhost:8000/ws/voice?session_id=voice-test-1"
    if merchant:
        uri += f"&merchant_id={merchant}"
    if token:
        uri += f"&token={token}"
    print(f"===== 发送 {wav}（{len(pcm)} bytes PCM）到 {uri} =====")

    async with websockets.connect(uri, max_size=None) as ws:
        async def sender():
            chunk = 3200            # 100ms @ 16k/16bit，模拟实时说话节奏
            for i in range(0, len(pcm), chunk):
                await ws.send(pcm[i:i + chunk])
                await asyncio.sleep(0.1)
            print("  [音频发送完毕，等待识别断句…]")

        async def receiver():
            async for msg in ws:
                if isinstance(msg, (bytes, bytearray)):
                    print(f"  [音频] {len(msg)} bytes")
                    continue
                evt = json.loads(msg)
                t = evt.get("type")
                if t == "asr_partial":
                    print("  [识别中]", evt["text"])
                elif t == "asr_final":
                    print("  [识别整句]", evt["text"])
                elif t == "recommendation":
                    print("  [商品卡]", [p.get("name") for p in evt.get("items", [])])
                elif t == "caption":
                    print("  [字幕]", evt["text"])
                elif t == "end":
                    print("  [本轮结束]")
                    return
                elif t == "error":
                    print("  [错误]", evt.get("detail"))
                    return

        try:
            await asyncio.wait_for(asyncio.gather(sender(), receiver()), timeout=90)
        except asyncio.TimeoutError:
            print("\n  [超时] 25s 内没收到识别结果/结束。去看**服务端(uvicorn)终端**的 [asr] 日志：")
            print("    · 有没有『[asr] 识别器已启动』？没有 → start() 没成（看有无报错/key）")
            print("    · 有没有『[asr] 识别错误: …』？有 → 贴出来（多半是鉴权/模型名/格式）")
            print("    · 只有 partial 没 FINAL → VAD 没断句，加长尾部静音或检查音频是否真 16k 单声道")
            print("    · 啥都没有 → 音频帧没进识别器（send_audio_frame 异常）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=os.path.join(os.path.dirname(__file__), "out_tts_test.wav"))
    ap.add_argument("--merchant", type=int, default=None)
    ap.add_argument("--token", default=None)
    args = ap.parse_args()
    asyncio.run(run(args.wav, args.merchant, args.token))
