"""slowapi 限流器配置

key_func 策略：已登录用户按 user_id 限流（cookie 中的 JWT 解出 sub），
未登录按 IP 限流。LLM 类端点默认按用户限并发，避免单用户刷爆 DeepSeek 配额。
"""
from __future__ import annotations

from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.auth import decode_token
from app.core.config import AUTH_COOKIE_NAME as _COOKIE_NAME


def user_or_ip_key(request: Request) -> str:
    """限流 key：登录用户用 user:<id>，否则用 ip:<addr>。"""
    token = request.cookies.get(_COOKIE_NAME)
    if token:
        try:
            payload = decode_token(token)
            return f"user:{payload.get('sub')}"
        except Exception:
            pass
    return f"ip:{get_remote_address(request)}"


# 单例 limiter，供 main.py 注册与 api 模块装饰器引用
limiter = Limiter(key_func=user_or_ip_key, default_limits=[])
