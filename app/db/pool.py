"""PG 连接池（Phase C / C1）。对标 Java HikariCP。

替换原来"每次 psycopg.connect 新开连接"的写法：
  - **进程级单例连接池**：复用连接，省去反复建 TCP+TLS。
  - **借出前 check 健康**（`check_connection`）：坏连接（如远程 PG 掉线后留下的 stale 连接）
    会被自动剔除、重建——直接治评测期踩到的
    ``server closed the connection unexpectedly``。

``get_conn()`` 仍返回一个上下文管理器，调用方 ``with get_conn() as conn:`` 写法**完全不变**
→ ``profile.py`` / ``vector_search.py`` 零改动。
"""
import time
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool

from app.config import settings

# 连接级错误（远程 PG 掉连 / server closed connection）——可安全重试（换一条新连接重来）
_RETRYABLE = (psycopg.OperationalError, psycopg.InterfaceError)

_conninfo = make_conninfo(
    host=settings.pg_host,
    port=settings.pg_port,
    dbname=settings.pg_db,
    user=settings.pg_user,
    password=settings.pg_password,
)

# 单例连接池：借出前 ping 校验，坏连接自动重建；最多 10 条，借不到等 10s
_pool = ConnectionPool(
    _conninfo,
    min_size=1,
    max_size=10,
    timeout=10,
    check=ConnectionPool.check_connection,
    open=True,
)


@contextmanager
def get_conn(scope=None):
    """从池借一条连接（上下文管理器）。用法不变：``with get_conn() as conn: ...``。
    退出 with 时连接归还池中（不真正关闭），异常时回滚、正常时提交。

    **Phase E / RLS 兜底**：传入单商家 ``scope`` 时，在本事务内 ``SET LOCAL app.merchant_id``，
    让数据库的行级安全策略（见 ``app/db/rls.sql``）只放行该商家的行——即便应用层某条 SQL
    漏写 merchant_id，数据库也兜底。``SET LOCAL`` 随事务结束自动失效，**不会污染池里的连接**。
      - scope=None / 平台级 / 多商家 → 不设 GUC（策略 fail-open 到平台视角，兼容现有 eval/测试）。
      - 自定义 GUC ``app.*`` 即使没建策略也能 SET，所以本改动在未启用 RLS 时完全无副作用。
    """
    with _pool.connection() as conn:
        mid = _single_merchant(scope)
        if mid is not None:
            # 注意：PG 的 SET 是 utility 语句，**不接受绑定参数**（SET LOCAL app.x = %s 会
            # 报 syntax error at "$1"）。用 set_config(name, value, is_local=true)——语义等同
            # SET LOCAL，但可参数化。随事务结束自动失效，不污染池里连接。
            conn.execute("SELECT set_config('app.merchant_id', %s, true)", [str(mid)])
        yield conn


def _single_merchant(scope):
    """scope 恰好绑定一个商家时返回该 merchant_id，否则 None（平台级/多商家/无 scope）。"""
    if scope is None:
        return None
    mids = getattr(scope, "merchant_ids", None)
    return mids[0] if mids and len(mids) == 1 else None


def fetchone_retry(sql, params=None, *, scope=None, retries=2, delay=0.15):
    """借连接执行一条**只读**查询并 fetchone，遇连接级掉线自动换连接重试。
    治远程 PG 偶发 ``server closed connection``——借出前的健康检查兜不住"用中掉连"，
    这里把整条操作重试，给服务端一点恢复时间。只读查询天然幂等、可安全重试。"""
    last = None
    for attempt in range(retries + 1):
        try:
            with get_conn(scope) as conn:
                return conn.execute(sql, params or []).fetchone()
        except _RETRYABLE as e:
            last = e
            if attempt < retries:
                time.sleep(delay * (attempt + 1))
    raise last


def pool_stats() -> dict:
    """连接池统计，用于验证复用情况（requests_num / connections_num 等）。"""
    return _pool.get_stats()
