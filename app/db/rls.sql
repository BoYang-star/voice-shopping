-- Phase E / 防线 3：Postgres 行级安全（RLS）—— 数据库层兜底租户隔离。
--
-- 作用：即便应用层某条 SQL 漏写了 merchant_id，数据库也只返回"当前会话 GUC 指定的商家"的行。
-- 与应用层（_build_filter / BM25 分桶 / 订单 scope 校验）构成纵深防御。
--
-- 工作机制：
--   · 应用借出连接时 `SET LOCAL app.merchant_id = '<id>'`（见 app/db/pool.py::get_conn(scope)）。
--   · 策略用 current_setting('app.merchant_id', true) 读这个会话变量：
--       - 未设置 / 空串  → 平台视角，放行所有行（兼容 eval / 平台级会话，fail-open 仅限"无租户上下文"）。
--       - 设为某 merchant → 只放行该商家的行（商家会话强隔离）。
--
-- ⚠️ 应用连接用的 DB 角色【不能是表 owner、也不能是 superuser】——它们默认绕过 RLS。
--    用一个普通业务角色连接（GRANT SELECT/INSERT/UPDATE 即可）。若想连 owner 也强制，
--    把 ENABLE 换成 `FORCE ROW LEVEL SECURITY`（注意会影响迁移脚本）。
--
-- 幂等：可重复执行（先 DROP POLICY IF EXISTS 再建）。

-- ========== product ==========
ALTER TABLE product ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS p_tenant_product ON product;
CREATE POLICY p_tenant_product ON product
    USING (
        current_setting('app.merchant_id', true) IS NULL
        OR current_setting('app.merchant_id', true) = ''
        OR merchant_id = current_setting('app.merchant_id', true)::bigint
    );

-- ========== order_record ==========
-- 下单写入/查询也按租户隔离（防止跨商家读单 / 改单）。
ALTER TABLE order_record ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS p_tenant_order ON order_record;
CREATE POLICY p_tenant_order ON order_record
    USING (
        current_setting('app.merchant_id', true) IS NULL
        OR current_setting('app.merchant_id', true) = ''
        OR merchant_id = current_setting('app.merchant_id', true)::bigint
    )
    WITH CHECK (
        current_setting('app.merchant_id', true) IS NULL
        OR current_setting('app.merchant_id', true) = ''
        OR merchant_id = current_setting('app.merchant_id', true)::bigint
    );

-- 索引建议（多租户高频过滤）：
-- CREATE INDEX IF NOT EXISTS idx_product_merchant_cat ON product (merchant_id, category_l2);
