# Phase G 实施计划 —— Token 成本控制：每轮少花 token，不牺牲质量

> 目标：把单轮对话的 token 消耗压下来（现状约 2–3k input/轮），同时**不掉准确率/话术质量**。
> 直接动机：语音导购是高频交互场景，token 直接等于成本；"省 token"是生产可用性的硬约束。
> 完成后达到里程碑 **M-COST（能说清每轮 token 账，并有量化下降）**。

> 执行顺序：**E → D → F → G（本阶段，最后调优）**。

---

## 0. 范围决策（先对齐，避免做歪）

| 做 | 不做（本阶段） | 理由 |
|---|---|---|
| 瘦身 prompt 载荷、模型分层固化、能用代码判的不调模型、上下文缓存 | 蒸馏自训小模型 / 本地推理 | 用工程手段省 token 性价比最高，且可量化讲清 |
| 先用 token 计数埋点量化，再削 | 凭感觉删 prompt | 和 Phase F 一样：先测后改 |

> 一句话：**先把每轮 token 账算清楚，再砍最肥的那几块（products 载荷、history、重复 system prompt）。**

---

## G0. Token 计数埋点（先量化）

### 设计
- 每次 LLM 调用记 `prompt_tokens / completion_tokens`（ChatOpenAI 的 `response_metadata.token_usage`），按节点聚合打日志：`intent / recommend / emotion / perspective` 各花多少。
- 输出"每轮 token 账单"，作为优化前后对比基线。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/llm/clients.py` 或回调 | 统一 usage 回调，按 `langgraph_node` 聚合 |

### 验收
- 一轮对话日志出各节点 token 明细。

---

## G1. 瘦身 emotion 的 products 载荷（最肥的一块）

### 现状 & 缺口
- `app/nodes/emotion.py::_build_messages` 把**整个 products（含 `attributes` 完整 JSON）**序列化进 prompt。Top3 商品的全字段是单轮最大的 input 来源。

### 设计
- 只传话术真正需要的字段：`name / price / brand / 1 句卖点`，丢掉 `attributes`、`id`、`embedding 相关`、`match_score` 等模型用不到的。
- 预计单轮 input **省 30–50%**，话术质量无损（这些字段本就不进口语）。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/nodes/emotion.py` | `_build_messages` 用 products 的精简投影 |

### 验收
- 同一轮，token 计数明显下降；`run_eval.py --reply` 回复合理性不回退。

---

## G2. history / 上下文裁剪

### 现状
- `intent.py` 取 `history[-3:]`（已不错）；`finalize.py` 摘要 `utterance[:30]/reply[:40]`。

### 设计
- 长会话用**滚动摘要**替代全量拼接：超过 N 轮把更早的压成一句话，控制 intent 的 input 上限。
- finalize 摘要可再精简（去冗余前缀）。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/nodes/intent.py` / `finalize.py` | 滚动摘要 + 更紧凑的 history 格式 |

### 验收
- 长会话（10+ 轮）intent input token 不随轮数线性膨胀。

---

## G3. 模型分层固化 + 上下文缓存

### 设计
- **模型分层**（现状已对，写进文档防回退）：意图/工具决策/点评 = qwen-turbo（便宜），仅最终话术 = qwen-plus。
- **上下文缓存**：intent/emotion 的**固定大段 system prompt** 走 DashScope 上下文缓存（provider 侧 prompt cache），重复部分不重复计费。把 system prompt 放在消息最前、保持稳定以命中缓存。
- **能用代码判的不调模型**（现状已做得好，固化）：`is_yes/is_no`、指代消解、clarify 规则都是确定性的——不为这些再花 LLM token。

### 改动文件
| 文件 | 改动 |
|---|---|
| `app/llm/clients.py` | 确认/开启 provider 上下文缓存参数 |
| 文档 | 模型分层表写进 README，标"勿回退" |

### 验收
- system prompt 重复轮次的计费 token 下降（缓存命中）。

---

## 执行顺序（小步交付）

| 步 | 内容 | 验证 |
|---|---|---|
| G0 | token 埋点 | 出每轮账单 |
| G1 | products 载荷瘦身 | token 降 30–50%，质量不退 |
| G2 | history 滚动摘要 | 长会话不膨胀 |
| G3 | 模型分层固化 + 上下文缓存 | 重复 system prompt 计费降 |
| G-fin | README 加"成本/token 账"小节 | 自查 |

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| products 瘦身砍掉话术需要的卖点 | 保留 1 句 selling_point；用 eval --reply 守质量 |
| 滚动摘要丢失关键上下文 | 只压"远轮"，近 3 轮保全量 |
| 上下文缓存需 prompt 前缀稳定 | system prompt 固定不拼变量；变量放 user 消息 |
| 省 token 与召回质量权衡 | 检索召回的是 DB 数据、不耗 LLM token，互不影响 |

---

## 完成 Phase G 后的项目状态
- 每轮 token 有账可算、有量化下降，质量不退。
- 面试故事：**"我先做 token 埋点按节点算账，发现喂给话术模型的整个商品 JSON（含 attributes）最肥，瘦身成只留 name/price/brand/一句卖点，单轮省了三到五成；又把意图/工具决策固定在便宜的 turbo、只有最终话术用 plus，固定 system prompt 走上下文缓存。全程用 eval 的回复合理性守住质量不回退。"** 达到 M-COST。
