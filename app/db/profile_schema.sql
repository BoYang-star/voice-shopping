-- 用户动态画像（B1，长期记忆）。对齐 Java schema.sql 的 user_profile_dynamic。
-- 复用 Java 同一个 PG，通常已存在；这里 IF NOT EXISTS 兜底，避免单独建库。
CREATE TABLE IF NOT EXISTS user_profile_dynamic (
    user_id           BIGINT       PRIMARY KEY,
    category_affinity JSONB        NOT NULL DEFAULT '{}',   -- {"跑鞋":0.82,...}
    brand_affinity    JSONB        NOT NULL DEFAULT '{}',   -- {"Nike":0.75,...}
    recent_purchased  BIGINT[]     NOT NULL DEFAULT '{}',
    price_sensitivity NUMERIC(3,2),                          -- 0~1，越大越在意价格
    avg_order_amount  NUMERIC(10,2),
    updated_at        TIMESTAMP    NOT NULL DEFAULT NOW()
);
