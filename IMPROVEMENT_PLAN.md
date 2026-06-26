# voice-shopping-py 改造方案（面向 Agent 开发工程师求职）

> 目标：把当前"阉割版核心 demo"升级为**可在面试中经得起追问的生产级 Agent 项目**。
> 方针：补回 Java 版里"证明懂 Agent"的能力，跳过"后端治理"噪音，再补上 Java 版本身都缺的 **评估 / 可观测 / 韧性** 三件套。

---

## 0. 定位与边界

### 0.1 一句话叙事（改造完成后简历/面试用）
> 基于 LangGraph 的语音导购 Agent：图编排 + **ReAct 工具调用** + **多智能体协作**，带**两级记忆与画像回流**、**评估驱动迭代**、**LangSmith 全链路可观测**，全异步、带模型/检索双重降级。文字进、语音出，token→攒句→逐句 TTS 真流式。

### 0.2 优先级（已与你确认）

**核心原则：先把 Agent 核心拿下（Phase A/B/C），后端治理功能后置（Phase E），不删除、只排后。**

| 类别 | 优先级 | 理由 |
|---|---|---|
| ReAct 工具调用 | 🔴 先做（A） | Agent 岗身份证明 |
| 多智能体点评团 | 🔴 先做（A） | 简历唯一 "multi-agent" 卖点 |
| 两级记忆 + 画像回流 | 🟠 先做（B） | "记忆系统"核心考点 |
| 评估体系（**纯本地 ragas / LLM-judge**） | 🟠 先做（B） | 命中 JD "效果评估/迭代" |
| 可观测性 / 韧性 / Docker | 🟠🟡 先做（B/C） | 生产级硬指标 |
| 合规护栏 | 🟡 先做（C，轻量） | "安全/guardrails" 加分 |
| 订单 + 指代消解（做成 tool） | 🟡 先做（C/D，好的 tool 示例） | 顺带完善 agent 工具集 |
| ASR 语音入 / 情绪检测 | ⚪ 可选（D） | 完整度加分 |
| 多租户 scope / 审计表 / 公平性 / 同意管理 | 🕒 **后置（E）** | 拿下 agent 核心后再补，作为"工程完整度"二期 |
| 鉴权 / JPA / 订单后端全流程 | 🕒 **后置（E）** | 同上 |

> 与上一版的差异：后端治理类**不再是"不做"，而是"后置二期"**。先用 Phase A/B/C 把 agent 核心做扎实、能投简历；Phase E 再把后端补全成完整系统。

---

## 1. 目标架构

### 1.1 改造后的 LangGraph 拓扑
```
START
  │
  ▼
load_profile          ← 入口加载用户画像（PG，按 user_id 缓存）
  │
  ▼
intent ──route──►
  ├─ recommend：recommend_agent(ReAct, tools) ─► perspective_team(并行子图) ─► emotion(流式) ─┐
  ├─ compare  ：recommend_agent(ReAct, tools, 带上轮锚点) ─────────────────► emotion(流式) ─┤
  ├─ clarify  ─────────────────────────────────────────────────────────────────────────► compliance
  ├─ order    ：order_agent(ReAct, tools: resolve_ref/preview/confirm) ──────────────────► compliance
  ├─ chitchat ─────────────────────────────────────────────────────────────────────────► compliance
  └─ reject   ─────────────────────────────────────────────────────────────────────────► compliance
                                                              emotion ─► compliance
                                                                            │
                                                                            ▼
                                                                       finalize ─► END
                                                            (写 history + 异步触发画像回流)
```

### 1.2 新增/改动的目录结构
```
app/
  agents/                 # ★新增：ReAct agent 封装
    recommend_agent.py    #   工具型推荐 agent（对标 RecommendAgentBuilder + AgentScope ReActAgent）
    order_agent.py        #   工具型订单 agent（对标 OrderReferenceResolver + OrderService）
    perspective.py        #   多视角点评团子图（对标 PerspectiveHubService / MsgHub）
  tools/                  # ★新增：LangChain @tool 定义
    catalog.py            #   search_products / compare_with_last
    order.py              #   resolve_order_ref / preview_order / confirm_order
    faq.py                #   query_faq（语义召回 FAQ）
  memory/
    checkpoint.py         #   （已有）短期记忆
    profile.py            # ★新增：用户画像读取/回流（对标 UserProfileService + LongTermMemoryWriter）
  guards/
    compliance.py         # ★新增：合规护栏节点（对标 ComplianceChecker）
  obs/
    metrics.py            # ★新增：Prometheus 埋点（对标 Micrometer）
  resilience.py           # ★新增：retry / timeout / 模型降级 / 检索降级
eval/                     # ★新增：评估体系
  dataset.jsonl           #   标注集（utterance → 期望意图/期望行为）
  run_eval.py             #   LangSmith / ragas 评估脚本
docker-compose.yml        # ★新增：app + pgvector + redis 一键起
```

---

## 2. 分阶段实施计划

> 每个阶段独立可交付、可在 README 勾选，做完一阶段就更新架构图。

### 🔴 Phase A — 身份层：让它真正是 Agent

#### A1. ReAct 工具调用改造
- **对标 Java**：`AgentFactory` + `RecommendAgentBuilder`（AgentScope `ReActAgent`）
- **新增**：`app/tools/catalog.py`、`app/agents/recommend_agent.py`
- **步骤**：
  1. 把 `retrieval/vector_search.search` 包成 `@tool search_products(category, budget, scenario, brand, exclude_ids)`。
  2. 把对比锚点逻辑包成 `@tool compare_with_last(direction)`（读 checkpointer 里的上轮 products，算 ×0.8/×1.2，回退到 search）。
  3. 用 `langgraph.prebuilt.create_react_agent`（或自建 `ToolNode` + 条件边循环）替换原 `recommend_node`，让模型自己决定调哪个工具、调几次。
  4. 工具返回 products 后，agent 把结构化结果写回 state，交给 emotion 节点出文案。
- **验收**：日志能看到模型的 tool_call 决策序列；"便宜点"触发 `compare_with_last`，"换个牌子"触发带 brand 的 `search_products`。

#### A2. 多智能体点评团子图
- **对标 Java**：`PerspectiveHubService` + `MsgHub`（price_advisor / pro_runner / beginner_buyer 并行发言）
- **新增**：`app/agents/perspective.py`，复用 `prompts/perspective_*.txt`（已存在）
- **步骤**：
  1. 建一个子图/并行节点：同一份 Top3 商品分别喂三个 persona LLM，**并发**调用（`asyncio.gather`）。
  2. 汇总三人发言成 digest，拼进 emotion 节点的 context（对标 Java `contextForEmotion`）。
  3. 加开关 `perspective_enabled`（默认开），失败降级为空 digest（对标 Java try/catch 降级）。
- **验收**：开关开启时推荐文案带三视角观点；关闭/异常时自动降级且主流程不受影响。

---

### 🟠 Phase B — 生产层：记忆 + 评估 + 可观测

#### B1. 两级记忆 + 画像回流
- **对标 Java**：`UserProfileService`（PG 静态/动态画像）+ `LongTermMemoryWriter`（会话结束异步回流）+ `ProfileReranker`
- **新增**：`app/memory/profile.py`；PG 建表 `user_profile_dynamic`（category_affinity / brand_affinity / recent_purchased / price_sensitivity）
- **步骤**：
  1. `load_profile` 入口节点：按 `user_id` 读画像写入 state（带进程内缓存）。
  2. 重排升级：在现有 budget 锚点基础上加品牌亲和加分、已购降权、价格敏感扣分（对标 `ProfileReranker.computeScore`）。
  3. `finalize` 触发**异步**回流：累加品类亲和、统计"便宜/贵"出现次数更新价格敏感（对标 `LongTermMemoryWriter.flushOnSessionEnd`）。
- **验收**：同一 user 第二次会话，重排结果受历史偏好影响（写一个对比脚本证明）。

#### B2. 评估体系（**纯本地**，Java 版都没有，最大差异化项）
- **工具选型（已确认）**：纯本地，不依赖 LangSmith。用 **ragas** 跑检索相关性 + **自写 LLM-as-judge** 跑意图/澄清判断。
- **新增**：`eval/dataset.jsonl`、`eval/run_eval.py`、`eval/judges.py`
- **步骤**：
  1. 标注 30~50 条：每条含 utterance、期望 intent、期望是否澄清、（推荐类）期望命中的品类。
  2. 指标：
     - 意图准确率、该澄清时是否澄清 → 直接和标注对比（确定性，无需 LLM）。
     - 召回 Top3 相关性 → ragas（`context_relevancy` 等）或自写 LLM-judge 打分。
     - 端到端通过率 → LLM-judge 评"这段回复是否合理回应了用户"。
  3. 跑完输出一张 Markdown 指标表，存进 README。
- **验收**：`python eval/run_eval.py` 出一份本地指标报告；改 prompt 后能用同一套集子量化前后差异（贴前后对比进 README）。

#### B3. 可观测性（本地优先）
- **对标 Java**：Micrometer + Prometheus + Actuator（`voice_shopping.orchestrator.latency` timer）
- **新增**：`app/obs/metrics.py`
- **步骤**：
  1. **Prometheus 埋点（主）**：端到端延迟、各节点耗时、tool 调用次数、TTS 缓存命中率、LLM token 数；`/metrics` 暴露（对标 Java Actuator）。
  2. **本地 trace（主）**：结构化日志记录每次图执行的节点序列 + tool_call 决策 + 耗时（一条 trace_id 串起来）。
  3. LangSmith **设为可选**（设了 env key 就开，不设也能跑）——本地为主，符合"纯本地"基调，但保留云端 trace 的演示能力。
- **验收**：`/metrics` 有自定义指标；日志能完整还原一次图执行的决策链。

---

### 🟡 Phase C — 韧性与工程完成度

#### C1. 全异步 + 韧性降级
- **新增**：`app/resilience.py`；改造所有节点用 `ainvoke`
- **步骤**：
  1. LLM/DB 全部异步化（`ainvoke` + `psycopg_pool` 真连接池，替换现 `db/pool.py` 的每次新建连接）。
  2. LLM 调用包 `retry + timeout`；主模型失败降级轻量模型（对标 Java 双模型）。
  3. 检索降级链：pgvector 异常 → `pg_trgm` LIKE 兜底（Java schema 专门留了 `idx_product_name_trgm`，是现成的好故事）。
- **验收**：mock 主模型超时 → 自动走轻量模型；mock 向量查询失败 → 走 trgm 仍能出结果。

#### C2. 合规护栏节点
- **对标 Java**：`ComplianceChecker`（敏感词过滤 + 绝对化用词改写）
- **新增**：`app/guards/compliance.py`，复用 `sensitive-words.txt`、`absolute-claim-patterns`
- **步骤**：在 compliance 节点对 reply 做敏感词替换 + "最好/绝对/保证"软化；命中打日志。
- **验收**：构造含"绝对最好"的回复 → 输出被改写。

#### C3. 部署与工程规范
- **步骤**：`docker-compose.yml`（app + pgvector + redis）；`print` 换 `logging` 结构化日志；补 `.env.example` 新增项；README 加架构图 + 能力 checklist + 评估指标表。
- **验收**：`docker compose up` 一键起；面试官能本地跑通。

---

### ⚪ Phase D — 可选完成度（有时间再做）
- **D1 订单 + 指代消解**：做成 `order_agent` 的工具（resolve_order_ref/preview/confirm），对标 `OrderReferenceResolver` + `OrderService`。
- **D2 ASR 语音入**：补全"语音进"闭环（DashScope paraformer），让项目真正双向语音。
- **D3 情绪检测**：`SessionMoodDetector` 规则版，喂给 emotion 节点选风格。

---

### 🕒 Phase E — 后端治理二期（agent 核心拿下后再补，**不删除、只后置**）
> 你的决策：先把 agent 核心做扎实，后端功能后续补全成完整系统。这一期把 Java 版的后端治理能力移植回来，作为"工程完整度"加分。
- **E1 多租户 scope**：会话绑定 merchant，检索叠加 scope 过滤（对标 `ScopeFilterBuilder` + `SessionScopeCache`）。
- **E2 鉴权**：登录/会话鉴权（对标 Sa-Token；Python 侧可用 FastAPI 依赖 + JWT）。
- **E3 订单后端全流程**：下单/预览/确认/取消落库（对标 `OrderService` + `order_record` 表）。
- **E4 合规/安全审计落库**：compliance_event / security_event 审计表（对标 Java schema 第七节）。
- **E5 公平性 / 同意管理**：recommend_log、user_consent（GDPR/个保法）——优先级最低，按需。

> 实施顺序建议：E1 → E3 → E2 → E4 → E5。每块都已有 Java 实现可对照移植，风险低。

---

## 3. 安全整改（独立于阶段，立即做）⚠️

`voice-shopping-java/src/main/resources/application.yml` **明文提交了真实密钥**：
- DashScope API key（`sk-4e5fcf...`）、PG 密码、Redis 密码全是明文。

**立即处理**：
1. 去阿里云 **吊销并重置** 该 API key（已视为泄露）。
2. Java 版改为环境变量注入（Python 版的 `.env` 模式做对了）。
3. 用 `git filter-repo` 清除 Git 历史中的密钥再推送。

> 面试官看到明文密钥入库，会直接质疑工程规范——这是减分项，先处理。

---

## 4. 推荐执行顺序与里程碑

| 里程碑 | 包含 | 完成后的项目状态 |
|---|---|---|
| **M0** | 安全整改 | 仓库可安全公开 |
| **M1** | A1 + A2 | 真正的 Agent（工具调用 + 多智能体）——可开始投简历 |
| **M2** | B1 + B2 + B3 | 有记忆闭环、有评估数据、有 trace——"生产级"成立 |
| **M3** | C1 + C2 + C3 | 韧性 + 一键部署——经得起"上线了吗/扛得住吗"追问 |
| **M4** | D（按需） | 双向语音 / 订单 tool / 情绪——完整度拉满 |
| **M5** | E（后端二期） | 多租户 + 鉴权 + 订单落库 + 审计——补成完整系统 |

**建议**：M0 立即做；M1 是投简历的最低门槛；M2 是和其他应届生拉开差距的关键；M3 让你在面试里能聊"生产"；M4 锦上添花。

---

## 5. 面试叙事映射（每块能回答什么问题）

| 面试问题 | 由哪块支撑 |
|---|---|
| "你项目的 agentic 体现在哪？" | A1 ReAct 工具调用 |
| "做过多智能体协作吗？" | A2 点评团 |
| "Agent 的记忆怎么设计的？" | B1 两级记忆 + 回流 |
| "怎么保证/衡量模型效果？" | B2 评估体系 |
| "线上怎么排查问题 / 监控？" | B3 LangSmith + Prometheus |
| "模型/依赖挂了怎么办？" | C1 双重降级 |
| "怎么防止乱说 / 合规？" | C2 护栏 |
| "LangGraph vs 其他框架的取舍？" | 整体（你还有 Java AgentScope 版做对比，独一份） |

---

## 6. 已确认的决策（拍板记录）

1. ✅ **范围**：后端治理功能**保留但后置**为 Phase E；先用 A/B/C 把 agent 核心拿下，再补后端成完整系统。
2. ✅ **评估工具**：**纯本地**（ragas + 自写 LLM-judge），不依赖 LangSmith；可观测性也以本地 Prometheus + 结构化日志为主，LangSmith 仅作可选开关。
3. ✅ **画像存储**：复用现有 PG，新建 `user_profile_dynamic` 表。
4. ⏭️ **起步阶段**：方案确认后，从 **M1-A1（ReAct 工具调用改造）** 开始。

## 7. 整体节奏

```
M0 安全整改（立即） → M1 Agent核心(A) → M2 记忆+评估+可观测(B)
  → M3 韧性+部署(C) → M4 可选完成度(D) → M5 后端二期(E)
```
投简历的最低门槛是 **M1**；和其他应届生拉开差距靠 **M2**；M3 让你能聊"生产"；M4/M5 是完整度。
