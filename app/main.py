import asyncio
import contextlib
import json
import pathlib
import traceback
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from app.auth import store as auth_store
from app.auth.identity import AuthError, resolve_scope, parse_int
from app.auth.scope import SessionScope
from app.auth.store import AuthStoreError
from app.config import settings
from app.graph.builder import graph
from app.memory.profile import flush_profile
from app.voice import asr as asr_mod
from app.voice import tts
from app.voice.stream import stream_turn

app = FastAPI(title="语音导购 Agent (Python + LangGraph)")

_STATIC = pathlib.Path(__file__).parent / "static"


@app.get("/")
def index():
    """演示前端（单页）。"""
    return FileResponse(_STATIC / "index.html")


def _thread_id(scope: SessionScope, session_id: str) -> str:
    """会话级 checkpointer key，按租户作用域加前缀：避免不同商家用同一 session_id 时
    短期记忆/待确认订单互相串号（对齐 Phase E：thread_id = "<scope>:<session>"）。"""
    return f"{scope.cache_key()}:{session_id}"


def _bearer(authorization: str | None) -> str | None:
    """从 Authorization 头取 Bearer token（"Bearer xxx" → "xxx"）。无则 None。"""
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


class ChatReq(BaseModel):
    session_id: str
    utterance: str
    user_id: int | None = None        # B1：长期画像用，可选
    # 商家隔离（Phase E）：demo 档直接带 merchant_id；生产档应改为从 Authorization 头取 token
    merchant_id: int | None = None
    bound_product_id: int | None = None   # 商详页绑定（PRODUCT_PAGE 渠道），可选


# ==================== 登录 / 会话（有状态鉴权，对齐 SA-Token）====================

class RegisterReq(BaseModel):
    username: str
    password: str
    role: str = "CONSUMER"            # CONSUMER | MERCHANT_STAFF
    merchant_id: int | None = None    # MERCHANT_STAFF 必填


class LoginReq(BaseModel):
    username: str
    password: str


@app.post("/auth/register")
def auth_register(req: RegisterReq):
    """注册账号。消费者无需 merchant_id；商家员工必须带 merchant_id（账号锁定该店）。"""
    try:
        uid = auth_store.register(req.username, req.password,
                                  role=req.role, merchant_id=req.merchant_id)
    except AuthStoreError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"user_id": uid, "role": req.role}


@app.post("/auth/login")
def auth_login(req: LoginReq):
    """登录 = 校验密码 + 建会话，返回 token。之后请求带 Authorization: Bearer <token>。"""
    res = auth_store.login(req.username, req.password)
    if not res:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    return res


@app.post("/auth/logout")
def auth_logout(authorization: str | None = Header(None)):
    """注销：主动失效会话（SA-Token 的可踢下线等价物，无状态 JWT 做不到）。"""
    token = _bearer(authorization)
    return {"ok": bool(token) and auth_store.revoke_session(token)}


@app.post("/chat")
def chat(req: ChatReq, authorization: str | None = Header(None),
         merchant_id: int | None = Query(None), product_id: int | None = Query(None)):
    """普通接口:一次返回完整结果。storefront（进哪个店）从 query 取，body 兜底。"""
    mid = merchant_id if merchant_id is not None else req.merchant_id
    bpid = product_id if product_id is not None else req.bound_product_id
    try:
        scope = resolve_scope(token=_bearer(authorization), merchant_id=mid, bound_product_id=bpid)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    config = {"configurable": {"thread_id": _thread_id(scope, req.session_id)}}
    r = graph.invoke(
        {"utterance": req.utterance, "user_id": req.user_id, "scope": scope.to_dict()}, config)
    return {
        "intent": r.get("intent"),
        "reply": r.get("reply"),
        "products": r.get("products", []),
    }


@app.post("/chat/stream")
async def chat_stream(req: ChatReq, authorization: str | None = Header(None),
                      merchant_id: int | None = Query(None), product_id: int | None = Query(None)):
    """流式接口:NDJSON（每行一个事件）。storefront 从 query 取，body 兜底。
    事件类型见 app/voice/stream.py：recommendation（商品卡，先出）/ caption（逐句字幕）。
    """
    mid = merchant_id if merchant_id is not None else req.merchant_id
    bpid = product_id if product_id is not None else req.bound_product_id
    try:
        scope = resolve_scope(token=_bearer(authorization), merchant_id=mid, bound_product_id=bpid)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    tid = _thread_id(scope, req.session_id)

    async def gen():
        try:
            async for evt in stream_turn(req.session_id, req.utterance, req.user_id,
                                         scope=scope.to_dict(), thread_id=tid):
                yield json.dumps(evt, ensure_ascii=False) + "\n"
        except Exception as e:
            traceback.print_exc()              # 真实异常打到服务端终端
            yield json.dumps(
                {"type": "error", "detail": f"{type(e).__name__}: {e}"},
                ensure_ascii=False,
            ) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


# ==================== WebSocket 语音端点（对齐 VoiceWebSocketHandler）====================

def _parse_utterance(raw: str) -> str:
    """客户端可发纯文本，或 {"utterance": "..."} 的 JSON。"""
    raw = (raw or "").strip()
    if raw.startswith("{"):
        try:
            return (json.loads(raw).get("utterance") or "").strip()
        except Exception:
            return raw
    return raw


async def _produce_turn(ws: WebSocket, session_id: str, utterance: str, user_id=None,
                        scope=None, thread_id=None) -> None:
    """跑一轮：逐句【串行】发送 字幕(json) + 该句音频(二进制)。对齐 Java concatMap 顺序。"""
    async for evt in stream_turn(session_id, utterance, user_id, scope=scope, thread_id=thread_id):
        if evt["type"] == "recommendation":
            await ws.send_json(evt)                      # 商品卡先出
        elif evt["type"] == "caption":
            await ws.send_json(evt)                      # ① 先发这一句字幕
            async for frame in tts.synthesize(evt["text"]):
                await ws.send_bytes(frame)              # ② 再发这一句音频帧（发完才进入下一句）
    await ws.send_json({"type": "end"})


async def _produce_turn_safe(ws: WebSocket, session_id: str, utterance: str, user_id=None,
                             scope=None, thread_id=None) -> None:
    """跑一轮，吞掉"连接已关/被打断"类异常（barge-in 取消走 CancelledError，照常向上传）。"""
    try:
        await _produce_turn(ws, session_id, utterance, user_id, scope=scope, thread_id=thread_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"[WS] 本轮产出中止 session={session_id}: {type(e).__name__}: {e}")
        traceback.print_exc()                 # 打全堆栈，定位 NotImplementedError 等空消息异常


async def _run_voice_session(ws: WebSocket, session_id: str, user_id=None,
                             scope=None, thread_id=None) -> None:
    """一条 WS 连接的语音会话：音频帧→ASR、文本→直通；识别出整句就跑一轮。
    **barge-in**：新一句（asr_final）到来时，取消上一轮的产出（停止还在发的字幕/音频）。"""
    asr = asr_mod.new_session()
    cur = {"turn": None}                       # 当前在产的一轮 task

    async def _cancel_current():
        t = cur["turn"]
        if t and not t.done():
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t

    async def _recv():
        """收 WS 帧：bytes→喂 ASR；text→当作识别出的整句（兼容旧文本客户端）。断开则收尾。"""
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await asr.feed(msg["bytes"])
                elif msg.get("text") is not None:
                    asr.inject_final(_parse_utterance(msg["text"]))
        finally:
            await asr.close()                  # 让 events() 收尾退出

    async def _safe_send(payload) -> bool:
        """发一条 json，连接已关就返回 False（不抛，避免 send-after-close 噪声）。"""
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            return False

    async def _consume():
        """消费识别结果：partial 回显；final 触发一轮（先打断上一轮）。连接没了就停。"""
        async for ev in asr.events():
            if ev["type"] == "asr_partial":
                if not await _safe_send(ev):
                    break
            else:                              # asr_final
                await _cancel_current()        # barge-in：用户说了新一句 → 打断上一轮
                if not await _safe_send(ev):   # 回显识别到的整句；连接没了就停
                    break
                print(f"[WS] 识别整句={ev['text']!r} session={session_id}")
                cur["turn"] = asyncio.create_task(
                    _produce_turn_safe(ws, session_id, ev["text"], user_id,
                                       scope=scope, thread_id=thread_id))

    recv = asyncio.create_task(_recv())
    consume = asyncio.create_task(_consume())
    try:
        await asyncio.wait({recv, consume}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        await _cancel_current()
        for t in (recv, consume):
            if not t.done():
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t


def _flush_profile_safe(thread_id: str, session_id: str, user_id) -> None:
    """会话结束（WS 断开）时回流长期画像（B1-4）。读最终 state → flush，失败只打日志。
    thread_id 是按租户加前缀后的 checkpointer key（须与跑图时一致，否则读不到 state）。"""
    if user_id is None:
        return
    try:
        state = graph.get_state({"configurable": {"thread_id": thread_id}}).values
        flush_profile(user_id, state)
        print(f"[WS] 画像回流 session={session_id} user={user_id}")
    except Exception as e:
        print(f"[WS] 画像回流失败 session={session_id}: {type(e).__name__}: {e}")


@app.websocket("/ws/voice")
async def ws_voice(ws: WebSocket):
    # 对齐 VoiceHandshakeInterceptor：从 query 取 session_id（缺省给随机值）+ user_id（可选）
    session_id = ws.query_params.get("session_id") or uuid4().hex
    user_id = parse_int(ws.query_params.get("user_id"))
    # 商家隔离（Phase E）：握手处单点确立作用域。带 token 走签名校验（merchant 只从 token 取）；
    # 非强制鉴权时退回 query 的 merchant_id（dev/demo）。鉴权失败 → 关闭握手（1008），绝不放行。
    try:
        scope = resolve_scope(
            token=ws.query_params.get("token"),
            merchant_id=parse_int(ws.query_params.get("merchant_id")),
            bound_product_id=parse_int(ws.query_params.get("product_id")),
        )
    except AuthError as e:
        print(f"[WS] 鉴权失败，拒绝握手 session={session_id}: {e}")
        await ws.close(code=1008)            # Policy Violation：未通过鉴权
        return
    thread_id = _thread_id(scope, session_id)
    await ws.accept()
    print(f"[WS] 连接建立 session={session_id} user={user_id} scope={scope.cache_key()} "
          f"asr_backend={settings.asr_backend} tts_backend={settings.tts_backend}")
    try:
        # 音频帧（语音进）/ 文本（兼容旧客户端）统一走语音会话；ASR 的 VAD 负责断句
        await _run_voice_session(ws, session_id, user_id,
                                 scope=scope.to_dict(), thread_id=thread_id)
    except WebSocketDisconnect:
        print(f"[WS] 连接关闭 session={session_id}")
    except Exception as e:                              # 兜底：不让异常变成噪声 traceback
        print(f"[WS] 异常结束 session={session_id}: {type(e).__name__}: {e}")
    finally:
        _flush_profile_safe(thread_id, session_id, user_id)   # 会话结束 → 长期画像回流

