"""会话级租户作用域（商家权限隔离的核心）。对标 Java `SessionScope` + `ScopeFilterBuilder`。

**信任边界（最重要的一点）**：``SessionScope`` 由「已认证的握手」在服务端确定，
作为**非 LLM 字段**全程随 ``GraphState`` 携带，经 ``InjectedToolArg`` 注入工具。
模型在工具 schema 里**看不到** merchant_ids，也就**改不了**租户——即使被 prompt 注入。
检索/下单的每一条 SQL 出口都拼上 ``sql_filter()``，是真正的强隔离落点。

设计：
  - ``merchant_ids`` 为空 = **平台级**（不过滤，看全库）。向后兼容：旧调用方不传 scope
    → ``None`` → 平台级 → 行为与改造前一致，现有 eval/测试零改动。
  - ``channel``：MERCHANT_HOME（商家首页，绑定一个商家）/ PRODUCT_PAGE（商详页，
    额外绑定 bound_product_id）/ PLATFORM（平台级）。对齐 Java `Channel`。
  - 存进 ``GraphState`` 用 ``to_dict()`` 的纯 dict（checkpointer 要可序列化），
    工具/订单侧用 ``from_dict()`` 还原，再调 ``sql_filter()``。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class SessionScope:
    channel: str = "PLATFORM"
    merchant_ids: tuple[int, ...] = field(default_factory=tuple)
    bound_product_id: Optional[int] = None

    @property
    def is_platform_wide(self) -> bool:
        """平台级：不限商家（merchant_ids 为空）。"""
        return not self.merchant_ids

    def sql_filter(self, column: str = "merchant_id") -> tuple[str, list]:
        """翻译成 SQL 过滤片段 + 参数（对标 Java ScopeFilterBuilder.build）。
        平台级 → ("", [])，调用方拼接时等于不加任何条件。
        """
        if self.is_platform_wide:
            return "", []
        placeholders = ",".join(["%s"] * len(self.merchant_ids))
        return f"{column} IN ({placeholders})", list(self.merchant_ids)

    def allows(self, merchant_id) -> bool:
        """该商家是否在作用域内（下单纵深防御 / 单测用）。平台级恒 True。"""
        return self.is_platform_wide or merchant_id in self.merchant_ids

    def cache_key(self) -> str:
        """按作用域分桶缓存用的 key（如 BM25 per-merchant 索引）。"""
        if self.is_platform_wide:
            return "__platform__"
        return "m:" + ",".join(str(m) for m in sorted(self.merchant_ids))

    def to_dict(self) -> dict:
        """存进 GraphState 的可序列化形式。"""
        return {
            "channel": self.channel,
            "merchant_ids": list(self.merchant_ids),
            "bound_product_id": self.bound_product_id,
        }

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "SessionScope":
        """从 state 里的 dict（或 None）还原。None/空 → 平台级（向后兼容）。"""
        if not d:
            return cls()
        mids = d.get("merchant_ids") or []
        return cls(
            channel=d.get("channel") or "PLATFORM",
            merchant_ids=tuple(int(m) for m in mids),
            bound_product_id=d.get("bound_product_id"),
        )

    @classmethod
    def for_merchant(cls, merchant_id: int, bound_product_id: Optional[int] = None) -> "SessionScope":
        """便捷构造：单商家作用域。"""
        channel = "PRODUCT_PAGE" if bound_product_id is not None else "MERCHANT_HOME"
        return cls(channel=channel, merchant_ids=(int(merchant_id),),
                   bound_product_id=bound_product_id)


# 平台级单例（缺省 / 向后兼容）
PLATFORM_SCOPE = SessionScope()


def scope_from_state(state: dict) -> SessionScope:
    """从 GraphState 取 scope（工具/节点统一入口）。无 → 平台级。"""
    return SessionScope.from_dict((state or {}).get("scope"))
