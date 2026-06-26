# Phase A 实施计划 —— 身份层：让它真正是 Agent

> 目标：把"LLM 分类器 + 写死流水线"升级成 **确定性路由 + 分支内有界工具调用 + 多智能体点评团**。
> 完成后达到里程碑 **M1（投简历门槛）**。

---

## 0. 先对齐三层架构（避免再混淆）

| 层 | 决策什么 | 用什么 | 本阶段改动 |
|---|---|---|---|
| ① 路由层 | 走哪个分支 | **确定性 switch(intent)**（已有 `route_by_intent`） | 不动 |
| ② 执行层 | 分支内调哪个工具、传什么参数 | **单步工具调用**（模型只决策一次，见下方修订记录） | A1 新建 |
| ③ 协作层 | 推荐结果的多视角点评 | **多智能体并行**（点评团） | A2 新建 |

> 明确：**不用开放式 ReAct 循环**。执行层是"模型一次性选工具+给参数 → 代码执行"，单步即止。
>
> **修订记录（A1-4 测试驱动）**：原计划"最多两轮（MAX_TOOL_ROUNDS=2）"。两轮对话测试暴露：当 compare
> 第一轮返回空（没有更便宜的），多轮循环会让模型退而调一个**无约束 search**，绕过"更便宜+不重复上轮"
> 的硬保证、把原商品又捞回来。结论：**约束只能由代码守，不交给模型多轮自由发挥** → 收紧为**单步**。
> 这是个好面试故事：测试 → 发现约束逃逸 → 收紧设计。

---

## A1. 有界工具调用改造（对标 Java `RecommendAgentBuilder` + `OrchestratorService.handleCompare`）

### 设计决策
- **自己手写有界工具调用节点**，不直接用 `create_react_agent`。理由：①步数完全可控；②要把"上轮商品价格、exclude_ids"这类**不能让模型幻觉的参数**由代码注入；③保住节点名 `recommend` 和输出键 `products`，`stream.py` 的"商品卡先出"逻辑零改动；④面试能讲"我手写了工具调用循环，懂它内部机制"。
- 工具决策用 **轻量模型**（`light_llm`，无 streaming），其 token 不进字幕通道（`stream.py` 已按 `langgraph_node=="emotion"` 过滤）。

### 新增文件
**1) `app/tools/catalog.py`** —— 两个 LangChain `@tool`
```
@tool search_products(category, budget?, scenario?, brand?, gender?) -> list[dict]
    # 包装现有 retrieval.vector_search.search + reranker.rerank，返回 Top-N
@tool compare_with_last(direction: "cheaper"|"expensive") -> list[dict]
    # 价格锚点：以上轮实际价格为基准（×0.8 上限 / ×1.2 下限）+ 排除上轮已推
    # ⚠️ 上轮商品由节点从 state 注入，不由模型给
```
> 工具内部复用 `vector_search.search` / `reranker.rerank`，逻辑从现 `recommend.py` 平移，不重写检索。

**2) `app/agents/recommend_agent.py`** —— 有界工具调用节点
```
def recommend_agent_node(state) -> {"products": [...]}:
    llm = light_llm().bind_tools([search_products, compare_with_last])
    # 把 state.slots / 上轮 products 作为上下文喂给模型
    # 单步：model 决定一个 tool_call → 代码执行(compare 注入上轮商品/排除/价格锚点) → 结束
    # 无 tool_call / 工具返回空 → 降级：确定性 search(slots)，compare 也走价格锚点（永远有结果）
    return {"products": top3}
```

### 改动文件
- **`app/graph/builder.py`**：`g.add_node("recommend", recommend_agent_node)` 替换原 `recommend_node`；边不变（`recommend → (perspective) → emotion`）。
- **`app/nodes/recommend.py`**：保留旧函数作对照（或标注 deprecated），不删，方便面试讲"前后对比"。
- **`app/graph/state.py`**：无需改（`products` 字段已在）。
- **`app/voice/stream.py`**：**零改动**（节点名 + `products` 键不变）。

### 验收标准
- 日志能打印模型的 `tool_call` 决策序列（调了哪个工具、什么参数）。
- "我想买跑鞋预算500" → 调 `search_products(category=跑鞋, budget=500)`。
- 上轮推过、本轮"有没有便宜点的" → 走 PRODUCT_COMPARE 分支 → 调 `compare_with_last(cheaper)`，新结果价格全部低于上轮 + 不重复上轮商品。
- 工具调用失败/超步数 → 自动降级确定性 search，**不报错、有结果**。

---

## A2. 多智能体点评团（对标 Java `PerspectiveHubService` + `MsgHub`）

### 设计决策
- **三个 persona 并行**（`asyncio.gather`），不是串行轮流 —— 并行=取最大耗时而非求和。
- **默认关闭，可开关**（`perspective_enabled`）：常规跑不拖延迟；demo/面试时打开展示 multi-agent。对标 Java 的 `perspective.enabled`。
- **本阶段先放主链路**（点评 digest 喂给 emotion，对标 Java `contextForEmotion`）。"移出关键路径以降延迟"留作 Phase C 的优化项，文档里标注清楚。
- 失败降级为空 digest，主流程不受影响（对标 Java try/catch）。

### 新增文件
**`app/agents/perspective.py`**
```
async def perspective_node(state) -> {"perspective_digest": str}:
    if not settings.perspective_enabled or not state.get("products"):
        return {"perspective_digest": ""}
    # 复用 prompts/perspective_{price,pro,beginner}.txt（已存在）
    # 三个 main_llm 并行 ainvoke，各 30 字观点
    # 汇总成 "价格顾问:… / 专业跑者:… / 入门买家:…"
    return {"perspective_digest": digest}
```

### 改动文件
- **`app/config.py`**：加 `perspective_enabled: bool = False`。
- **`app/graph/state.py`**：加 `perspective_digest: str` 字段。
- **`app/graph/builder.py`**：加节点 `perspective`，连线 `recommend → perspective → emotion`（compare 分支同样经过）。
- **`app/nodes/emotion.py`**：`payload` 里把 `state.get("perspective_digest")` 拼进 context（有就加，没有忽略）。
- **`.env.example`**：加 `perspective_enabled=false`。

### 验收标准
- `perspective_enabled=true` 时：推荐文案能体现三视角观点；日志可见三个 persona 并行调用。
- `perspective_enabled=false`（默认）时：完全跳过，零额外延迟。
- 点评团异常时：digest 为空，推荐照常完成。

---

## 执行顺序（小步交付，每步可独立验证）

| 步 | 内容 | 验证方式 |
|---|---|---|
| A1-1 | 写 `tools/catalog.py`（两个 @tool） | 离线：直接调 `search_products.invoke({...})`（需 PG） |
| A1-2 | 写 `agents/recommend_agent.py`（有界节点 + 降级） | 单测：mock LLM 返回 tool_call，断言执行路径 |
| A1-3 | `builder.py` 接线，跑通推荐轮 | `test_stream.py`：商品卡正常出、日志见 tool_call |
| A1-4 | 验证 compare 分支（便宜点/换牌子） | 两轮对话脚本：第二轮价格全降、不重复 |
| A2-1 | 写 `perspective.py` + config 开关 | 开关 off 跑通（不变）；on 时三视角并行 |
| A2-2 | `builder.py` 接线 + `emotion.py` 拼 digest | `perspective_enabled=true` 跑一轮看文案 |
| A-fin | 更新 README 架构图 + 能力 checklist | 自查 |

---

## 不碰清单（本阶段）
- 路由逻辑 `route_by_intent`、意图节点 `intent.py`（路由层已经是对的）。
- `stream.py` / `main.py`（流式与传输层不动）。
- 记忆、评估、可观测、画像（属 Phase B）。
- 异步化全链路（属 Phase C；A 阶段 perspective 用局部 async 即可）。

---

## 风险与对策
| 风险 | 对策 |
|---|---|
| DashScope 兼容模式的 function-calling 偶发不稳/不返回 tool_call | 节点内**永远兜底**：无 tool_call → 确定性 search()，保证有结果 |
| 工具调用多一次 LLM → 推荐轮 +0.6s | 用轻量模型；后续快慢双路（高置信意图跳过工具决策）放 Phase C |
| 点评团拖首音 +1.5s | 默认关闭；Phase C 再做"移出关键路径" |
| `langgraph` / `langchain-openai` 版本 `bind_tools` 行为差异 | A1-1 先单独验证 `bind_tools` 能跑通再往下做 |

---

## 完成 Phase A 后的项目状态
- 真·工具调用（模型自主选工具）+ 真·多智能体（并行点评团）。
- 简历可写："确定性路由 + 有界工具调用 + 多智能体点评，带降级。"
- 达到 M1，可开始投简历。
