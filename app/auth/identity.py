"""身份 → 作用域解析（认证接缝，整个隔离的唯一信任入口）。
对标 Java `AuthHandshakeInterceptor`（SA-Token 解析 token → 身份）。

角色与商家绑定（"两者都要"）：
  - **CONSUMER（消费者）**：可逛多家。merchant 由"进哪个店铺"（请求里的 ``requested_merchant_id``）
    决定；没进店则平台级（逛全平台）。隔离保证：在店内只见该店货。
  - **MERCHANT_STAFF（商家员工）**：账号锁定一家。merchant 来自账号；若请求里指定了**别家**
    storefront → 判越权、拒（``AuthError``）。

鉴权档位（config）：
  - 带 token → 查 ``auth_session`` 会话（有状态，可主动失效）。失效/过期/被注销 → ``AuthError``。
  - 无 token 且 ``auth_required=True`` → ``AuthError``。
  - 无 token 且非强制（dev/demo）→ 退回信任 query 的 merchant_id（兼容无登录的本地调试）。
"""
from __future__ import annotations

import logging
from typing import Optional

from app.auth.scope import SessionScope
from app.config import settings

log = logging.getLogger(__name__)


class AuthError(Exception):
    """握手鉴权失败（无凭证 / 会话失效 / 越权）。调用方据此拒连（WS 1008 / HTTP 401）。"""


def scope_for_identity(role: str, account_merchant_id: Optional[int],
                       requested_merchant_id: Optional[int]) -> SessionScope:
    """**纯函数**（离线可单测）：把已认证身份 + 请求的 storefront 翻译成作用域。

    - MERCHANT_STAFF：锁定账号商家；请求别家 → AuthError（越权）。
    - CONSUMER：用请求的 storefront；没进店 → 平台级。
    """
    if role == "MERCHANT_STAFF":
        if account_merchant_id is None:
            raise AuthError("员工账号未绑定商家（数据异常）")
        if requested_merchant_id is not None and int(requested_merchant_id) != int(account_merchant_id):
            raise AuthError(f"越权：员工属于商家 {account_merchant_id}，不可访问商家 {requested_merchant_id}")
        return SessionScope.for_merchant(int(account_merchant_id))

    # CONSUMER（及其它）：进店则按 storefront，否则平台级
    if requested_merchant_id is not None:
        return SessionScope.for_merchant(int(requested_merchant_id))
    return SessionScope()


def resolve_scope(
    *,
    token: Optional[str] = None,
    merchant_id: Optional[int] = None,        # 请求里的 storefront（进了哪个店）
    bound_product_id: Optional[int] = None,
) -> SessionScope:
    if token:
        from app.auth.store import resolve_session     # 懒加载，避免无 PG 时导入失败
        identity = resolve_session(token)
        if not identity:
            raise AuthError("会话无效或已过期（请重新登录）")
        scope = scope_for_identity(identity["role"], identity["merchant_id"], merchant_id)
        if bound_product_id is not None and not scope.is_platform_wide:
            scope = SessionScope.for_merchant(scope.merchant_ids[0], bound_product_id)
        log.info("[auth] 会话通过 uid=%s role=%s → scope=%s",
                 identity["user_id"], identity["role"], scope.cache_key())
        return scope

    if settings.auth_required:
        raise AuthError("缺少 token（auth_required=True，拒绝无凭证会话）")

    # dev 档（非强制鉴权）：信任 query 的 merchant_id —— 仅本地/demo，生产请开 auth_required
    if merchant_id is not None:
        return SessionScope.for_merchant(merchant_id, bound_product_id)
    return SessionScope()   # 平台级（缺省）


def parse_int(raw: Optional[str]) -> Optional[int]:
    """握手 query 参数 → int（非法/缺省返回 None）。"""
    return int(raw) if raw and str(raw).lstrip("-").isdigit() else None
