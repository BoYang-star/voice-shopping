-- Phase E / E1：登录与会话（有状态鉴权，对标 Java SA-Token + AppUser）。
--
-- 两张表（**用 auth_user 而非 app_user**：后者是 Java 版已占用的表，避免共用 PG 时撞表）：
--   auth_user     —— 账号。role 区分消费者 / 商家员工；merchant_id 仅员工绑定（锁定其商家）。
--   auth_session  —— 会话。登录建一行、注销置 revoked；token 为不透明随机串（256bit）。
--                    身份（role/merchant）在 resolve 时 JOIN auth_user 取最新，避免会话存陈旧值。
--
-- 注意：这两张表是【跨租户】的，**不要**挂 product/order 的行级安全策略（见 rls.sql）。
-- 幂等：CREATE TABLE IF NOT EXISTS，可重复执行。

CREATE TABLE IF NOT EXISTS auth_user (
    id            BIGSERIAL    PRIMARY KEY,
    username      TEXT         UNIQUE NOT NULL,
    password_hash TEXT         NOT NULL,                 -- pbkdf2_sha256$iter$salt$hash
    role          TEXT         NOT NULL DEFAULT 'CONSUMER',  -- CONSUMER | MERCHANT_STAFF
    merchant_id   BIGINT,                                -- 仅 MERCHANT_STAFF 必填
    status        TEXT         NOT NULL DEFAULT 'ACTIVE', -- ACTIVE | DISABLED
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_staff_has_merchant
        CHECK (role <> 'MERCHANT_STAFF' OR merchant_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS auth_session (
    token      TEXT         PRIMARY KEY,                 -- 不透明随机串（secrets.token_urlsafe）
    user_id    BIGINT       NOT NULL REFERENCES auth_user(id) ON DELETE CASCADE,
    issued_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ  NOT NULL,
    revoked    BOOLEAN      NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_auth_session_user ON auth_session (user_id);
