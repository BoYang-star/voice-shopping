# 语音导购 Agent（Python + LangGraph）

把 Java 版 `jc-voice-shopping` 的 **Agent 编排核心**用 Python + LangGraph 重构的版本，
对比"手写状态机调度"与"图编排"两种范式。聚焦最有含量的部分：
**确定性路由 + 有界工具调用、多智能体点评团、RAG 召回重排、短期记忆、
`token → 攒句 → 逐句 TTS` 实时流式**。

> 范围：**文字进、语音出**。语音输入（ASR）未移植；后端管线（鉴权 / JPA / 多租户 / 订单）
> 不在本核心版内。向量库与 `product` 表**复用 Java 版同一个 PostgreSQL**，免数据迁移。

---

## 架构总览

```
        ┌──────────────────────────── LangGraph 图（app/graph）────────────────────────────┐
 WS /ws/voice                                                                                
──utterance─► load_profile ─► intent ─route─► recommend ─► perspective ─► emotion ─► finalize ─► END
              │(读长期画像)       │(轻量模型)    │(有界工具调用) │(多智能体点评团) │(主模型/流式)
              │   │              ├─► clarify ──────────────────────────────────────► finalize
              │   │              ├─► order（选款→预览→确认，真写 order_record）────► finalize
              │   │              ├─► chitchat ─────────────────────────────────────► finalize
              │   │              └─► reject ───────────────────────────────────────► finalize
              │   └─►(有 pending 订单时短路，跳过 intent)──────────► order
        └─────────────────────────────────────────────────────────────────────────────────┘
   · route = 确定性 switch(intent)（不是 LLM 决策路由）
   · recommend = 单步工具调用：模型选 search_products / compare_with_last，节点执行+降级兜底
   · perspective = 三视角顺序点评团（默认关，perspective_enabled=true 开），digest 喂给 emotion
   · order = 确定性状态机：指代消解（"第二款"）→ 预览 → 确认/取消，下单真写库 + 触发画像回流
                                       │ astream(["updates","messages"])
                                       ▼
       app/voice/stream.py  stream_turn()            ← 传输无关的事件流（HTTP/WS 复用）
         · recommend 的 products → {"type":"recommendation"}（先出）
         · emotion 的 token → SentenceAggregator 攒句 → {"type":"caption"}
         · 非推荐分支：读 state.reply 整段攒句兜底
                                       │ caption 事件
                                       ▼
       app/main.py  /ws/voice          ← 逐句【串行】下发
         caption → send_json ;  tts.synthesize(句) 逐帧 → send_bytes
         客户端断开 → 取消 producer → 停止合成（barge-in 基础版）
```

| 模块 | 文件 | 对齐 Java |
|---|---|---|
| 图与条件路由（确定性 switch） | `app/graph/{builder,router,state}.py` | `OrchestratorService` 的 `switch(intent)` |
| 意图 + 兜底矫正 | `app/nodes/intent.py` | `IntentService` + `reviseIntentByContext` |
| **有界工具调用**（推荐/对比） | `app/agents/recommend_agent.py` + `app/tools/catalog.py` | `RecommendAgentBuilder`（AgentScope ReActAgent）+ `handleRecommendation/handleCompare` |
| **多智能体点评团** | `app/agents/perspective.py` | `PerspectiveHubService` + `MsgHub` |
| **成交闭环**（指代消解+预览+下单） | `app/order_service.py` + `app/nodes/order.py` | `OrderReferenceResolver` + `OrderService` + `handleOrderConfirm` |
| 澄清 / 情感 / 闲聊·拒绝 | `app/nodes/*.py` | 各 Agent |
| **混合检索**（向量 + BM25 + RRF）+ 画像重排 | `app/retrieval/{vector_search,bm25,reranker}.py` | `RecommendCandidatesService` / `ProfileReranker` |
| 攒句器 | `app/voice/aggregator.py` | `voice/SentenceAggregator` |
| TTS（桩/真 + 缓存） | `app/voice/tts.py` | `TtsService` + `CachedTtsPhrases` |
| 事件流编排 | `app/voice/stream.py` | `OrchestratorService.streamHandle` |
| WebSocket 端点 | `app/main.py` | `VoiceWebSocketHandler` |
| 会话短期记忆（**持久化**） | `app/memory/checkpoint.py`（LangGraph `PostgresSaver`，按 `thread_id` 落 PG，进程重启可续上） | Redis 短期记忆 |

---

## 快速开始

```bash
# 1) 依赖
pip install -r requirements.txt

# 2) 配置：复制并填入真实值（dashscope key、PG 连接）
cp .env.example .env

# 3) 起服务
uvicorn app.main:app --reload
```

### 验证（另开终端）

```bash
# 离线单测（不联网）
python scripts/test_aggregator.py        # 攒句器，14 条
python scripts/test_tts.py               # TTS 桩 + 缓存，7 条
python scripts/test_recommend_agent.py   # 有界工具调用节点：单步/注入上轮/降级，6 条
python scripts/test_perspective.py       # 多智能体点评团：关闭/降级/顺序讨论，8 条

# 工具调用排雷（需 key，不需 PG）
python scripts/test_tools.py             # 验证 DashScope function-calling 触发，5 条

# 端到端（需 .env 的 key + PG）
python scripts/test_stream.py         # HTTP 流式：商品卡先出 + 逐句字幕 + 到达耗时
python scripts/test_compare.py        # 两轮对话：第2轮"便宜点"走 compare，价格更低且不重复
python scripts/demo_perspective.py    # 开启点评团跑一轮，打印三视角 digest + 融合后话术
python scripts/test_ws.py             # WS：卡片→字幕1→音频1→字幕2→音频2…
python scripts/test_ws.py --save      # 同上，并把音频落盘 out_ws.wav
python scripts/test_ws.py --abort     # 中途断开，验证服务端“断开即停”

# 真音色（消耗少量额度）
python scripts/test_tts.py --real     # 合成一句存成 out_tts_test.wav
```

> **听真语音**：`.env` 设 `tts_backend=dashscope` 再起服务；WS 的 `[音频]` 会变成真 PCM 帧。
> **测 barge-in**：`.env` 设 `tts_stub_delay=0.2`（桩模拟合成耗时），再跑 `--abort`。
> 改 `.env` 后 `--reload` **不会**自动生效，需手动重启 uvicorn。

---

## 评估（本地，`eval/`）

两套标注集，自写 LLM-judge 打分（纯本地，不依赖 LangSmith）：
- **easy set**（29 条，清晰用例）：`python eval/run_eval.py`
- **hard set**（20 条，对抗/边界：错别字、口语、混合意图、反话、临界槽位、伪装越权）：`python eval/run_eval.py --hard`

| 指标 | easy | hard |
|---|---|---|
| 意图准确率 | **100%**（29/29） | **95%**（19/20） |
| 澄清 精确率 / 召回率 | 100% / 100% | 83% / 100% |
| 召回相关性（LLM-judge） | 0.61 | 0.58 |

> 样本量小（29 / 20），数字是**方向性指标**而非泛化保证。

### 评估驱动迭代（两次真实案例）

1. **easy 抓出 COMPARE bug**：首轮 PRODUCT_COMPARE 1/5、整体 86.2%。"判错明细"定位到 `intent.py`
   "矫正2"把缺槽位的 COMPARE 误降级成 CLARIFY（对比意图本就靠上一轮上下文）。摘掉后 → **COMPARE 5/5、整体 100%**。
2. **hard 抓出否定/伪品类**：hard 首轮 80%，失败集中在否定句（"不买了"判成下单）和伪品类（"礼物"当品类直接推荐）。
   加两条**通用** prompt 规则（否定不归下单、无真实品类必澄清）后 → **80% → 95%，且 easy 不回归（仍 100%）**。

### 诚实记录（已知边界，未"刷分"）

- **h12 `能不能便宜点啊老板`**：讨价还价 vs 价格对比的标签本就模糊，**故意保留为唯一未过项**，不假装满分。
- **检索做过三轮优化，但 eval 只从 0.61→0.67**：① 类目归一化（`运动手表`→`手表`，软过滤，救回零结果）；
  ② 用真实余弦分替掉"排名假分"；③ **向量 + BM25 + RRF 混合检索**（`app/retrieval/`，三级降级 dense→BM25→trgm→空）。
  **数字涨幅有限是诚实的、可解释的**：评测集是"需求描述"类 query，**没覆盖 BM25 擅长的型号/品牌精确匹配**
  （那条在 `demo_bm25.py` 里看得见），加上 30 件 demo 库有数据天花板。
  教训：**指标必须测到能力点上**——这是评估比"刷分"更深的一课。
- 评测中也**校正过自己的标签**（h17 吐槽其实该归 OUT_OF_SCOPE）——好的评测逼着同时校准系统与标注。

---

## 韧性（Phase C）

依赖抖动（PG 掉线 / embedding 服务挂 / LLM 限流）不让整体崩，能**重试或降级**。三道防线：

| 机制 | 做法 | 对标 Java |
|---|---|---|
| 连接池 | `psycopg_pool` 单例，借出前 `check_connection` 健康检查，坏连接自动重建 | HikariCP |
| 检索降级链 | pgvector / embedding 失败 → 降级 `pg_trgm` 关键词检索（质量降但不空，标 `degraded`） | schema 预留的 `idx_product_name_trgm` |
| LLM 重试 / 降级 | 所有调用 `max_retries + timeout`；`resilient_main` 主→轻模型 fallback（**仅非流式**） | 双模型 |

### 两个真实踩坑（驱动设计，非纸面）

1. **PG 掉线**：评测时真命中 `server closed the connection unexpectedly`（远程 PG 掉连接）。
   → 连接池 + 健康检查（实测 8 次查询只建 2 条连接、坏连接自动剔除）。

2. **"真流式"其实没生效**：用耗时戳测出推荐轮字幕**全堆在末尾**（整段生成完才一次性吐）。
   一度误判为新加的 `with_fallbacks`，**回退后没变 → 自我证伪**；写诊断脚本直连图，测出 emotion 的
   token **一个都没进 `messages` 流**。根因两层：① LangGraph **同步节点**的 LLM token 不被捕获；
   ② 直接改 async 又会炸掉所有同步 `invoke` 入口（先建最小图验证过）。
   解法：`RunnableLambda(sync, afunc=async)` **双实现按调用方式分派** + async 节点**把 `config`
   透传给 `astream`**（token 回调挂在 config 上，不传就丢）。修复后字幕真正逐 token 递增到达
   ——首字幕从"等满 3.2s"降到"商品卡后 1s"。

> `resilient_main` 的换模型降级**刻意不套在流式 emotion 节点**：实测 `with_fallbacks` 会让
> messages 流丢 token。**按流式与否分治**——流式节点保流式+重试，换模型降级只用于非流式路径。

### 不在本阶段（明确后续）
全链路异步（吞吐优化）、合规护栏节点、Docker 一键起。

---

## 对齐 Java 版 checklist

| 对齐项 | 状态 | 验证方式 |
|---|---|---|
| 有界工具调用（模型自主选工具 + 注入上轮 + 降级） | ✅ | `test_recommend_agent.py` 6/6；`test_tools.py` 5/5 触发 |
| 价格对比锚点（"便宜点"以上轮实际价为基准 + 排除上轮） | ✅ | `test_compare.py`：第2轮价格更低、不重复、判 `PRODUCT_COMPARE` |
| 多智能体点评团（三视角顺序讨论，后者呼应前者） | ✅ | `test_perspective.py` 8/8；`demo_perspective.py` 看 digest |
| 成交闭环（"第二款"→预览→确认→真写 order_record） | ✅ | `test_order.py` 12/12；`demo_order.py` DB 见 PAID 单 |
| 商品卡先于文本 | ✅ | `test_ws.py`：`[商品卡]` 在所有 `[字幕]` 之前 |
| 逐句 caption + audio 交替（串行） | ✅ | `test_ws.py`：字幕→音频→字幕→音频，音频不抢先 |
| token → 攒句 → 逐句（真流式） | ✅ | `test_stream.py` 加耗时戳：推荐轮字幕**递增到达** |
| 非推荐分支也走攒句下发 | ✅ | `test_stream.py`：澄清/闲聊/越权三轮均逐句出字幕 |
| TTS 缓存命中（`[Cost]` 日志） | ✅ | `test_tts.py`：第二次命中、后端不再调用 |
| 真 cosyvoice 合成（PCM 16k/longwan） | ✅ | `test_tts.py --real` → 可播放 WAV（4.09s） |
| 断开即停（barge-in 基础版） | ✅ | `tts_stub_delay>0` 下 `--abort` → 服务端打印“客户端中途断开” |

### 与 Java 的刻意差异（非缺陷）

- **攒句**：每个标点切一句（Java 是切到最后一个标点整段吐），粒度更细、更利 TTS 缓存。
- **TTS 缓存**：read-through 回填（Java 是纯预热）；想对齐删 `tts.py` 回填两行。
- **记忆**：短期用 LangGraph `PostgresSaver`（按 `thread_id` **持久化到 PG，重启不丢**，对标 Java 的对话记忆持久化）替代手写 Redis；长期画像另存 `user_profile_dynamic`。
- **工具调用**：用 LangChain `bind_tools` + `InjectedToolArg` 复刻 AgentScope ReActAgent；
  刻意收紧为**单步**而非开放循环（约束由代码守，不交给模型多轮发挥，详见 `PHASE_A_PLAN.md`）。
- **点评团**：三视角**顺序讨论**（后者看到前者，对齐 MsgHub 广播），默认关、仅 demo 开。
- **未移植**：ASR 语音输入、订单流程、多租户隔离、长期画像回流（见 `IMPROVEMENT_PLAN.md` 的 Phase B/D/E）。
