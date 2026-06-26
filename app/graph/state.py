from typing import TypedDict
from typing import Annotated, TypedDict
import operator

class GraphState(TypedDict, total=False):
    """在节点之间流转的数据。total=False 表示字段都可选,方便逐步往里填。"""
    utterance: str       # 用户这句话(输入)
    user_id: int         # 用户id(长期画像用，B1；可选，缺省 demo)
    profile: dict        # 用户长期画像(load_profile 节点填，B1)
    scope: dict          # 会话级租户作用域(商家隔离，A；握手绑定，非 LLM 字段)
    intent: str          # 意图(意图节点填)
    slots: dict          # 槽位(意图节点填)
    confidence: float
    products: list        # 推荐商品(recommend节点填)   ← 新增
    perspective_digest: str  # 多智能体点评团 digest(perspective节点填，A2)
    pending_order: dict   # 待确认订单(order节点填，成交闭环)
    reply: str            # 最终口语回复(各分支填)        ← 新增
    history: Annotated[list, operator.add]   # ← 新增:对话历史,用reducer累积
    # 后面 Phase 会加:reply / products / history / phase ...