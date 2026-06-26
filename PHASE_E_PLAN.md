# Phase E 实施计划 —— 商家权限隔离（多租户）：只能看到本商家的商品

> 目标：让每个会话绑定一个 **商家身份（merchant_id）**，**所有商品检索 / 推荐 / 下单都只在该商家范围内**，
> 任何节点、任何降级路径都不可能跨商家泄漏数据。
> 直接动机：现状 **零隔离**——`_build_filter` 不带 merchant_id，且 **BM25 内存索引 `_DOCS` 是全局缓存**，
> 一旦多租户上线会跨商家泄漏。这是上线前的**安全红线**。
> 完成后达到里程碑 **M-ISO（经得起"多租户怎么隔离 / 怎么防越权"追问）**。

> 执行顺序：本阶段 **最先做**（安全优先，且不依赖 ASR）。顺序：**E → D → F → G**。

---

## 0. 范围决策（先对齐，避免做歪）

| 做 | 不做（本阶段） | 理由 |
|---|---|---|
| 身份在握手处确立 + 应用层每条 SQL 强制 merchant_id + **Postgres RLS 兜底** | 完整 RBAC / OAuth / 多角色权限矩阵 | 本项目核心是"商家数据隔离"，不是通用权限系统；RBAC 是另一条线 |
| 纵深防御三道防线（边缘 / 应用层 / 数据库） | 字段级脱敏、审计日志全量 | 隔离做扎实即达"向生产看齐"；审计可作后续 |
| 修 BM25 跨租户泄漏 | 重写检索算法 | 只在索引/过滤层加租户维度，不动召回逻辑 |

> 一句话：**身份在边缘确立，过滤在最底层强制，数据库再兜一道；绝不信任客户端传来的 merchant_id。**

---

## E1. 身份在握手处确立（防线 1：不信任客户端入参）

### 现状 & 缺口
- `app/main.py` WS 握手直接从 query 取 `user_id`，**没有 merchant_id，也没有任何校验**——客户端说自己是谁就是谁。

### 设计
- 握手时从 **签名 token**（HMAC-SHA256，服务端密钥）解析出 `(user_id, merchant_id, role)`，校验签名 + 过期时间；失败直接 `ws.close(1008)`。
  - 简化但仍可讲：`token = base64(payload).sig`，`payload={user_id,merchant_id,exp}`。生产可平滑换 JWT。
- 解析出的 `merchant_id` 注入 `GraphState`，**全链路只读**：任何节点都不得写 merchant_id（代码评审守，state 里不暴露 setter）。
- `/chat` `/chat/stream` 同理：从 `Authorization` header 取 token，不从 body 取 merchant_id。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/auth.py`（新增） | `issue_token(user_id, merchant_id)` / `verify_token(token) -> claims`，HMAC 签名 + 过期校验 |
| `app/main.py` | WS/HTTP 入口改为从 token 取 `(user_id, merchant_id)`；缺/错 → 拒连 |
| `app/graph/state.py` | `GraphState` 加 `merchant_id: int` |
| `app/config.py` | 加 `auth_secret`（签名密钥，进 `.env`） |

### 验收
- 无 token / 篡改签名 / 过期 → WS 被拒、HTTP 401。
- 合法 token → merchant_id 正确进入 state。

---

## E2. 应用层每条 SQL 强制 merchant_id（防线 2：单点收口，fail-closed）

### 现状 & 缺口
- `app/retrieval/vector_search.py::_build_filter` 不带 merchant_id。
- `app/retrieval/bm25.py` **全局索引泄漏**：`_ensure_index` 缓存全库商品，`_match_slots` 不校验商家。
- `app/order_service.py` 的 `preview`（`SELECT product`）/ `create_order`（`UPDATE product`）按 id 查，**未校验商品归属**——可跨商家下单。

### 设计（核心：一处钉死，绕不过去）
- **`_build_filter` 第一行就强制注入**，merchant_id 缺失直接 `raise`（fail-closed，宁可报错不可泄漏）：
  ```python
  if merchant_id is None:
      raise ValueError("merchant_id 必填：禁止无租户检索")
  where = ["status = 'ON_SALE'", "embedding IS NOT NULL", "merchant_id = %s"]
  params = [merchant_id]
  ```
- `search()` / `_search_vector()` / `_search_trgm()` / `run_search()` / 两个 `@tool` 全部加 `merchant_id` 形参并透传；`recommend_agent_node` 从 `state["merchant_id"]` 取，经 `InjectedToolArg` 注入（**和 profile 一样，模型看不到、不能改**）。
- **修 BM25 隔离**：`_ensure_index` 改 **按 merchant 分桶缓存** `_BM25[merchant_id]`（语料 SELECT 加 `WHERE merchant_id=%s`）。比"建全局索引再过滤"更快也更安全（根本不把别家数据载入该租户索引）。
- **订单收口**：`preview` 的 `SELECT` 和 `create_order` 的 `UPDATE product` 都补 `AND merchant_id=%s`；`pending_order` 里记 merchant_id，确认时再次校验一致。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/retrieval/vector_search.py` | `_build_filter` 强制 merchant_id；`search/_search_*` 透传 |
| `app/retrieval/bm25.py` | 索引按 merchant 分桶；语料查询加 merchant_id |
| `app/tools/catalog.py` | `run_search` + 两个 tool 加 merchant_id（InjectedToolArg） |
| `app/agents/recommend_agent.py` | 注入 `state["merchant_id"]` 到工具执行实参 |
| `app/order_service.py` | preview/create_order 加 merchant_id 校验 |
| `app/nodes/order.py` | 从 state 取 merchant_id 透传 |

### 验收
- A 商家会话只召回 A 商品（向量路 + BM25 路 + trgm 降级路**分别**验）。
- 缺 merchant_id 调 `run_search` → 直接 raise（不静默返回全量）。
- 跨商家下单（pending 的商品属 B、当前 merchant=A）→ 被拒。

---

## E3. Postgres 行级安全 RLS（防线 3：数据库兜底，应用层忘了也不漏）

### 设计
- 生产级隔离不靠"应用层记得加 WHERE"，靠数据库强制：
  ```sql
  ALTER TABLE product ENABLE ROW LEVEL SECURITY;
  CREATE POLICY p_merchant_product ON product
    USING (merchant_id = current_setting('app.merchant_id', true)::bigint);
  -- order_record 同理
  ```
- 连接借出时 `SET LOCAL app.merchant_id = %s`：在 `db/pool.py` 提供 `get_conn(merchant_id)`，借出即 set；未 set 时策略返回空（fail-closed）。
- **效果**：即使 E2 哪条 SQL 漏写了 merchant_id，RLS 也只返回本租户行——这就是"纵深防御"，面试可直接讲。
- 注意：应用连接用的 DB 角色**不能是表 owner / superuser**（它们默认绕过 RLS）；用普通角色。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/db/rls.sql`（新增） | 启用 RLS + 建 policy（幂等） |
| `app/db/pool.py` | `get_conn(merchant_id)`：借出时 `SET LOCAL app.merchant_id` |
| 所有 `get_conn()` 调用点 | 改为 `get_conn(merchant_id)` |
| checkpointer | `thread_id` 改 `f"{merchant_id}:{session_id}"`，防跨商家会话串号 |

### 验收
- `scripts/test_isolation.py`：① set merchant=A，查 product 只出 A；② 直接 raw SQL 不 set → 空；③ 手动改 state.merchant_id 也被 RLS 拦（应用层 + DB 双保险）。

---

## 执行顺序（小步交付）

| 步 | 内容 | 验证 |
|---|---|---|
| E1 | token 鉴权 + merchant_id 进 state | 拒非法 token、合法进 state |
| E2 | 应用层强制过滤 + 修 BM25 泄漏 + 订单收口 | 三路检索均只出本商家；跨商家下单被拒 |
| E3 | Postgres RLS 兜底 | set/unset merchant 验证；漏写 SQL 仍不泄漏 |
| E-fin | README 加"多租户隔离"小节 + 把 BM25 泄漏作为真实排查写上 | 自查 |

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| RLS 下应用角色若是 owner 会绕过策略 | 用非 owner 普通角色连接；文档注明 |
| `SET LOCAL` 仅在事务内有效，连接池复用串值 | 借出即 set、归还前 reset；或每次 `with` 内 set |
| BM25 分桶缓存内存随商家数增长 | LRU 上限 + 冷租户驱逐；小 demo 库无碍，注明规模边界 |
| 历史 checkpoint thread_id 变更不兼容旧会话 | 新格式只影响新会话；旧 demo 数据可清 |

---

## 完成 Phase E 后的项目状态
- 三道防线纵深隔离，多租户数据不串。
- 面试故事：**"我做隔离时先发现 BM25 内存索引是全局的、会跨商家泄漏——隔离必须落到最底层每条查询。于是身份在握手处用签名 token 确立，应用层 `_build_filter` 强制注入 merchant_id 且 fail-closed，最后用 Postgres RLS 兜底：即使应用层漏写，数据库也只返回本租户行。"** 达到 M-ISO。
