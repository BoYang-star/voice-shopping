# Phase C 实施计划 —— 韧性：依赖抖动也不崩、能降级

> 目标：让系统在 **PG 掉线 / 向量库抖动 / LLM 超时** 时不直接报错，而是**重试或降级**。
> 直接动机：评测期间真实命中 `server closed the connection unexpectedly`（远程 PG 掉连接）。
> 完成后达到里程碑 **M3（经得起"上线了吗/扛得住吗"追问）**。

---

## 0. 范围决策（先对齐，避免做歪）

| 做 | 不做（本阶段） | 理由 |
|---|---|---|
| 连接池、检索降级链、LLM 重试+模型降级 | **全链路异步化**（sync→async） | 全异步是**吞吐**优化、不是韧性；现有 sync 流式管线工作良好，retrofit 改动面大、易碰坏流式。单列后续。 |
| 用 LangChain/psycopg 现成机制（`with_retry`/`with_fallbacks`/`ConnectionPool`） | 自己造重试框架 | 现成的稳、少代码、好讲 |

> 一句话：**保持 sync-first，只加"扛抖动"的能力。**

---

## C1. 数据库连接池（对标 Java HikariCP / Spring datasource pool）

### 现状 & 缺口
- 现状：`db/pool.py` 名为 pool，实则**每次 `psycopg.connect` 新开连接**，用完即弃。
- 问题：① 高频查询反复建/拆 TCP+TLS，慢；② 远程 PG 掉连接时**没有健康检查/重连**，直接抛 `OperationalError`（就是评测踩的坑）。

### 设计
- 用 `psycopg_pool.ConnectionPool`：进程级单例，`min_size/max_size`，**借出前 check 连接健康**（坏连接自动剔除重建）——直接治"server closed connection unexpectedly"。
- `get_conn()` 改为从池借（`pool.connection()` 上下文管理器），调用方 `with get_conn() as conn:` 写法不变 → **现有 profile.py / vector_search.py 零改动**。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/db/pool.py` | `ConnectionPool` 单例 + `get_conn()` 返回 `pool.connection()` |
| `requirements.txt` | 加 `psycopg_pool` |

### 验收
- 连续多次查询**复用**连接（打印池统计：借出/空闲数）。
- 主动让一条连接失效 → 下次借出自动重建、不报错（模拟掉线恢复）。

---

## C2. 检索降级链：pgvector → pg_trgm（对标 Java schema 预留的降级链路）

### 设计
- Java schema 专门建了 `idx_product_name_trgm`（`gin_trgm_ops`）做"向量检索故障时的降级"。Python 把这条接上：
- `vector_search.search()` 包一层：**pgvector 查询异常**（扩展不可用 / 向量列损坏 / 超时）→ 降级走 `pg_trgm` 的 `name % query`（相似度）或 `name ILIKE` 检索，**质量下降但不空**。
- 降级时打日志 + 给结果标记 `degraded=True`，便于观测。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/retrieval/vector_search.py` | `search()` try 向量 → except 降级 `search_trgm()`；新增 `search_trgm()` |
| `scripts/test_degrade.py` | 离线/端到端：mock 向量失败 → 验证走 trgm 仍出商品 |

### 验收
- 正常：走 pgvector（行为不变）。
- mock pgvector 抛错 → 自动走 trgm，仍返回商品（带 degraded 标记）。

---

## C3. LLM 重试 + 超时 + 模型降级

### 设计
- 用 LangChain 现成机制，**在 client 工厂层**包好，所有调用方自动获益：
  - `with_retry(...)`：瞬时错误（限流/网络抖动）指数退避重试。
  - `with_fallbacks([light])`：主模型（qwen-plus）失败 → 降级轻量模型（qwen-turbo）。
  - 超时：ChatOpenAI 设 `timeout`。
- 注意顺序：`recommend_agent` 里是 `light_llm().bind_tools(...)`，重试要包在 **bind_tools 之后**；情感/意图节点直接用工厂返回的"已加韧性"的 llm。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/llm/clients.py` | `light_llm()/main_llm()` 返回加了 `timeout + with_retry`；新增 `resilient_main()` 带 `with_fallbacks([light])` |
| `app/agents/recommend_agent.py` | 工具决策的 llm 在 bind_tools 后再 `with_retry` |
| `scripts/test_resilience.py` | 离线：mock 主模型抛错 → 验证 fallback 到 light / 重试成功 |

### 验收
- mock 主模型超时/抛错 → 自动重试，仍抛则降级 light 模型，最终有结果。
- 正常路径行为不变。

---

## 执行顺序（小步交付）

| 步 | 内容 | 验证 |
|---|---|---|
| C1 | 连接池 | 池统计 + 模拟掉线恢复（需 PG） |
| C2 | 检索降级链 pgvector→trgm | mock 向量失败走 trgm |
| C3 | LLM 重试 + 模型降级 | mock 主模型失败走 light |
| C-fin | README 加"韧性"小节 + 把 PG 掉线作为真实动机写上 | 自查 |

---

## 不在本阶段（明确后续）
- **全链路异步**（吞吐优化，改动大）。
- **合规护栏节点**（敏感词/绝对化改写，原 Phase C2）—— 可作为独立小项随时插。
- **Docker compose 一键起**（原 Phase C3）—— 部署完整度，建议紧接 Phase C 后做。

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| `psycopg_pool` 单例在多 worker（uvicorn --workers N）下每 worker 一池 | 可接受（每进程一池是常态）；文档注明 |
| 连接池 + 远程 PG 仍可能整体不可达 | 池只治"坏连接"，整库宕机靠上层降级/报错；不假装能扛全宕 |
| `with_fallbacks` 把 tool-calling 模型降级到 light 时 function-calling 行为差异 | A1-1 已验证 light 也支持 function-calling（5/5）；降级安全 |
| 检索降级到 trgm 质量明显下降 | 降级是"有总比空好"，打 degraded 标记 + 日志，不静默 |

---

## 完成 Phase C 后的项目状态
- 连接池 + 检索降级 + LLM 重试/降级 —— 依赖抖动不再直接崩。
- 面试故事：**"评测时真踩过 PG 掉线，所以我做了连接池 + 健康检查；又按 Java schema 预留的 trgm 索引接了检索降级链；LLM 加了重试和主→轻模型降级。"**（真实踩坑驱动，比空谈强。）达到 M3。
