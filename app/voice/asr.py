"""ASR 层：流式"音频帧 → 文本"会话。对齐 TTS 的"回调→asyncio.Queue 桥接"模式（见 tts.py）。

范围：补全"语音进"（之前只有文字进、语音出）。客户端把 PCM 16k 单声道 16bit 的音频帧
（binary）逐帧发来，DashScope ``paraformer-realtime-v2`` 流式识别，句末给整句（``asr_final``），
句中给中间结果（``asr_partial``）。

断句（回合边界）两条路，**取先到的**：
  1) 模型 VAD：识别器自己检测到句末 → sentence_end（真麦克风有自然停顿时最快）。
  2) **服务端静音超时兜底**：某帧之后 ``asr_flush_silence_ms`` 没有新音频帧 → 主动 ``stop()``
     把当前整句 flush 出来，再 ``start()`` 一个新识别器接下一句。这条不依赖客户端补结尾静音、
     也不依赖模型 VAD 是否给力——文件回灌、VAD 抽风都能稳稳断句。

设计：阻塞的 SDK 调用丢线程池；回调用 ``call_soon_threadsafe`` 把结果塞进事件循环的队列；
``inject_final(text)`` 让文字路复用同一出口（兼容旧文本客户端）。
"""
import asyncio
import contextlib
import logging
import time
from typing import AsyncIterator

log = logging.getLogger(__name__)

_END = object()          # events() 结束哨兵
_STUB_EOU = b"<eou>"     # stub 后端的"本句说完"标记帧，仅离线测试用


class AsrSession:
    """一条 WS 连接对应一个 ASR 会话。线程安全地把识别结果汇到一个 asyncio.Queue。"""

    def __init__(self, backend: str):
        self._backend = backend
        self._q: "asyncio.Queue" = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self._closed = False
        self._rec = None                 # dashscope Recognition 实例
        self._stub_buf = bytearray()     # stub 累积文本
        # 静音超时 flush（仅 dashscope）
        self._rec_lock = asyncio.Lock()  # 串行化 feed 与 flush-restart，防喂到正在重启的识别器
        self._last_frame = 0.0           # 最后一帧的时刻（monotonic）
        self._dirty = False              # 有未 finalize 的语音（喂过帧、还没断句）
        self._watchdog = None            # 看门狗 task

    # ---------------- 对外 ----------------
    async def feed(self, frame: bytes) -> None:
        if self._closed or not frame:
            return
        if self._backend == "dashscope":
            await self._feed_dashscope(frame)
        else:
            self._feed_stub(frame)

    def inject_final(self, text: str) -> None:
        """文字路复用：把一段文本当作"识别出的一整句"直接入队。"""
        text = (text or "").strip()
        if text and not self._closed:
            self._q.put_nowait({"type": "asr_final", "text": text})

    async def events(self) -> AsyncIterator[dict]:
        while True:
            item = await self._q.get()
            if item is _END:
                return
            yield item

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._watchdog is not None:
            self._watchdog.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watchdog
        if self._rec is not None:
            try:
                await self._loop.run_in_executor(None, self._rec.stop)
            except Exception as e:
                log.warning("[asr] 识别器 stop 异常：%s", e)
        self._q.put_nowait(_END)

    # ---------------- stub 后端（离线） ----------------
    def _feed_stub(self, frame: bytes) -> None:
        if frame == _STUB_EOU:
            text = self._stub_buf.decode("utf-8", "ignore").strip()
            self._stub_buf.clear()
            if text:
                self._q.put_nowait({"type": "asr_final", "text": text})
            return
        self._stub_buf += frame
        partial = self._stub_buf.decode("utf-8", "ignore").strip()
        if partial:
            self._q.put_nowait({"type": "asr_partial", "text": partial})

    # ---------------- dashscope 后端（真识别） ----------------
    def _build_recognizer(self):
        import dashscope
        from dashscope.audio.asr import Recognition, RecognitionCallback, RecognitionResult
        from app.config import settings

        dashscope.api_key = settings.dashscope_api_key
        loop, q, session = self._loop, self._q, self

        class _CB(RecognitionCallback):
            def on_event(self, result: "RecognitionResult") -> None:
                try:
                    sentence = result.get_sentence()
                    if isinstance(sentence, list):
                        sentence = sentence[-1] if sentence else {}
                    text = (sentence or {}).get("text", "") if isinstance(sentence, dict) else ""
                    if not text:
                        return
                    try:
                        is_end = RecognitionResult.is_sentence_end(sentence)
                    except Exception:
                        is_end = bool(isinstance(sentence, dict) and sentence.get("sentence_end"))
                    if is_end:
                        session._dirty = False        # 已断句 → 看门狗不必再 flush（GIL 下置布尔安全）
                    print(f"[asr] {'FINAL' if is_end else 'partial'}: {text}")
                    loop.call_soon_threadsafe(
                        q.put_nowait,
                        {"type": "asr_final" if is_end else "asr_partial", "text": text})
                except Exception as e:
                    print(f"[asr] on_event 解析异常：{type(e).__name__}: {e}")

            def on_error(self, result) -> None:
                print(f"[asr] 识别错误：{getattr(result, 'message', result)}")

            def on_open(self) -> None:
                print("[asr] 识别连接已建立")

            def on_complete(self) -> None:
                print("[asr] 识别完成(on_complete)")

            def on_close(self) -> None:
                print("[asr] 识别连接已关闭")

        return Recognition(
            model=settings.asr_model,
            format=settings.asr_format,
            sample_rate=settings.asr_sample_rate,
            callback=_CB(),
        )

    async def _ensure_dashscope(self) -> None:
        if self._rec is not None:
            return
        from app.config import settings
        self._rec = self._build_recognizer()
        await self._loop.run_in_executor(None, self._rec.start)
        print(f"[asr] 识别器已启动 model={settings.asr_model} sr={settings.asr_sample_rate}")
        if self._watchdog is None:       # 看门狗只起一次，整个会话共用
            self._watchdog = asyncio.create_task(self._silence_watchdog())

    async def _feed_dashscope(self, frame: bytes) -> None:
        async with self._rec_lock:
            await self._ensure_dashscope()
            await self._loop.run_in_executor(None, self._rec.send_audio_frame, frame)
            self._last_frame = time.monotonic()
            self._dirty = True

    async def _silence_watchdog(self) -> None:
        """每 0.2s 看一次：有未断句的语音、且最后一帧已过 flush 阈值 → 主动断句。"""
        from app.config import settings
        thresh = max(0.2, settings.asr_flush_silence_ms / 1000.0)
        try:
            while not self._closed:
                await asyncio.sleep(0.2)
                if self._dirty and (time.monotonic() - self._last_frame) >= thresh:
                    await self._flush_restart()
        except asyncio.CancelledError:
            pass

    async def _flush_restart(self) -> None:
        """stop() 把当前整句 flush（回调出 FINAL）→ 起新识别器接下一句。"""
        async with self._rec_lock:
            if not self._dirty or self._closed or self._rec is None:
                return
            print("[asr] 静音超时，主动 flush 当前整句")
            self._dirty = False
            old, self._rec = self._rec, None     # 懒启动：置空，下一帧音频来了再起新识别器
            try:
                await self._loop.run_in_executor(None, old.stop)   # flush → 回调出 FINAL
            except Exception as e:
                print(f"[asr] flush stop 异常：{type(e).__name__}: {e}")


def new_session() -> AsrSession:
    from app.config import settings
    return AsrSession(settings.asr_backend)
