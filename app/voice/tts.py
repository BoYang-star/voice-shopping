"""TTS 层：对图透明的"文本 → 音频字节流"接口 + 高频短语缓存。

对齐 Java：
  - synthesize(text) -> 异步音频帧流   ←→ TtsService.synthesize(Flowable<String>) : Flowable<ByteBuffer>
  - 缓存 + [Cost] 命中日志              ←→ CachedTtsPhrases（dict 缓存 + 预热）
  - 音频格式：PCM 16kHz mono 16bit、cosyvoice-v1 / longwan（P3.2 接真时用）

P3.1 先用"桩"后端验证管线时序；P3.2 把 _synthesize_backend 换成真 cosyvoice，
synthesize / 缓存 / prewarm 这些对外接口都不用动（这就是"接口对图透明"的意义）。
"""
import asyncio
import logging
from typing import AsyncIterator, Dict

log = logging.getLogger(__name__)

# 高频短语缓存（对齐 CachedTtsPhrases）：text -> 整段音频字节
_cache: Dict[str, bytes] = {}
_CACHE_MAX = 512   # 简单上限：防止把大量"一次性长句"也缓存进来撑爆内存

# 预热短语（对齐 Java preload 的那几条开场白/过渡语）
_DEFAULT_PHRASES = [
    "好的，稍等。",
    "这就帮你找。",
    "鸡哥给你挑了三款。",
]


# ===================== 后端合成：桩 / 真 cosyvoice 两套，按配置切换 =====================
async def _stub_backend(text: str) -> AsyncIterator[bytes]:
    """桩：假装流式吐 2 帧，内容编码了文本长度，便于离线单测断言。
    settings.tts_stub_delay>0 时每帧前 sleep，用来模拟“合成耗时”以测 barge-in。"""
    from app.config import settings
    delay = settings.tts_stub_delay
    if delay:
        await asyncio.sleep(delay)
    yield b"<audio:%d:" % len(text)
    if delay:
        await asyncio.sleep(delay)
    yield b"stub>"


_SENTINEL = object()   # 队列结束哨兵


async def _dashscope_backend(text: str) -> AsyncIterator[bytes]:
    """真 cosyvoice：SpeechSynthesizer 回调式 → asyncio.Queue 桥接成 async 流。

    对齐 Java TtsService：回调 on_data 收帧、on_complete 收尾、on_error 报错。
    call() 是阻塞的，丢到线程池跑，事件循环这边从队列逐帧 await 出来。
    """
    import dashscope
    from dashscope.audio.tts_v2 import SpeechSynthesizer, ResultCallback, AudioFormat
    from app.config import settings

    dashscope.api_key = settings.dashscope_api_key
    loop = asyncio.get_running_loop()
    q: "asyncio.Queue" = asyncio.Queue()

    class _CB(ResultCallback):
        def on_data(self, data: bytes) -> None:
            if data:
                loop.call_soon_threadsafe(q.put_nowait, data)          # 跨线程安全入队

        def on_complete(self) -> None:
            loop.call_soon_threadsafe(q.put_nowait, _SENTINEL)

        def on_error(self, message) -> None:
            loop.call_soon_threadsafe(q.put_nowait, RuntimeError(f"TTS 合成失败: {message}"))

        def on_open(self) -> None: ...
        def on_close(self) -> None: ...
        def on_event(self, message) -> None: ...

    synth = SpeechSynthesizer(
        model=settings.tts_model,
        voice=settings.tts_voice,
        format=AudioFormat.PCM_16000HZ_MONO_16BIT,
        callback=_CB(),
    )
    fut = loop.run_in_executor(None, synth.call, text)   # 阻塞 call 丢线程池
    try:
        while True:
            item = await q.get()
            if item is _SENTINEL:
                break
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        try:
            await fut                                    # 等 call 线程收尾
        except Exception:
            pass


async def _synthesize_backend(text: str) -> AsyncIterator[bytes]:
    """后端入口：按 settings.tts_backend 选桩或真。其余代码只认这一个函数。"""
    from app.config import settings
    backend = _dashscope_backend if settings.tts_backend == "dashscope" else _stub_backend
    async for frame in backend(text):
        yield frame


async def _synth_full(text: str) -> bytes:
    """把后端的流式帧攒成整段字节（缓存里存整段）。"""
    buf = bytearray()
    async for frame in _synthesize_backend(text):
        buf += frame
    return bytes(buf)


# ============================ 对外接口 ============================
async def synthesize(text: str) -> AsyncIterator[bytes]:
    """文本 → 音频帧流。命中缓存则一次性吐整段；否则走后端逐帧吐 + read-through 回填。"""
    if not text:
        return

    hit = _cache.get(text)
    if hit is not None:
        # 对齐 Java：[Cost] TTS 命中缓存
        log.info("[Cost] TTS 命中缓存 text=%s bytes=%d", text, len(hit))
        yield hit
        return

    buf = bytearray()
    async for frame in _synthesize_backend(text):
        buf += frame
        yield frame                      # 边合成边吐，保证逐句低延迟

    # read-through 回填：满足方案"第二次命中"。
    # （Java 是纯预热、不回填；想对齐 Java 删掉下面这两行即可）
    if len(_cache) < _CACHE_MAX:
        _cache[text] = bytes(buf)


async def prewarm(phrases=None) -> None:
    """启动时预热高频短语（对齐 CachedTtsPhrases.preload）。"""
    for p in (phrases or _DEFAULT_PHRASES):
        _cache[p] = await _synth_full(p)
    log.info("[Cost] TTS 短语缓存预热完成，共 %d 条", len(_cache))


def cache_size() -> int:
    return len(_cache)
