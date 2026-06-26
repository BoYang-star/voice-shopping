from typing import List, Optional


class SentenceAggregator:
    """逐 token 流 → 完整句子。对齐 Java 版 voice/SentenceAggregator。

    用法（在传输层消费 emotion 节点 token 流时）::

        agg = SentenceAggregator()
        async for token in token_stream:          # LLM 吐的 token delta
            for sentence in agg.push(token):       # 攒满一句就拿到
                send_caption(sentence)             # 发字幕
                await tts(sentence)                # 逐句 TTS
        tail = agg.flush()                         # 收尾：最后一句常常没标点
        if tail:
            send_caption(tail)
            await tts(tail)

    与 Java 版的对齐与差异：
      - 断句标点：Java 用 ``。！？，``（**带逗号**）。这里默认沿用并补了
        ``；…!?`` 做鲁棒（LLM 偶尔吐这些）。想换成"不带逗号"的平滑版，把
        ``，`` 从 ``_ENDINGS`` 删掉即可。
      - 切分粒度：Java 是"切到缓冲区里最后一个标点为止、整段一次吐"；这里改成
        **每遇到一个标点就吐出一个完整句**（粒度更细、更利于 TTS 缓存和降低首音频延迟）。
      - ``soft_max``：Java **没有**长度上限。这里加了个保险——一长串没有任何标点时
        强制断句，防止把首音频一直憋住。默认设得较大，正常流量不会触发。
    """

    # Java 原版只有 。！？， —— ；…!? 是补充的鲁棒项
    _ENDINGS = set("。！？，；…!?")

    def __init__(self, soft_max: int = 60):
        self._buf: List[str] = []     # 还没凑成一句的残余字符
        self._soft_max = soft_max     # 0 表示关闭长度保险

    def push(self, token: str) -> List[str]:
        """喂入一个 token（可能是多字），返回这一推里凑出的完整句（可能 0~多句）。"""
        if not token:
            return []
        ready: List[str] = []
        for ch in token:
            self._buf.append(ch)
            if ch in self._ENDINGS:
                # 命中句末标点 → 当前缓冲就是一句完整的话
                ready.append("".join(self._buf))
                self._buf.clear()
            elif self._soft_max and len(self._buf) >= self._soft_max:
                # 长度保险：超长且一直没标点 → 强制断，避免憋住下游 TTS
                ready.append("".join(self._buf))
                self._buf.clear()
        return ready

    def flush(self) -> Optional[str]:
        """流结束时调用，吐出缓冲里剩下的残句（常是没标点的结尾），没有则返回 None。"""
        if self._buf:
            tail = "".join(self._buf)
            self._buf.clear()
            return tail
        return None
