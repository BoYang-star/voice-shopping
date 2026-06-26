"""用户与会话存储（有状态鉴权的落地）。对标 Java SA-Token 的会话存储 + AppUserRepository。

  - ``register`` / ``authenticate``：账号注册、登录校验（密码 pbkdf2 哈希，见 passwords.py）。
  - ``create_session`` / ``resolve_session`` / ``revoke_session``：会话 = 一行 ``auth_session``。
    登录建会话、注销置 ``revoked``——这就是 SA-Token "可主动失效" 的等价物（无状态 JWT 做不到）。
  - ``resolve_session`` **JOIN auth_user 取最新 role/merchant/status**：改商家、禁用账号即时生效。

依赖 PG（懒加载 get_conn）。鉴权表是跨租户的，用 ``get_conn()`` 平台连接，不挂商品 RLS。
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from app.auth.passwords import hash_password, verify_password
from app.config import settings

log = logging.getLogger(__name__)

_VALID_ROLES = ("CONSUMER", "MERCHANT_STAFF")


class AuthStoreError(Exception):
    """注册冲突 / 非法参数等业务错误（与"鉴权失败"区分开）。"""


def _schema_path() -> str:
    import pathlib
    return str(pathlib.Path(__file__).parents[1] / "db" / "auth_schema.sql")


def ensure_schema() -> None:
    """建表（幂等）。首次用前调用一次即可；也可由迁移脚本统一执行。
    按 ``;`` 拆成单条执行——psycopg3 默认一条 execute 只跑一条语句。"""
    from app.db.pool import get_conn
    with open(_schema_path(), encoding="utf-8") as f:
        ddl = f.read()
    stmts = [s.strip() for s in ddl.split(";") if s.strip()]
    with get_conn() as conn:
        for s in stmts:
            conn.execute(s)
        conn.commit()


# ============================ 账号 ============================

def register(username: str, password: str, *, role: str = "CONSUMER",
             merchant_id: int | None = None) -> int:
    """注册账号，返回 user_id。重名 / 非法角色 / 员工缺 merchant 抛 AuthStoreError。"""
    username = (username or "").strip()
    if not username or not password:
        raise AuthStoreError("username/password 不能为空")
    if role not in _VALID_ROLES:
        raise AuthStoreError(f"非法角色 {role!r}")
    if role == "MERCHANT_STAFF" and merchant_id is None:
        raise AuthStoreError("商家员工必须绑定 merchant_id")
    if role == "CONSUMER":
        merchant_id = None                      # 消费者不绑账号级商家

    from app.db.pool import get_conn
    pw_hash = hash_password(password)
    with get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM auth_user WHERE username=%s", [username]).fetchone()
        if exists:
            raise AuthStoreError(f"用户名已存在：{username}")
        row = conn.execute(
            "INSERT INTO auth_user (username, password_hash, role, merchant_id) "
            "VALUES (%s,%s,%s,%s) RETURNING id",
            [username, pw_hash, role, merchant_id],
        ).fetchone()
        conn.commit()
    log.info("[auth] 注册 user=%s role=%s merchant=%s", username, role, merchant_id)
    return int(row[0])


def authenticate(username: str, password: str) -> dict | None:
    """校验账号密码。成功返回 {id, role, merchant_id}；失败（不存在/禁用/密码错）返回 None。"""
    from app.db.pool import get_conn
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, password_hash, role, merchant_id, status FROM auth_user WHERE username=%s",
            [(username or "").strip()],
        ).fetchone()
    if not row:
        return None
    uid, pw_hash, role, merchant_id, status = row
    if status != "ACTIVE" or not verify_password(password, pw_hash):
        return None
    return {"id": int(uid), "role": role, "merchant_id": merchant_id}


# ============================ 会话 ============================

def create_session(user_id: int, *, ttl: int | None = None) -> str:
    """登录成功后建会话，返回不透明 token。"""
    from app.db.pool import get_conn
    token = secrets.token_urlsafe(32)           # 256bit，枚举不可行
    ttl = ttl if ttl is not None else settings.token_ttl_seconds
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO auth_session (token, user_id, expires_at) VALUES (%s,%s,%s)",
            [token, user_id, expires],
        )
        conn.commit()
    return token


def resolve_session(token: str) -> dict | None:
    """校验会话并取当前身份。JOIN auth_user 取最新 role/merchant/status。
    返回 {user_id, role, merchant_id}；token 无效/过期/被注销/账号禁用 → None。"""
    if not token:
        return None
    from app.db.pool import fetchone_retry
    # 鉴权是每个请求的热路径——用带重试的只读查询，扛远程 PG 偶发掉连接（否则一抖动就 500）
    row = fetchone_retry(
        "SELECT u.id, u.role, u.merchant_id, u.status "
        "FROM auth_session s JOIN auth_user u ON u.id = s.user_id "
        "WHERE s.token=%s AND s.revoked=FALSE AND s.expires_at > NOW()",
        [token],
    )
    if not row or row[3] != "ACTIVE":
        return None
    return {"user_id": int(row[0]), "role": row[1], "merchant_id": row[2]}


def revoke_session(token: str) -> bool:
    """注销（登出）：置 revoked。返回是否命中一行。"""
    if not token:
        return False
    from app.db.pool import get_conn
    with get_conn() as conn:
        cur = conn.execute("UPDATE auth_session SET revoked=TRUE WHERE token=%s", [token])
        conn.commit()
        return cur.rowcount > 0


# ============================ 服务编排 ============================

def login(username: str, password: str) -> dict | None:
    """登录 = 校验 + 建会话。成功返回 {token, user_id, role, merchant_id}；失败 None。"""
    user = authenticate(username, password)
    if not user:
        return None
    token = create_session(user["id"])
    return {"token": token, "user_id": user["id"],
            "role": user["role"], "merchant_id": user["merchant_id"]}
