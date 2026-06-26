# Phase D 实施计划 —— ASR 语音输入：补全"真语音进"

> 目标：把当前"文字进、语音出"补全为 **"语音进、语音出"** 的双向闭环。
> 用户对着麦克风说话 → 实时识别（ASR）→ 走原有 LangGraph 图 → 逐句 TTS 语音回。
> 直接动机：现状 `/ws/voice` 收的是 text，ASR 是 RESUME_PROJECT.md 里点名的"最后一块闭环缺口"。
> 完成后达到里程碑 **M-ASR（真正的语音双工 demo，可录屏）**。

> 选型：**DashScope paraformer-realtime**（与现有 cosyvoice TTS 同厂、同回调模式，代码对称、最省事）。
> 执行顺序：**E（隔离）→ D（本阶段）→ F → G**。ASR 上线后自动继承 E 的租户隔离。

---

## 0. 范围决策（先对齐，避免做歪）

| 做 | 不做（本阶段） | 理由 |
|---|---|---|
| 流式 ASR（partial/final）+ WS 收音频帧 + 语音打断升级 | 自训声学模型 / 离线 whisper | 用成熟云 ASR，聚焦"管线时序"这个有含量的点 |
| 复用现有图与 TTS 管线 | 改图结构 | ASR 只是在图**之前**加一段"音频→文本"，图本身零改动 |
| endpointing 用 ASR 自带 sentence_end | 自己写 VAD | 够用且省事；自研 VAD 是另一条线 |

> 一句话：**ASR 与 TTS 完全对称——回调收结果 → asyncio.Queue 桥接成 async 流；图的入口从"文本"变成"ASR 的 final 文本"。**

---

## D1. ASR 后端（对称复刻 tts.py 的回调式 → async 流）

### 设计
- 新建 `app/voice/asr.py`，结构镜像 `app/voice/tts.py::_dashscope_backend`：
  - `Recognition`（paraformer-realtime）回调 `on_event` 收识别结果；
  - `loop.call_soon_threadsafe(q.put_nowait, ...)` 跨线程入队；
  - 对外暴露 `async def transcribe(audio_frames: AsyncIterator[bytes]) -> AsyncIterator[dict]`，
    吐 `{"text", "is_final"}`：partial 持续刷新、final 为一句断好的话。
- 音频格式与前端对齐：PCM 16k mono 16bit（和 TTS 一致，前端一套采样率）。
- **桩后端**：`asr_backend=stub` 时把收到的字节解码成预设文本（离线可测时序，不耗额度）。和 TTS 的 stub/dashscope 切换同构。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/voice/asr.py`（新增） | `transcribe()` + dashscope/stub 两后端，按 `settings.asr_backend` 切 |
| `app/config.py` | 加 `asr_model=paraformer-realtime-v2`、`asr_backend=stub` |
| `requirements.txt` | dashscope 已在；确认版本含 `audio.asr` |

### 验收
- `scripts/test_asr.py`：喂一段 wav 帧流 → partial 文本递增 → 收到 final（需 key）；stub 离线验时序。

---

## D2. WS 协议升级：收音频帧、回字幕+音频（对齐双工）

### 现状 & 缺口
- `app/main.py::ws_voice` 只 `receive_text()`。要同时支持二进制音频。

### 设计
- WS 循环改为 `receive()`，分流：
  - **二进制帧** → 喂给当轮 ASR 的音频队列；
  - **文本**（`{"utterance":...}` 或控制信令如 `{"event":"end_of_speech"}`）→ 兼容旧测试 / 显式收尾。
- ASR 出 `is_final` → 用该文本触发一轮 `stream_turn`（图执行 + 逐句 TTS），逻辑复用现有 `_produce_turn`。
- 新增事件下发 `{"type":"transcript","text","is_final"}`，前端可显示实时识别字幕（用户说的话）。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/main.py` | `ws_voice` 改 `receive()` 分流音频/文本；ASR final → 触发图 |
| `app/voice/stream.py` | 事件类型补 `transcript`（可选，前端友好） |

### 验收
- `scripts/test_ws.py --audio in.wav`：发音频帧 → 收 transcript → 收商品卡 → 收逐句字幕+音频。

---

## D3. 语音打断（barge-in 升级：用户重新开口即停）

### 现状 & 缺口
- 现状 barge-in = "客户端断开即停"（`_run_turn` 的 producer/watcher 并发）。生产级 barge-in 是 **TTS 播放中用户开口 → 立刻停当前播报、转去识别新话**。

### 设计
- 扩展 `_run_turn`：watcher 不只盯"断开"，也盯 **ASR 检测到新语音活动**（收到非静音音频帧 / partial 文本）→ 取消当前 producer（停 TTS 合成与发送）→ 开新一轮。
- 复用你已有的"FIRST_COMPLETED + 取消 pending"结构，几乎零新概念。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/main.py` | watcher 增加"检测到新开口"分支，触发取消当前轮 |

### 验收
- 播报中持续发音频帧（模拟用户插话）→ 当前 TTS 立即停、服务端打印"barge-in 触发"。

---

## 执行顺序（小步交付）

| 步 | 内容 | 验证 |
|---|---|---|
| D1 | ASR 后端 + 桩 | test_asr：partial 递增 + final |
| D2 | WS 收音频 + 触发图 | test_ws --audio 端到端 |
| D3 | 语音打断升级 | 插话即停 |
| D-fin | README 加"语音输入/双工"小节 + 录屏 | 自查 |

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| ASR 新增延迟拉长首音频 | 见 Phase F：partial 触发投机检索、首句走缓存话术 |
| 网络/麦克风噪声导致误识别 | final 才触发图；置信度低的 partial 不触发 |
| paraformer 中文断句粒度与意图边界不一致 | 以 sentence_end 为准；过长无 end 兜底超时收尾 |
| stub 后端测不到真实时序 | stub 仅验管线连通；真时序用 dashscope + 真 wav |

---

## 完成 Phase D 后的项目状态
- 语音双工闭环：说话 → 实时识别 → 推荐 → 语音回 → 可插话打断。
- 面试故事：**"ASR 和我已有的 cosyvoice TTS 完全对称——都是回调式 SDK，用 asyncio.Queue 把回调桥接成 async 流。WS 改成收音频帧、ASR 出 final 才触发图；barge-in 从'断开即停'升级成'开口即停'，复用了原来 producer/watcher 的并发取消结构。"** 达到 M-ASR。
