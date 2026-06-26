"""短期会话记忆（**持久化版**）。从 MemorySaver 换成 PostgresSaver：
checkpoint 落 PG，进程重启后按 thread_id 能把会话**续上**（对标 Java 的对话记忆持久化）。

PostgresSaver 要求连接 **autocommit=True + dict_row**，与通用查询连接的事务行为不同，
故用一个**独立的连接池**（复用同一套 PG 连接信息，但参数不同），避免和 db/pool 的通用池互相影响。
"""
import asyncio

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver

from app.db.pool import _conninfo   # 复用同一套 PG 连接信息（host/port/db/user/pwd）

# checkpointer 专用池：PostgresSaver 需要 autocommit + dict_row
_cp_pool = ConnectionPool(
    _conninfo,
    min_size=1,
    max_size=5,
    kwargs={"autocommit": True, "row_factory": dict_row},
    open=True,
)


class _HybridSaver(PostgresSaver):
    """同步 PostgresSaver + 异步方法（委托线程池跑同步实现）。

    为什么需要：``graph.invoke``（/chat、eval）走**同步** checkpointer 方法；
    ``graph.astream``（/ws/voice、/chat/stream）走**异步** ``a*`` 方法，而原生
    ``PostgresSaver`` 的 ``aget_tuple``/``aput`` 等是 ``raise NotImplementedError``，
    astream 一进来就炸。这里把异步方法用 ``asyncio.to_thread`` 委托给已实现的同步版，
    让同步/异步两条路**共用同一个持久化 checkpointer**（psycopg_pool 线程安全，可跨线程借连接）。
    用 ``*a, **k`` 透传，兼容不同 langgraph 版本的方法签名差异。
    """

    async def aget_tuple(self, *a, **k):
        return await asyncio.to_thread(self.get_tuple, *a, **k)

    async def aput(self, *a, **k):
        return await asyncio.to_thread(self.put, *a, **k)

    async def aput_writes(self, *a, **k):
        return await asyncio.to_thread(self.put_writes, *a, **k)

    async def alist(self, *a, **k):
        rows = await asyncio.to_thread(lambda: list(self.list(*a, **k)))
        for r in rows:
            yield r


checkpointer = _HybridSaver(_cp_pool)
checkpointer.setup()   # 首次自动建 checkpoint 相关表（幂等，重复调用安全）
