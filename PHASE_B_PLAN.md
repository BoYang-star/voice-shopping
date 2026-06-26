# Phase B 实施计划 —— 生产层：两级记忆 + 本地评估 + 可观测

> 目标：在 Phase A（工具调用 + 多智能体）之上，补齐"记忆系统、效果可量化、运行可观测"——
> 把项目从"能跑的 agent"抬到"像样的生产级作品"。完成后达到里程碑 **M2（拉开差距）**。
>
> 已确认决策：① 画像存 **PG 新建表**；② 评估 **纯本地**（自写 LLM-judge 为主，ragas 可选）；
> ③ 可观测 **本地 Prometheus + 结构化日志**，LangSmith 仅可选开关。

---

## B1. 两级记忆 + 画像回流

对标 Java：`UserProfileService`（读画像）+ `LongTermMemoryWriter.flushOnSessionEnd`（会话结束回流）
+ `ProfileReranker.computeScore`（画像加权重排）。

### 现状 & 缺口
- 已有：`checkpointer`（MemorySaver）做**短期记忆**（按 thread_id）。
- 缺：**长期记忆 = 用户画像**（跨会话、按 user_id），以及画像如何影响重排、会话结束如何回流。

### 设计决策
- **画像表**：复用 Java 同一个 PG 的 `user_profile_dynamic`（Java schema 已建；脚本里加 `CREATE TABLE IF NOT EXISTS` 兜底）。字段：`category_affinity / brand_affinity / recent_purchased / price_sensitivity / avg_order_amount`。只做**动态画像**（行为可推导），静态画像（性别年龄）不做。
- **user_id 串联**：现在全程只有 session_id。新增 `user_id`：
  - `ChatReq` / WS query 带 `user_id`（缺省给 demo 用户 `1`——种子数据里 Alice 存在）。
  - 进 `GraphState.user_id`，供 load_profile / 回流用。
- **画像入口**：新增 `load_profile` 节点，`START → load_profile → intent`，把画像读进 `state.profile`（带进程内缓存，对齐 Java `@Cacheable`）。
- **画像影响重排**：画像用 `InjectedToolArg` 注入工具（与 A1 注入 prev_products 同一套路），`run_search` 把 profile 传给 `rerank`；`rerank.py` 扩展打分（在现有 budget 锚点上加：品牌亲和加分、价格敏感超均价扣分、已购降权）——逐条对标 `ProfileReranker.computeScore`。
- **会话结束回流**：新增 `profile.flush_profile(user_id, state)`：累加本会话品类亲和、按"便宜/贵"出现次数调价格敏感（对标 `LongTermMemoryWriter`）。触发点：WS 断开时（main.py）+ 一个显式函数供 HTTP/测试调用。**异步/不阻塞主流程，失败只打日志**。

### 新增 / 改动文件
| 文件 | 改动 |
|---|---|
| `app/memory/profile.py` | 新建：`load_profile(user_id)`（读+缓存）、`flush_profile(user_id, state)`（回流） |
| `app/db/profile_schema.sql` | 新建：`user_profile_dynamic` 的 CREATE IF NOT EXISTS（兜底） |
| `app/retrieval/reranker.py` | 扩展 `_score`：加品牌亲和/价格敏感/已购降权（对标 ProfileReranker） |
| `app/tools/catalog.py` | 两个 tool 加 `profile` InjectedToolArg；`run_search` 透传给 rerank |
| `app/agents/recommend_agent.py` | `_execute_tool_call` / `_fallback_search` 注入 `state.profile` |
| `app/graph/state.py` | 加 `user_id`、`profile` 字段 |
| `app/graph/builder.py` | 加 `load_profile` 节点，`START → load_profile → intent` |
| `app/main.py` | `ChatReq`/WS 加 `user_id`；WS 断开时调 `flush_profile` |
| `scripts/test_profile.py` | 离线单测：rerank 画像加权（mock 画像，不连库） |
| `scripts/demo_profile.py` | 端到端：同一 user 两次会话，第二次受偏好影响（需 PG） |

### 验收
- 离线：给定画像（偏好 Nike、已购某款），rerank 把 Nike 加权靠前、已购降权（`test_profile.py`）。
- 端到端：user=1 先聊出"偏好某品类/便宜"，`flush_profile` 后，画像表里 `category_affinity`/`price_sensitivity` 有更新；新会话重排受影响（`demo_profile.py`）。

---

## B2. 本地评估体系（Java 版都没有，最大差异化项）

### 设计决策
- **纯本地**，不依赖 LangSmith。**自写 LLM-judge 为主**（用 qwen 当裁判，全可控、依赖轻）；ragas 标为可选（要装额外包才用）。
- 指标分两类：**确定性指标**（和标注直接比，无需 LLM）+ **LLM-judge 指标**（召回相关性、回复合理性）。

### 新增文件
| 文件 | 内容 |
|---|---|
| `eval/dataset.jsonl` | 30~50 条标注：`{utterance, history?, expected_intent, expect_clarify, expected_category?}` |
| `eval/judges.py` | LLM-judge：给"用户需求 + Top3 商品"打相关性分(0~1)、给"回复"打合理性分 |
| `eval/run_eval.py` | 跑全集 → 出 Markdown 指标表 |

### 指标
- **意图准确率**：跑 intent 节点 vs `expected_intent`（确定性）。
- **该澄清时澄清**：`expect_clarify` 命中率（确定性）。
- **召回相关性**：推荐类用 LLM-judge 给 Top3 打分（0~1 平均）。
- **回复合理性**：LLM-judge 评最终话术是否合理回应需求。
- 跑完打印一张表，**贴进 README**（"评估驱动迭代"的证据）。

### 验收
- `python eval/run_eval.py` 出指标报告（需 key，推荐类需 PG）。
- 改一处 prompt，能用同一套集子量化前后差异（README 里贴前后对比）。

---

## B3. 可观测性（本地优先）

对标 Java：Micrometer + Prometheus + Actuator（`voice_shopping.orchestrator.latency` timer）。

### 设计决策
- **Prometheus 为主**：`prometheus_client` 埋点，FastAPI 暴露 `/metrics`。
- **结构化日志**：每轮一个 `trace_id`，串起 节点序列 + tool 决策 + 耗时（现在散落的 `print` 收敛成统一 logger）。
- **LangSmith 可选**：设了 env key 就开 tracing，不设也能跑。

### 新增 / 改动文件
| 文件 | 改动 |
|---|---|
| `app/obs/metrics.py` | 新建：定义指标 + 计时装饰器/上下文管理器 |
| `app/main.py` | 挂 `/metrics` 端点 |
| 各节点 / `recommend_agent.py` / `tts.py` | 埋点：节点耗时、tool 调用次数、TTS 缓存命中 |
| `requirements.txt` | 加 `prometheus-client` |

### 指标（最小可用集）
- `voice_turn_latency_seconds`（端到端，直方图）
- `voice_node_latency_seconds{node}`（各节点）
- `voice_tool_calls_total{tool}`（工具调用次数）
- `voice_tts_cache_total{result=hit|miss}`
- `voice_llm_tokens_total{model}`（能拿到就埋）

### 验收
- `/metrics` 能看到上述自定义指标；跑几轮后数值变化合理。
- 日志能用一个 trace_id 还原一整轮的节点决策链。

---

## 执行顺序（小步交付）

| 步 | 内容 | 验证 |
|---|---|---|
| B1-1 | `profile.py` + 建表脚本 + `state` 加字段 | 连库读到 demo 用户画像 |
| B1-2 | `reranker.py` 画像加权 + `test_profile.py` | 离线单测 |
| B1-3 | tool 注入 profile + `load_profile` 节点接线 | 图编译 + 端到端出商品 |
| B1-4 | `flush_profile` 回流 + WS 断开触发 + `demo_profile.py` | 端到端：画像被更新 |
| B2-1 | `dataset.jsonl` 标注 + `judges.py` | 抽样人工核对裁判分合理 |
| B2-2 | `run_eval.py` 出指标表 | 跑出基线数字，贴 README |
| B3-1 | `metrics.py` + `/metrics` 端点 | 起服务看得到 /metrics |
| B3-2 | 各处埋点 + 结构化日志 trace_id | 跑几轮看指标/日志 |
| B-fin | README 加"评估指标表 + 可观测"小节 | 自查 |

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| user_id 串联改动面广，易碰坏现有流程 | user_id 全程**可选、默认 demo=1**；load_profile 读不到画像就给空 dict，不报错 |
| `user_profile_dynamic` 表在共享 PG 里可能已存在/结构略不同 | 用 `CREATE TABLE IF NOT EXISTS`；读写做字段容错（缺字段给默认） |
| 画像注入工具后，A1 的工具调用行为被影响 | profile 走 InjectedToolArg，对模型不可见；A1 既有单测回归必须仍 6/6 |
| 回流写在主链路会拖慢响应 | 回流**独立于图执行**，放 WS 断开/显式调用，失败只 log |
| LLM-judge 评分不稳定 | judge prompt 给明确评分标准 + 低温度；关键指标以确定性为主，judge 仅作相关性参考 |
| Prometheus 埋点侵入各节点 | 用一个计时装饰器统一包，不散埋；埋点失败不影响业务 |

---

## 完成 Phase B 后的项目状态
- 两级记忆闭环（短期 checkpointer + 长期 PG 画像 + 会话结束回流）+ 画像感知重排。
- 一套**本地评估**，有意图准确率/召回相关性等**数字**可贴简历。
- **可观测**：/metrics + 结构化 trace 日志。
- 简历可写："两级记忆与画像回流、评估驱动迭代、本地可观测的 LangGraph 语音导购 Agent。"达到 M2。
