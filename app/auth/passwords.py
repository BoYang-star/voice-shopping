"""密码哈希（纯标准库 PBKDF2-HMAC-SHA256）。对标 SA-Token / Spring Security 的 BCrypt。

不引第三方依赖：``hashlib.pbkdf2_hmac`` 即可。存储格式 ``pbkdf2_sha256$<iter>$<salt_b64>$<hash_b64>``，
自带算法与迭代数，将来调参/换算法可平滑升级（verify 时按存储里的参数复算）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os

_ALGO = "pbkdf2_sha256"
_ITER = 200_000          # 迭代数，越大越慢越安全；登录单次 ~50ms 量级
_SALT_BYTES = 16


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("密码不能为空")
    salt = os.urandom(_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITER)
    return f"{_ALGO}${_ITER}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    """按存储里的参数复算并用 compare_digest 比对（防时序侧信道）。格式不符返回 False。"""
    try:
        algo, iter_s, salt_b64, hash_b64 = stored.split("$")
        if algo != _ALGO:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), salt, int(iter_s))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False
