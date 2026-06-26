"""商家权限隔离验收（Phase E）。分两层：

  A) 离线单测（不连库）：SessionScope 的 sql_filter / 序列化 / allows / cache_key —— 永远能跑。
  B) 端到端隔离（需 PG，库里需 ≥2 个商家有在售商品）：
     - 向量路 / BM25 路 / trgm 降级路：商家作用域下召回的商品**全部属于该商家**（零跨租户泄漏）。
     - 平台级作用域能看到多个商家（说明过滤确实在起作用，不是恰好只有一家）。
     - 缺 merchant 时检索不报错（向后兼容）。

运行：
  python scripts/test_isolation.py            # 跑 A；能连库则自动续跑 B
  $env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_isolation.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.auth.scope import SessionScope, scope_from_state

_passed = 0
_failed = 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}  {detail}")


def _raises(fn, exc) -> bool:
    """fn() 抛出 exc（或其子类）→ True；否则 False（用于"该拒就拒"的断言）。"""
    try:
        fn()
        return False
    except exc:
        return True
    except Exception:
        return False


# ============================ A) 离线单测：SessionScope ============================
print("== A) SessionScope 离线单测 ==")

plat = SessionScope()
m5 = SessionScope.for_merchant(5)
m5p = SessionScope.for_merchant(5, bound_product_id=99)

check("平台级 is_platform_wide", plat.is_platform_wide)
check("商家级非平台", not m5.is_platform_wide)
check("平台级 sql_filter 为空", m5 and plat.sql_filter() == ("", []))
clause, params = m5.sql_filter()
check("商家级 sql_filter 片段", clause == "merchant_id IN (%s)" and params == [5], f"got={clause},{params}")
check("自定义列名", m5.sql_filter("p.merchant_id")[0] == "p.merchant_id IN (%s)")

check("for_merchant 渠道=MERCHANT_HOME", m5.channel == "MERCHANT_HOME")
check("带 product 渠道=PRODUCT_PAGE", m5p.channel == "PRODUCT_PAGE" and m5p.bound_product_id == 99)

check("allows 命中", m5.allows(5))
check("allows 拒绝跨商家", not m5.allows(6))
check("平台级 allows 恒真", plat.allows(123456))

check("cache_key 平台", plat.cache_key() == "__platform__")
check("cache_key 商家", m5.cache_key() == "m:5")
multi = SessionScope(channel="PLATFORM", merchant_ids=(3, 1, 2))
check("cache_key 多商家排序稳定", multi.cache_key() == "m:1,2,3")

# 序列化往返（存进 GraphState / checkpointer 要可序列化）
rt = SessionScope.from_dict(m5p.to_dict())
check("to_dict/from_dict 往返", rt == m5p, f"got={rt}")
check("from_dict(None)→平台级", SessionScope.from_dict(None).is_platform_wide)
check("scope_from_state 取 scope", scope_from_state({"scope": m5.to_dict()}) == m5)
check("scope_from_state 缺省→平台级", scope_from_state({}).is_platform_wide)

# resolve_scope 接缝
from app.auth.identity import resolve_scope, parse_int
check("resolve_scope 无凭证→平台级", resolve_scope().is_platform_wide)
check("resolve_scope merchant→绑定", resolve_scope(merchant_id=7).merchant_ids == (7,))
check("parse_int 合法", parse_int("42") == 42)
check("parse_int 非法→None", parse_int("abc") is None and parse_int(None) is None)


# ============== A2) 密码哈希 + 角色→作用域逻辑 + fail-closed（离线，无 PG）==============
print("\n== A2) 密码 / 角色作用域 / fail-closed 离线单测 ==")

from app.config import settings
from app.auth.identity import AuthError, scope_for_identity
from app.auth.passwords import hash_password, verify_password
from app.tools.catalog import run_search

# 密码哈希：可验、错密码拒、同密码两次 salt 不同
h = hash_password("s3cret!")
check("密码哈希可验证", verify_password("s3cret!", h))
check("错密码拒绝", not verify_password("wrong", h))
check("加盐：同密码两次哈希不同", hash_password("x") != hash_password("x"))
check("篡改哈希串 → False", not verify_password("s3cret!", "bad$format"))

# 角色 → 作用域（纯逻辑，离线）
# 消费者：进店按 storefront，没进店平台级
check("消费者进店A → 绑A", scope_for_identity("CONSUMER", None, 1).merchant_ids == (1,))
check("消费者未进店 → 平台级", scope_for_identity("CONSUMER", None, None).is_platform_wide)
# 员工：锁定账号商家；请求别家 → 越权拒；请求本家或不指定 → 绑本家
check("员工 → 锁定本店5", scope_for_identity("MERCHANT_STAFF", 5, None).merchant_ids == (5,))
check("员工请求本店 → 放行", scope_for_identity("MERCHANT_STAFF", 5, 5).merchant_ids == (5,))
check("员工请求别店 → 越权 AuthError",
      _raises(lambda: scope_for_identity("MERCHANT_STAFF", 5, 9), AuthError))
check("员工账号缺商家 → AuthError",
      _raises(lambda: scope_for_identity("MERCHANT_STAFF", None, None), AuthError))

# 无 token 档：auth_required 下拒；非强制退回 query merchant_id
settings.auth_required = True
check("auth_required 下无 token → AuthError",
      _raises(lambda: resolve_scope(merchant_id=7), AuthError))
settings.auth_required = False
check("dev 档无 token 信 query merchant", resolve_scope(merchant_id=7).merchant_ids == (7,))
check("无凭证 → 平台级", resolve_scope().is_platform_wide)

# fail-closed：scope_strict 下检索缺作用域（None）直接报错；显式平台/商家不受影响
settings.scope_strict = True
check("scope_strict + scope=None → 拒检索",
      _raises(lambda: run_search(category="跑鞋", scope=None), PermissionError))
settings.scope_strict = False


# ============================ B) 端到端隔离（需 PG） ============================
print("\n== B) 端到端隔离（需 PG，库里需 ≥2 商家） ==")


def _all_belong(items, merchant_id, conn):
    """检索结果不带 merchant_id 字段，回查每个 id 的归属，确认全属该商家。"""
    if not items:
        return True, "（空结果，视作不泄漏）"
    ids = [it["id"] for it in items]
    ph = ",".join(["%s"] * len(ids))
    rows = conn.execute(
        f"SELECT id, merchant_id FROM product WHERE id IN ({ph})", ids
    ).fetchall()
    bad = [(i, m) for i, m in rows if m != merchant_id]
    return not bad, f"跨租户泄漏: {bad}"


def _retry(fn, n=3):
    """吸收远程 PG 偶发掉连接（Phase C 记录的 server closed connection）：失败重试几次。
    池借出前已 check 健康，但连接仍可能在用中被远端掐断——这里重试一次即可拿到新连接。"""
    last = None
    for _ in range(n):
        try:
            return fn()
        except Exception as e:
            last = e
    raise last


def _retry_hit(fn, n=5):
    """重试直到**非空**。关键：search() 内部把 DB 掉连接吞成 [] 静默降级，不抛异常，
    所以光靠 _retry（只在抛异常时重试）拦不住——掉连接会被当成"合法空结果"。
    这里把空也当作"该重试"，专用于"本就该有货"的商家路。"""
    out = []
    for _ in range(n):
        try:
            out = fn()
            if out:
                return out
        except Exception:
            pass
    return out


try:
    from app.db.pool import get_conn
    from app.retrieval.vector_search import search, _search_trgm
    from app.retrieval.bm25 import search_bm25

    # 探针 query 用**各商家自己语料里的真实类目词**——"商品"这种泛词 BM25 精确分词命中不了
    # 恒返回 0（会假阴性）。本库各商家类目互不重叠（无共同类目），正好用它做**强隔离探针**：
    # 拿商家 B 的类目词去商家 A 的作用域检索，若隔离失效就会捞到 B 的货。
    with get_conn() as conn:
        merchants = _retry(lambda: [r[0] for r in conn.execute(
            "SELECT merchant_id FROM product WHERE status='ON_SALE' AND merchant_id IS NOT NULL "
            "GROUP BY merchant_id ORDER BY count(*) DESC LIMIT 2").fetchall()])

        def _top_cat(mid):
            r = conn.execute(
                "SELECT category_l2 FROM product "
                "WHERE status='ON_SALE' AND merchant_id=%s AND category_l2 IS NOT NULL "
                "GROUP BY category_l2 ORDER BY count(*) DESC LIMIT 1", [mid]).fetchone()
            return r[0] if r else None

        qa = _top_cat(merchants[0]) if merchants else None
        qb = _top_cat(merchants[1]) if len(merchants) > 1 else None

    if len(merchants) < 2 or not qa or not qb:
        print(f"  [SKIP] 跨租户验证需 ≥2 商家且各有 category_l2（商家={merchants}, qa={qa!r}, qb={qb!r}）。"
              f"建议给两个商家各造带类目的在售商品。")
    else:
        ma, mb = merchants[0], merchants[1]
        sa, sb = SessionScope.for_merchant(ma), SessionScope.for_merchant(mb)
        print(f"  [info] 商家{ma} 探针类目={qa!r}；商家{mb} 探针类目={qb!r}")

        # 各商家用自己的类目词查 → 该商家有货，**返回空就是失败信号**
        # （SET LOCAL/RLS 一坏、检索静默降级成空，会被 _all_belong 当"不泄漏"误判通过）。
        with get_conn() as conn:
            # 商家A：三路分别验非空 + 不泄漏（都用 A 自己的类目词，保证 BM25 有真实 token）
            ra = _retry_hit(lambda: search(qa, slots=None, top_k=20, scope=sa))
            check(f"融合路 商家{ma} 召回非空（{len(ra)}条）", len(ra) > 0,
                  "空结果可疑：可能 SET LOCAL/RLS 失败导致检索静默降级")
            ok, d = _all_belong(ra, ma, conn)
            check(f"融合路 商家{ma} 不泄漏（{len(ra)}条）", ok, d)

            ba = _retry_hit(lambda: search_bm25(qa, slots=None, top_k=20, scope=sa))
            check(f"BM25路 商家{ma} 召回非空（{len(ba)}条）", len(ba) > 0,
                  "空结果可疑：BM25 分桶索引未建或语料层过滤异常")
            ok, d = _all_belong(ba, ma, conn)
            check(f"BM25路 商家{ma} 不泄漏（{len(ba)}条）", ok, d)

            ta = _retry_hit(lambda: _search_trgm(qa, slots=None, top_k=20, scope=sa))
            check(f"trgm路 商家{ma} 召回非空（{len(ta)}条）", len(ta) > 0,
                  "空结果可疑：trgm 路 SET LOCAL/RLS 或 pg_trgm 扩展异常")
            ok, d = _all_belong(ta, ma, conn)
            check(f"trgm路 商家{ma} 不泄漏（{len(ta)}条）", ok, d)

            # 商家B：融合路验非空 + 不泄漏（用 B 自己的类目词）
            rb = _retry_hit(lambda: search(qb, slots=None, top_k=20, scope=sb))
            check(f"融合路 商家{mb} 召回非空（{len(rb)}条）", len(rb) > 0,
                  "空结果可疑：可能 SET LOCAL/RLS 失败导致检索静默降级")
            ok, d = _all_belong(rb, mb, conn)
            check(f"融合路 商家{mb} 不泄漏（{len(rb)}条）", ok, d)

            # ★ 强隔离探针：在商家A作用域里，用【商家B的类目词】检索 → 结果绝不能含B的货
            #   （全属A或为空都算不泄漏；这是"越界检索"最直接的反证）
            cross = _retry(lambda: search(qb, slots=None, top_k=20, scope=sa))
            ok, d = _all_belong(cross, ma, conn)
            check(f"★强隔离 商家{ma}作用域用商家{mb}类目词检索不泄漏B（{len(cross)}条）", ok, d)

            # 平台级应能看到 >1 个商家（证明商家作用域下的"只见自家"是过滤的功劳，不是恒空）。
            # 各商家类目互不重叠，故用两家的类目词各查一次、并集应跨两家；
            # 而上面同样的 qb 在商家A作用域里却只出A的货——一开一闭正好印证过滤生效。
            seen = set()
            for probe in (qa, qb):
                plat_items = _retry_hit(lambda p=probe: search(p, slots=None, top_k=40, scope=SessionScope()))
                pids = [it["id"] for it in plat_items]
                if pids:
                    ph = ",".join(["%s"] * len(pids))
                    seen |= {m for _, m in conn.execute(
                        f"SELECT id, merchant_id FROM product WHERE id IN ({ph})", pids).fetchall()}
            check(f"平台级跨多商家（实见 {len(seen)} 家）", len(seen) >= 2, f"seen={seen}")

except Exception as e:
    print(f"  [SKIP] 端到端隔离未跑（无 PG 或库未就绪）：{type(e).__name__}: {e}")


# ============== C) 登录 / 会话 / 注销 / 员工越权（需 PG）==============
print("\n== C) 有状态登录与会话（需 PG） ==")
try:
    import uuid as _uuid
    from app.auth import store as auth_store
    from app.auth.identity import AuthError as _AuthErr, resolve_scope as _resolve

    auth_store.ensure_schema()
    suffix = _uuid.uuid4().hex[:8]
    cons_name, staff_name = f"_t_cons_{suffix}", f"_t_staff_{suffix}"

    # 注册：消费者 + 商家员工（锁定商家7）
    cons_id = auth_store.register(cons_name, "pw-cons", role="CONSUMER")
    staff_id = auth_store.register(staff_name, "pw-staff", role="MERCHANT_STAFF", merchant_id=7)
    check("注册消费者+员工", cons_id > 0 and staff_id > 0)
    check("重名注册 → 拒",
          _raises(lambda: auth_store.register(cons_name, "x"), auth_store.AuthStoreError))
    check("员工缺 merchant → 拒",
          _raises(lambda: auth_store.register(f"_t_bad_{suffix}", "x", role="MERCHANT_STAFF"),
                  auth_store.AuthStoreError))

    # 登录：错密码拒、对密码发 token
    check("错密码登录 → None", auth_store.login(cons_name, "WRONG") is None)
    cons = auth_store.login(cons_name, "pw-cons")
    staff = auth_store.login(staff_name, "pw-staff")
    check("消费者登录拿到 token", bool(cons and cons["token"]))
    check("员工登录拿到 token", bool(staff and staff["token"]))

    # resolve_scope 走会话：消费者进店3 → 绑3；没进店 → 平台级
    check("消费者会话+进店3 → 绑3",
          _resolve(token=cons["token"], merchant_id=3).merchant_ids == (3,))
    check("消费者会话+没进店 → 平台级",
          _resolve(token=cons["token"]).is_platform_wide)
    # 员工：锁定本店7；改 URL 进别店9 → 越权拒
    check("员工会话 → 锁定本店7",
          _resolve(token=staff["token"]).merchant_ids == (7,))
    check("员工改 URL 进别店 → 越权 AuthError",
          _raises(lambda: _resolve(token=staff["token"], merchant_id=9), _AuthErr))

    # 注销 → 会话立即失效（SA-Token 可主动失效的等价物）
    auth_store.revoke_session(cons["token"])
    check("注销后会话失效 → AuthError",
          _raises(lambda: _resolve(token=cons["token"]), _AuthErr))
    check("乱编 token → AuthError",
          _raises(lambda: _resolve(token="garbage-token"), _AuthErr))

    # 清理测试账号（连带会话 ON DELETE CASCADE）
    with get_conn() as conn:
        conn.execute("DELETE FROM auth_user WHERE username IN (%s,%s)", [cons_name, staff_name])
        conn.commit()
    print("  [info] 已清理测试账号")

except Exception as e:
    print(f"  [SKIP] 登录/会话未跑（无 PG 或库未就绪）：{type(e).__name__}: {e}")


# ============================ 汇总 ============================
print(f"\n结果：{_passed} 通过 / {_failed} 失败")
sys.exit(1 if _failed else 0)
